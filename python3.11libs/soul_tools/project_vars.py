"""Project Variables and File Link Manager for SoulAssetLib.

Provides management of project path variables ($JOB, $ASSETS, $CACHE, $NES, $MON, etc.)
and auditing/fixing of hardcoded absolute paths across Houdini scene nodes.
"""
from __future__ import annotations

from dataclasses import dataclass
import glob
import json
import os
import re
from typing import Callable, Dict, List, Optional, Tuple

try:
    import hou
except ImportError:
    hou = None


USER_DATA_KEY = 'soul_project_variables'
PROJECT_VARS_FILENAME = 'project_vars.json'

# Common file extensions for scene file references
_FILE_EXTENSIONS = frozenset({
    '.usd', '.usda', '.usdc', '.usdz',
    '.abc', '.bgeo', '.bgeo.sc', '.obj', '.fbx', '.ply', '.geo',
    '.exr', '.rat', '.hdr', '.hdri', '.png', '.jpg', '.jpeg', '.tif', '.tiff',
    '.vdb', '.rs', '.orbx', '.ies', '.tx', '.tex',
})

# Frame / sequence and UDIM patterns
_UDIM_RE = re.compile(r'<UDIM>|<UVTILE>|%\(UDIM\)d', re.IGNORECASE)
_FRAME_TOKEN_RE = re.compile(r'\$FF?\d*(?![A-Za-z_])')
_SEQ_SPLIT_RE = re.compile(r'\$FF?\d*(?![A-Za-z_])|<UDIM>|<UVTILE>|%\(UDIM\)d', re.IGNORECASE)

# Standard OS environment keys to ignore so user variables stand out
_SYSTEM_NOISE_KEYS = frozenset({
    'ALLUSERSPROFILE', 'APPDATA', 'COMMONPROGRAMFILES', 'COMMONPROGRAMFILES(X86)',
    'COMMONPROGRAMW6432', 'COMPUTERNAME', 'COMSPEC', 'DRIVERDATA', 'HOMEDRIVE',
    'HOMEPATH', 'LOCALAPPDATA', 'LOGONSERVER', 'NUMBER_OF_PROCESSORS', 'ONEDRIVE',
    'OS', 'PATH', 'PATHEXT', 'PROCESSOR_ARCHITECTURE', 'PROCESSOR_IDENTIFIER',
    'PROCESSOR_LEVEL', 'PROCESSOR_REVISION', 'PROGRAMDATA', 'PROGRAMFILES',
    'PROGRAMFILES(X86)', 'PROGRAMW6432', 'PROMPT', 'PSMODULEPATH', 'PUBLIC',
    'SYSTEMDRIVE', 'SYSTEMROOT', 'TEMP', 'TMP', 'USERDOMAIN', 'USERDOMAIN_ROAMINGPROFILE',
    'USERNAME', 'USERPROFILE', 'WINDIR', 'TERM', 'SHLVL', 'PWD', 'OLDPWD',
    'COLORTERM', 'LANG', 'SHELL', '_', 'LS_COLORS', 'PATH_BAK',
})

# Houdini built-in variables to ignore so only custom user variables (MON, NES, etc.) appear
_HOUDINI_BUILTIN_KEYS = frozenset({
    'HIP', 'JOB', 'OCIO', 'HHP', 'FSTART', 'FEND', 'HSITE', 'HOUDINI_PATH',
    'HFS', 'HH', 'HB', 'HT', 'H', 'HIPFILE', 'HIPNAME', 'ACTIVETAKE', 'WEDGE',
    'FPS', 'F', 'FF', 'T', 'SF', 'EF', 'NF', 'E', 'PI', 'OS', 'ARCH', 'SYS',
    'AFS', 'BFS', 'N', 'NX', 'NY', 'NZ', 'PR', 'PT', 'CR', 'CG', 'CB', 'LIFE',
    'AGE', 'NUMPT', 'NUMPR', 'SIM', 'ST', 'IT', 'SFPS', 'FR', 'F1', 'F2', 'F3', 'F4',
    'HSCRIPT_SAFE_MODE', 'SIDEFX_CRASH_HANDLER', 'OCL_PLATFORM', 'OCL_DEVICE',
    'EDITOR', 'VISUAL', 'PROMPT', 'SHELL', 'TERM', 'SHLVL',
    'HOUDINI_USER_PREF_DIR', 'HOUDINI_DESKTOP_DIR', 'HOUDINI_TEMP_DIR',
    'HOUDINI_BUFFEREDSAVE', 'HOUDINI_EXTERNAL_HELP_BROWSER', 'HOUDINI_LMINFO_VERBOSE',
    'HOUDINI_MAX_BACKUP_FILES', 'HOUDINI_NO_ENV_FILE', 'HOUDINI_SPLASH_MESSAGE',
    'HOUDINI_TEXT_CONSOLE', 'HOUDINI_UI_QUEUE_SIZE', 'HOUDINI_USE_HFS_OCIO',
    'HOUDINI_WINDOW_CONSOLE',
})


def is_houdini_default_or_system(name: str) -> bool:
    """Return True if name is a standard Houdini internal/built-in variable or OS system noise."""
    u = name.strip().lstrip('$').upper()
    if u in _HOUDINI_BUILTIN_KEYS or u in _SYSTEM_NOISE_KEYS:
        return True
    if u.startswith(('HOUDINI_', 'HSITE', 'HDSO_', 'HT_', 'HB_', 'HFS_', 'SESI_', 'SIDEFX_', 'EFC_', 'HHP', 'FEND', 'FSTART')):
        return True
    if u.startswith(('SOUL_', 'SOULASSETLIB_')):
        return True
    if u.startswith(('PYTHON', 'CONDA', 'VS', 'CMAKE', 'CUDA', 'OPENCL', 'QT_', 'PYSIDE', 'MSYSTEM', 'MINGW')):
        return True
    if u.startswith(('COMMON', 'PROGRAM', 'USER', 'SYSTEM', 'PROCESSOR', 'NUMBER_OF')):
        return True
    return False


def get_current_houdini_user_pref_dir() -> str:
    """Return the user preferences directory for the current running Houdini version."""
    if hou is not None:
        try:
            if hasattr(hou, 'homeHoudiniDirectory'):
                d = hou.homeHoudiniDirectory()
                if d and os.path.isdir(d):
                    return os.path.normpath(d)
        except Exception:
            pass
        try:
            pref = hou.getenv('HOUDINI_USER_PREF_DIR')
            if pref and os.path.isdir(pref):
                return os.path.normpath(pref)
        except Exception:
            pass

    env_pref = os.environ.get('HOUDINI_USER_PREF_DIR')
    if env_pref and os.path.isdir(env_pref):
        return os.path.normpath(env_pref)

    ver_str = ''
    if hou is not None:
        try:
            ver = hou.applicationVersion()
            ver_str = f"{ver[0]}.{ver[1]}"
        except Exception:
            pass

    home = os.path.expanduser('~')
    doc_dirs = [
        os.path.join(home, 'Documents'),
        os.path.join(home, 'OneDrive', 'Documents'),
        home,
    ]

    if ver_str:
        for base in doc_dirs:
            target = os.path.join(base, f'houdini{ver_str}')
            if os.path.isdir(target):
                return os.path.normpath(target)

    candidates = []
    for base in doc_dirs:
        try:
            for d in glob.glob(os.path.join(base, 'houdini*')):
                if os.path.isdir(d):
                    candidates.append(d)
        except Exception:
            pass

    if candidates:
        def _ver_key(path):
            m = re.search(r'houdini(\d+)(?:\.(\d+))?', os.path.basename(path), re.IGNORECASE)
            if m:
                major = int(m.group(1))
                minor = int(m.group(2)) if m.group(2) else 0
                return (major, minor)
            return (0, 0)
        candidates.sort(key=_ver_key, reverse=True)
        return os.path.normpath(candidates[0])

    return ''


def _extract_env_from_package_data(data: dict) -> Dict[str, str]:
    """Extract custom environment variable key-value pairs from a Houdini package dictionary."""
    extracted: Dict[str, str] = {}
    env_section = data.get('env')
    if not env_section:
        return extracted

    items = []
    if isinstance(env_section, list):
        for elem in env_section:
            if isinstance(elem, dict):
                items.extend(elem.items())
    elif isinstance(env_section, dict):
        items.extend(env_section.items())

    for k, v in items:
        if not isinstance(k, str) or is_houdini_default_or_system(k):
            continue
        val_str = ''
        if isinstance(v, str):
            val_str = v
        elif isinstance(v, dict):
            raw_val = v.get('value', '')
            if isinstance(raw_val, str):
                val_str = raw_val
            elif isinstance(raw_val, list):
                val_str = os.pathsep.join(str(x) for x in raw_val if isinstance(x, (str, int, float)))
        elif isinstance(v, list):
            val_str = os.pathsep.join(str(x) for x in v if isinstance(x, (str, int, float)))

        if val_str:
            extracted[k] = val_str

    return extracted


def find_package_env_vars() -> Dict[str, Tuple[str, str]]:
    """Find custom environment variables defined in Houdini package JSON files for the current Houdini version.
    Returns {var_name: (var_value, package_filename)}."""
    pkg_vars: Dict[str, Tuple[str, str]] = {}
    pkg_dirs = []

    # 1. Current Houdini version user preferences packages directory
    current_pref = get_current_houdini_user_pref_dir()
    if current_pref:
        pkg_dirs.append(os.path.join(current_pref, 'packages'))

    # 2. HOUDINI_PACKAGE_PATH environment directories (if configured)
    pkg_path_env = ''
    if hou is not None:
        try:
            pkg_path_env = hou.getenv('HOUDINI_PACKAGE_PATH') or ''
        except Exception:
            pass
    if not pkg_path_env:
        pkg_path_env = os.environ.get('HOUDINI_PACKAGE_PATH', '')
    if pkg_path_env:
        for p in pkg_path_env.split(os.pathsep):
            p = p.strip()
            if p:
                pkg_dirs.append(p)

    # 3. HSITE packages (if configured)
    hsite = ''
    if hou is not None:
        try:
            hsite = hou.getenv('HSITE') or ''
        except Exception:
            pass
    if not hsite:
        hsite = os.environ.get('HSITE', '')
    if hsite and os.path.isdir(hsite):
        ver_str = ''
        if hou is not None:
            try:
                ver = hou.applicationVersion()
                ver_str = f"{ver[0]}.{ver[1]}"
            except Exception:
                pass
        if ver_str:
            pkg_dirs.append(os.path.join(hsite, f'houdini{ver_str}', 'packages'))
        pkg_dirs.append(os.path.join(hsite, 'packages'))

    # Deduplicate existing directories while preserving priority order
    seen_dirs = set()
    valid_dirs = []
    for d in pkg_dirs:
        norm = os.path.normpath(d)
        if norm not in seen_dirs and os.path.isdir(norm):
            seen_dirs.add(norm)
            valid_dirs.append(norm)

    for d in valid_dirs:
        for json_file in glob.glob(os.path.join(d, '*.json')):
            base_json = os.path.basename(json_file)
            try:
                with open(json_file, 'r', encoding='utf-8', errors='ignore') as f:
                    data = json.load(f)
                    if isinstance(data, dict):
                        extracted = _extract_env_from_package_data(data)
                        for k, v in extracted.items():
                            if k not in pkg_vars:
                                pkg_vars[k] = (v, base_json)
            except Exception:
                continue

    return pkg_vars


@dataclass
class ProjectVariable:
    name: str
    value: str
    expanded: str = ''
    description: str = ''
    scope: str = 'scene'  # 'scene', 'env_file', 'houdini', 'environment'
    exists: bool = False

    def __post_init__(self):
        if not self.expanded:
            self.expanded = expand_variable_path(self.value)
        if self.expanded:
            self.exists = os.path.exists(self.expanded)


@dataclass
class SceneFileReference:
    node_path: str
    node_type: str
    parm_name: str
    raw_path: str
    expanded_path: str
    is_absolute: bool
    exists: bool
    suggested_replacement: Optional[str] = None
    suggested_var: Optional[str] = None
    context: str = ''  # 'obj', 'stage', 'mat', 'out', etc.


# In-memory store fallback when hou is not available (e.g. CLI tests)
_IN_MEMORY_VARS: Dict[str, dict] = {}


def expand_variable_path(val: str) -> str:
    """Expand any embedded Houdini environment variables in val."""
    if not val:
        return ''
    if hou is not None:
        try:
            return hou.text.expandString(val).replace('\\', '/')
        except Exception:
            pass
    # Fallback to os.path.expandvars
    return os.path.expandvars(val).replace('\\', '/')


def is_raw_path_absolute(raw: str) -> bool:
    """Check if a parameter raw unexpanded string is an absolute hardcoded path."""
    if not raw or not isinstance(raw, str):
        return False
    s = raw.strip()
    if s.startswith(('op:', 'opdef:', 'ch(', 'chs(', '`')):
        return False
    # If it starts with $VAR (e.g. $JOB/..., $HIP/..., $ASSETS/...), it is variable-relative
    if s.startswith('$'):
        return False
    # Windows drive letter e.g. C:/ or D:\
    if len(s) >= 2 and s[0].isalpha() and s[1] == ':':
        return True
    # UNC path e.g. \\server\share or //server/share
    if s.startswith(('\\\\', '//')):
        return True
    # POSIX absolute path e.g. /mnt/... or /projects/...
    if s.startswith('/') and not s.startswith(('/obj/', '/stage/', '/mat/', '/out/', '/shop/', '/img/')):
        return True
    return False


def path_exists_on_disk(expanded_path: str) -> bool:
    """Check if expanded path exists, resolving UDIMs and frame sequences."""
    if not expanded_path:
        return False
    norm = expanded_path.replace('\\', '/')
    if not _UDIM_RE.search(norm) and not _FRAME_TOKEN_RE.search(norm):
        return os.path.exists(norm)
    # Tokenized sequence -> glob match
    parts = _SEQ_SPLIT_RE.split(norm)
    pattern = '*'.join(glob.escape(s) for s in parts)
    try:
        return bool(glob.glob(pattern))
    except Exception:
        return False


def parse_env_file(filepath: str) -> Dict[str, str]:
    """Parse a .env or houdini.env file into a dictionary of key-value pairs."""
    vars_found: Dict[str, str] = {}
    if not filepath or not os.path.isfile(filepath):
        return vars_found
    try:
        with open(filepath, 'r', encoding='utf-8', errors='ignore') as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith('#'):
                    continue
                if line.startswith('export '):
                    line = line[7:].strip()
                m = re.match(r'^([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$', line)
                if m:
                    k = m.group(1)
                    v = m.group(2).strip()
                    if '#' in v:
                        in_quote = False
                        quote_char = ''
                        clean = []
                        for ch in v:
                            if ch in ('"', "'"):
                                if not in_quote:
                                    in_quote = True
                                    quote_char = ch
                                elif quote_char == ch:
                                    in_quote = False
                            elif ch == '#' and not in_quote:
                                break
                            clean.append(ch)
                        v = ''.join(clean).strip()
                    if (v.startswith('"') and v.endswith('"')) or (v.startswith("'") and v.endswith("'")):
                        v = v[1:-1]
                    vars_found[k] = v
    except Exception:
        pass
    return vars_found


_CUSTOM_ENV_FILES: List[str] = []
USER_DATA_ENV_KEY = 'soul_custom_env_files'


def register_custom_env_file(filepath: str) -> None:
    """Register a custom .env or houdini.env file to be parsed for project variables."""
    if not filepath or not os.path.isfile(filepath):
        return
    norm = os.path.normpath(filepath)
    if norm not in _CUSTOM_ENV_FILES:
        _CUSTOM_ENV_FILES.append(norm)
    if hou is not None:
        try:
            if not hasattr(hou.session, 'soul_custom_env_files'):
                hou.session.soul_custom_env_files = []
            if norm not in hou.session.soul_custom_env_files:
                hou.session.soul_custom_env_files.append(norm)
            root = hou.node('/')
            if root is not None:
                root.setUserData(USER_DATA_ENV_KEY, json.dumps(_CUSTOM_ENV_FILES))
        except Exception:
            pass


def find_env_files() -> List[str]:
    """Find candidate .env and houdini.env files for the current Houdini version and active project."""
    candidates = []

    # 0. User-registered custom env files
    for f in _CUSTOM_ENV_FILES:
        candidates.append(f)
    if hou is not None:
        try:
            for f in getattr(hou.session, 'soul_custom_env_files', []):
                candidates.append(f)
            root = hou.node('/')
            if root is not None:
                stored = root.userData(USER_DATA_ENV_KEY)
                if stored:
                    for f in json.loads(stored):
                        candidates.append(f)
        except Exception:
            pass

    # 1. Primary: Current Houdini Version User Preferences directory (houdini.env)
    current_pref = get_current_houdini_user_pref_dir()
    if current_pref:
        candidates.append(os.path.join(current_pref, 'houdini.env'))
        candidates.append(os.path.join(current_pref, '.env'))

    # 2. Scene / Project directories ($HIP, $JOB)
    if hou is not None:
        try:
            hip = hou.getenv('HIP') or ''
            if hip:
                candidates.append(os.path.join(hip, '.env'))
                candidates.append(os.path.join(hip, 'houdini.env'))
        except Exception:
            pass
        try:
            job = hou.getenv('JOB') or ''
            if job:
                candidates.append(os.path.join(job, '.env'))
                candidates.append(os.path.join(job, 'houdini.env'))
        except Exception:
            pass

    # Deduplicate existing files while preserving priority order
    seen = set()
    existing = []
    for c in candidates:
        if not c:
            continue
        norm = os.path.normpath(c)
        if norm not in seen and os.path.isfile(norm):
            seen.add(norm)
            existing.append(norm)

    return existing


def get_all_houdini_variables() -> Dict[str, str]:
    """Return dictionary of all active Houdini variables (from hscript and environment)."""
    vars_dict: Dict[str, str] = {}
    if hou is not None:
        try:
            out, _ = hou.hscript('set')
            for line in out.splitlines():
                m = re.match(r'^\s*([A-Za-z0-9_]+)\s*=\s*(.*)$', line)
                if m:
                    k = m.group(1)
                    v = m.group(2).strip()
                    if (v.startswith("'") and v.endswith("'")) or (v.startswith('"') and v.endswith('"')):
                        v = v[1:-1]
                    vars_dict[k] = v
        except Exception:
            pass

    # Merge with os.environ for standard vars
    for k, v in os.environ.items():
        if k not in vars_dict:
            vars_dict[k] = v
    return vars_dict


def get_library_variables() -> List[ProjectVariable]:
    """Retrieve variables defined for libraries in user_libraries.json or live panel session."""
    libs_entries = []

    # 1. Live panel session if available
    if hou is not None:
        try:
            panel = getattr(getattr(hou, 'session', None), 'soul_asset_browser_panel', None)
            content = getattr(panel, '_content', panel)
            if content is not None and hasattr(content, '_user_libs') and isinstance(content._user_libs, list):
                libs_entries = [dict(e) for e in content._user_libs if isinstance(e, dict)]
        except Exception:
            pass

    # 2. user_libraries.json on disk
    if not libs_entries:
        pkg_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        user_libs_file = os.path.join(pkg_root, 'user_libraries.json')
        if os.path.isfile(user_libs_file):
            try:
                with open(user_libs_file, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                    if isinstance(data, dict):
                        libs_entries = data.get('libraries', [])
            except Exception:
                pass

    machine_roots: Dict[str, str] = {}
    try:
        from soul_asset_browser import machine_config
        cfg = machine_config.load()
        machine_roots = cfg.get('library_variable_roots', {}) or {}
    except Exception:
        pass

    results: List[ProjectVariable] = []
    seen: set[str] = set()

    for entry in libs_entries:
        if not isinstance(entry, dict):
            continue
        var = entry.get('variable', '')
        if not var or not isinstance(var, str):
            continue
        clean_var = var.lstrip('$').strip()
        if not clean_var or clean_var in seen or is_houdini_default_or_system(clean_var):
            continue

        lib_name = entry.get('name', clean_var)
        val = machine_roots.get(clean_var, '')
        if not val and hou is not None:
            try:
                val = hou.getenv(clean_var) or ''
            except Exception:
                pass
        if not val:
            val = os.environ.get(clean_var, '')
        if not val:
            p = entry.get('path', '')
            if p and not p.startswith('$'):
                val = p

        results.append(ProjectVariable(
            name=clean_var,
            value=val,
            description=f"Library '{lib_name}'",
            scope='library',
        ))
        seen.add(clean_var)

    return results


def get_project_variables() -> List[ProjectVariable]:
    """Retrieve only defined custom project, library, .env, and addon package variables.
    Never lists Houdini runtime expression/playback variables ($FEND, $EFC_..., etc.) or defaults ($HIP, $JOB, $OCIO)."""
    raw_saved = _get_raw_saved_project_vars()

    results: List[ProjectVariable] = []
    seen: set[str] = set()

    def _resolve_val(var_name: str, fallback: str = '') -> str:
        if hou is not None:
            try:
                v = hou.getenv(var_name)
                if v:
                    return v
            except Exception:
                pass
        return os.environ.get(var_name, fallback)

    # 1. Saved custom project variables (highest priority, created in scene or this addon)
    for name, data in raw_saved.items():
        clean_name = name.lstrip('$')
        if is_houdini_default_or_system(clean_name):
            continue
        val = data.get('value', '')
        desc = data.get('description', '')
        scope = data.get('scope', 'scene')
        if not val:
            val = _resolve_val(clean_name, '')
        var_obj = ProjectVariable(
            name=clean_name,
            value=val,
            description=desc or 'Scene variable',
            scope=scope,
        )
        results.append(var_obj)
        seen.add(clean_name)

    # 2. Add variables configured on libraries in user_libraries.json (scope='library')
    for lib_var in get_library_variables():
        if lib_var.name not in seen:
            results.append(lib_var)
            seen.add(lib_var.name)

    # 3. Add variables from discovered .env and houdini.env files (e.g. $NES, $MON)
    for env_path in find_env_files():
        env_vars = parse_env_file(env_path)
        base_name = os.path.basename(env_path)
        for var_name, var_val in env_vars.items():
            if var_name not in seen and not is_houdini_default_or_system(var_name):
                live_val = _resolve_val(var_name, var_val)
                results.append(ProjectVariable(
                    name=var_name,
                    value=live_val,
                    description=f'From {base_name}',
                    scope='env_file',
                ))
                seen.add(var_name)

    # 4. Add custom variables defined in Houdini packages for current version
    pkg_vars = find_package_env_vars()
    for var_name, entry in pkg_vars.items():
        if isinstance(entry, tuple):
            var_val, origin = entry
        else:
            var_val, origin = entry, 'package'
        if var_name not in seen and not is_houdini_default_or_system(var_name):
            live_val = _resolve_val(var_name, var_val)
            results.append(ProjectVariable(
                name=var_name,
                value=live_val,
                description=f'From {origin}',
                scope='package',
            ))
            seen.add(var_name)

    # Sort: Scene first, then Library, then .env, then Package, then alphabetical
    def sort_key(v: ProjectVariable):
        order = {'scene': 0, 'library': 1, 'env_file': 2, 'package': 3, 'houdini': 4, 'environment': 5}
        return (order.get(v.scope, 99), v.name.lower())

    results.sort(key=sort_key)
    return results


def _get_raw_saved_project_vars() -> Dict[str, dict]:
    """Read saved project variables from root node user data or in-memory store."""
    if hou is not None:
        try:
            root = hou.node('/')
            if root is not None:
                data_str = root.userData(USER_DATA_KEY)
                if data_str:
                    return json.loads(data_str)
        except Exception:
            pass
    return dict(_IN_MEMORY_VARS)


def _set_raw_saved_project_vars(data: Dict[str, dict]) -> None:
    """Save project variables dictionary to root node user data or in-memory store."""
    global _IN_MEMORY_VARS
    _IN_MEMORY_VARS = dict(data)
    if hou is not None:
        try:
            root = hou.node('/')
            if root is not None:
                root.setUserData(USER_DATA_KEY, json.dumps(data, indent=2))
        except Exception:
            pass


def set_project_variable(name: str, value: str, description: str = '', scope: str = 'scene') -> ProjectVariable:
    """Define or update a project variable in the live session and persistent scene metadata."""
    clean_name = name.lstrip('$').strip()
    if not clean_name:
        raise ValueError('Variable name cannot be empty')
    if not re.match(r'^[A-Za-z_][A-Za-z0-9_]*$', clean_name):
        raise ValueError(f'Invalid variable name: "{clean_name}". Must be alphanumeric/underscore.')

    clean_value = value.replace('\\', '/').rstrip('/') if value else ''

    # 1. Update live Houdini session
    if hou is not None:
        try:
            safe_val = clean_value.replace('"', '\\"')
            hou.hscript(f'set -g {clean_name} = "{safe_val}"')
            hou.putenv(clean_name, clean_value)
        except Exception:
            pass

    # 2. Update persistent storage
    saved = _get_raw_saved_project_vars()
    saved[clean_name] = {
        'value': clean_value,
        'description': description,
        'scope': scope,
    }
    _set_raw_saved_project_vars(saved)

    # 3. If scene has $HIP, optionally sync to project_vars.json
    _sync_to_hip_json_if_available(saved)

    return ProjectVariable(
        name=clean_name,
        value=clean_value,
        description=description,
        scope=scope,
    )


def remove_variable_from_env_file(filepath: str, name: str) -> bool:
    """Remove or comment out a variable assignment in a .env or houdini.env file."""
    if not filepath or not os.path.isfile(filepath):
        return False
    try:
        clean_name = name.lstrip('$').strip()
        pattern = re.compile(r'^\s*(?:export\s+)?' + re.escape(clean_name) + r'\s*=', re.IGNORECASE)
        with open(filepath, 'r', encoding='utf-8', errors='ignore') as f:
            lines = f.readlines()

        modified = False
        new_lines = []
        for line in lines:
            if pattern.match(line):
                modified = True
                continue
            new_lines.append(line)

        if modified:
            with open(filepath, 'w', encoding='utf-8') as f:
                f.writelines(new_lines)
            return True
    except Exception:
        pass
    return False


def remove_variable_from_libraries(name: str) -> bool:
    """Unbind a variable from libraries in user_libraries.json and machine config."""
    clean_name = name.lstrip('$').strip()
    if not clean_name:
        return False
    modified = False

    # 1. Update user_libraries.json
    pkg_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    user_libs_file = os.path.join(pkg_root, 'user_libraries.json')
    if os.path.isfile(user_libs_file):
        try:
            with open(user_libs_file, 'r', encoding='utf-8') as f:
                data = json.load(f)
            libs = data.get('libraries', [])
            for entry in libs:
                if entry.get('variable') == clean_name:
                    p = entry.get('path', '')
                    if p.startswith(f'${clean_name}') or p.startswith(f'${{{clean_name}}}'):
                        res = os.environ.get(clean_name, '')
                        if hou is not None and not res:
                            res = hou.getenv(clean_name) or ''
                        if res:
                            sub = p.replace(f'${clean_name}', res).replace(f'${{{clean_name}}}', res)
                            entry['path'] = sub.replace('\\', '/')
                    entry['variable'] = ''
                    entry['use_relative_paths'] = False
                    modified = True
            if modified:
                with open(user_libs_file, 'w', encoding='utf-8') as f:
                    json.dump(data, f, indent=2)
        except Exception:
            pass

    # 2. Update live panel session if running
    if hou is not None:
        try:
            panel = getattr(getattr(hou, 'session', None), 'soul_asset_browser_panel', None)
            content = getattr(panel, '_content', panel) if panel is not None else None
            if content is not None and hasattr(content, '_user_libs') and isinstance(content._user_libs, list):
                panel_modified = False
                for entry in content._user_libs:
                    if entry.get('variable') == clean_name:
                        entry['variable'] = ''
                        entry['use_relative_paths'] = False
                        panel_modified = True
                        modified = True
                if panel_modified and hasattr(content, '_save_user_libs_config'):
                    content._save_user_libs_config()
                if panel_modified and hasattr(content, '_refresh_lib_table'):
                    content._refresh_lib_table()
        except Exception:
            pass

    # 3. Update machine config
    try:
        from soul_asset_browser import machine_config
        cfg = machine_config.load()
        changed_cfg = False
        for key in ('library_variable_roots', 'managed_asset_variables'):
            if key in cfg and clean_name in cfg[key]:
                cfg[key] = dict(cfg[key])
                del cfg[key][clean_name]
                changed_cfg = True
        if changed_cfg:
            machine_config.save(cfg)
    except Exception:
        pass

    return modified


def remove_project_variable(name: str) -> bool:
    """Unset a project variable from live session, scene metadata, .env files, and library bindings."""
    clean_name = name.lstrip('$').strip()
    if not clean_name:
        return False

    removed_any = False

    # 1. Unset in live Houdini environment & OS environment
    if hou is not None:
        try:
            hou.hscript(f'unset {clean_name}')
            hou.unsetenv(clean_name)
            removed_any = True
        except Exception:
            pass
    if clean_name in os.environ:
        os.environ.pop(clean_name, None)
        removed_any = True

    # 2. Remove from scene metadata
    saved = _get_raw_saved_project_vars()
    if clean_name in saved:
        del saved[clean_name]
        _set_raw_saved_project_vars(saved)
        _sync_to_hip_json_if_available(saved)
        removed_any = True

    # 3. Remove from .env and houdini.env files
    for env_path in find_env_files():
        if remove_variable_from_env_file(env_path, clean_name):
            removed_any = True

    # 4. Remove from user_libraries.json / machine config
    if remove_variable_from_libraries(clean_name):
        removed_any = True

    # 5. Remove from $HIP/project_vars.json if present
    if hou is not None:
        try:
            hip = hou.getenv('HIP')
            if hip:
                target = os.path.join(hip, PROJECT_VARS_FILENAME)
                if os.path.isfile(target):
                    with open(target, 'r', encoding='utf-8') as f:
                        data = json.load(f)
                    if clean_name in data:
                        del data[clean_name]
                        with open(target, 'w', encoding='utf-8') as f:
                            json.dump(data, f, indent=2)
                        removed_any = True
        except Exception:
            pass

    return removed_any


def _sync_to_hip_json_if_available(data: Dict[str, dict]) -> None:
    """Sync project variables to $HIP/project_vars.json if $HIP is valid."""
    if hou is None:
        return
    try:
        hip = hou.getenv('HIP')
        if hip and os.path.isdir(hip):
            target = os.path.join(hip, PROJECT_VARS_FILENAME)
            with open(target, 'w', encoding='utf-8') as f:
                json.dump(data, f, indent=2)
    except Exception:
        pass


def load_project_variables_from_file(filepath: str = None) -> Dict[str, dict]:
    """Load project variables from a JSON file into session and persistent storage."""
    if not filepath and hou is not None:
        hip = hou.getenv('HIP')
        if hip:
            filepath = os.path.join(hip, PROJECT_VARS_FILENAME)
    if not filepath or not os.path.isfile(filepath):
        return {}

    try:
        with open(filepath, 'r', encoding='utf-8') as f:
            data = json.load(f)
        if isinstance(data, dict):
            for name, item in data.items():
                val = item.get('value', '') if isinstance(item, dict) else str(item)
                desc = item.get('description', '') if isinstance(item, dict) else ''
                set_project_variable(name, val, description=desc)
            return data
    except Exception:
        pass
    return {}


def apply_saved_project_variables() -> int:
    """Apply all saved variables from root node user data to the current Houdini session.
    Typically called on scene load."""
    saved = _get_raw_saved_project_vars()
    count = 0
    for name, item in saved.items():
        val = item.get('value', '') if isinstance(item, dict) else str(item)
        if val and hou is not None:
            try:
                safe_val = val.replace('\\', '/').replace('"', '\\"')
                hou.hscript(f'set -g {name} = "{safe_val}"')
                hou.putenv(name, val.replace('\\', '/'))
                count += 1
            except Exception:
                pass
    return count


def auto_relativize_path_proposal(abs_path: str) -> Optional[Tuple[str, str]]:
    """Check if abs_path lies inside $JOB or $HIP and suggest relative variable path.
    Returns (suggested_path, variable_name) or None."""
    if not abs_path:
        return None
    norm_path = abs_path.replace('\\', '/').rstrip('/')
    variables = get_project_variables()

    # Sort variables by path length descending (most specific directory wins)
    cand_vars = [v for v in variables if v.value]
    cand_vars.sort(key=lambda v: len(v.expanded or v.value), reverse=True)

    for var in cand_vars:
        v_exp = (var.expanded or var.value).replace('\\', '/').rstrip('/')
        if not v_exp:
            continue
        if norm_path.lower() == v_exp.lower():
            return f"${var.name}", var.name
        if norm_path.lower().startswith(v_exp.lower() + '/'):
            remainder = norm_path[len(v_exp):].lstrip('/')
            return f"${var.name}/{remainder}", var.name
    return None


def _prepare_cand_vars(variables: List[ProjectVariable]) -> List[Tuple[str, str, int]]:
    out = []
    for var in variables:
        if not var.value:
            continue
        v_exp = (var.expanded or var.value).replace('\\', '/').rstrip('/')
        if v_exp:
            out.append((var.name, v_exp.lower(), len(v_exp)))
    out.sort(key=lambda item: item[2], reverse=True)
    return out


def _suggest_from_prepared(raw_path: str, prepared: List[Tuple[str, str, int]]) -> Optional[Tuple[str, str, str]]:
    norm_raw = raw_path.replace('\\', '/')
    norm_lower = norm_raw.lower()
    for var_name, v_lower, v_len in prepared:
        if norm_lower == v_lower:
            return var_name, '', f"${var_name}"
        if norm_lower.startswith(v_lower + '/'):
            remainder = norm_raw[v_len:].lstrip('/')
            return var_name, remainder, f"${var_name}/{remainder}"
    return None


def suggest_variable_for_path(raw_path: str, variables: List[ProjectVariable] = None) -> Optional[Tuple[str, str, str]]:
    """Find the best matching project variable for an absolute path.
    Returns (var_name, remainder_path, full_suggested_path) or None."""
    if not raw_path or not is_raw_path_absolute(raw_path):
        return None

    if variables is None:
        variables = get_project_variables()

    return _suggest_from_prepared(raw_path, _prepare_cand_vars(variables))


def replace_path_prefix(raw: str, old_prefix: str, new_prefix: str) -> str:
    """Replace old_prefix in raw with new_prefix, preserving remaining subpaths and tokens."""
    if not raw or not old_prefix:
        return raw

    norm_raw = raw.replace('\\', '/')
    norm_old = old_prefix.replace('\\', '/').rstrip('/')
    norm_new = new_prefix.replace('\\', '/').rstrip('/')

    if norm_raw.lower() == norm_old.lower():
        return norm_new
    if norm_raw.lower().startswith(norm_old.lower() + '/'):
        remainder = norm_raw[len(norm_old):].lstrip('/')
        return f"{norm_new}/{remainder}"
    return raw


def scan_scene_file_references(progress_cb: Callable[[int], None] = None) -> List[SceneFileReference]:
    """Scan the entire Houdini scene for file references, identifying absolute paths."""
    if hou is None:
        return []

    seen: set[Tuple[str, str]] = set()
    results: List[SceneFileReference] = []
    variables = get_project_variables()
    prepared_vars = _prepare_cand_vars(variables)
    ext_tuple = tuple(_FILE_EXTENSIONS)

    def process_parm(parm, node, raw=None):
        npath = node.path()
        pname = parm.name()
        key = (npath, pname)
        if key in seen:
            return
        seen.add(key)

        if raw is None:
            try:
                raw = parm.unexpandedString()
            except Exception:
                return
        if not raw or not isinstance(raw, str) or not raw.strip():
            return

        # Determine context
        context = 'obj'
        if npath.startswith('/stage'):
            context = 'stage'
        elif npath.startswith('/mat'):
            context = 'mat'
        elif npath.startswith('/out'):
            context = 'out'
        elif npath.startswith('/shop'):
            context = 'shop'

        try:
            expanded = parm.evalAsString().replace('\\', '/')
        except Exception:
            expanded = expand_variable_path(raw)

        is_abs = is_raw_path_absolute(raw)
        exists = path_exists_on_disk(expanded)

        suggestion = None
        sug_var = None
        if is_abs:
            sug = _suggest_from_prepared(raw, prepared_vars)
            if sug:
                sug_var, _, suggestion = sug

        results.append(SceneFileReference(
            node_path=npath,
            node_type=node.type().name(),
            parm_name=pname,
            raw_path=raw,
            expanded_path=expanded,
            is_absolute=is_abs,
            exists=exists,
            suggested_replacement=suggestion,
            suggested_var=sug_var,
            context=context,
        ))

    # 1. First probe hou.fileReferences()
    try:
        file_refs = list(hou.fileReferences())
        for i, (parm, _) in enumerate(file_refs):
            if progress_cb and i % 50 == 0:
                progress_cb(len(results))
            if parm is None:
                continue
            node = parm.node()
            if node is not None:
                process_parm(parm, node)
    except Exception:
        pass

    # 2. Comprehensive node tree walk to catch string parms with file extensions
    try:
        root_node = hou.node('/')
        try:
            nodes = list(root_node.allSubChildren(recurse_in_locked_nodes=False))
        except TypeError:
            nodes = list(root_node.allSubChildren())
        str_type = hou.parmTemplateType.String
        for i, node in enumerate(nodes):
            if progress_cb and i % 100 == 0:
                progress_cb(len(results))
            npath = node.path()
            for parm in node.parms():
                if (npath, parm.name()) in seen:
                    continue
                try:
                    if parm.parmTemplate().type() != str_type:
                        continue
                    raw = parm.unexpandedString()
                except Exception:
                    continue
                if not raw or '.' not in raw or raw.startswith(('op:', 'opdef:', 'ch(', 'chs(')):
                    continue
                clean_raw = raw.strip().lower()
                if clean_raw.endswith(ext_tuple) or any((ext + '.') in clean_raw for ext in ext_tuple):
                    process_parm(parm, node, raw=raw)
    except Exception:
        pass

    return results


def apply_path_replacement(node_path: str, parm_name: str, new_path: str) -> bool:
    """Set the raw unexpanded value of a node parameter in Houdini."""
    if hou is None:
        return False
    try:
        node = hou.node(node_path)
        if node is None:
            return False
        parm = node.parm(parm_name)
        if parm is None or parm.isLocked():
            return False
        parm.set(new_path)
        return True
    except Exception:
        return False


def batch_replace_prefixes(
    targets: List[Tuple[str, str, str]],  # (node_path, parm_name, current_raw)
    old_prefix: str,
    new_prefix: str,
) -> Tuple[int, List[str]]:
    """Batch replace old_prefix with new_prefix across target parameters.
    Returns (success_count, list_of_error_messages)."""
    success = 0
    errors = []

    for node_path, parm_name, raw in targets:
        new_val = replace_path_prefix(raw, old_prefix, new_prefix)
        if new_val == raw:
            continue
        ok = apply_path_replacement(node_path, parm_name, new_val)
        if ok:
            success += 1
        else:
            errors.append(f"{node_path}/{parm_name}: Failed to write parameter")

    return success, errors
