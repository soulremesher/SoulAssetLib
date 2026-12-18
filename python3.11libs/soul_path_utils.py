from __future__ import annotations

from functools import lru_cache
import os
import re

_BACKUP_DIR_EXACT = {'backup', 'backups', '_bak', '.bak', 'bak'}
_BACKUP_STEM_RE = re.compile(r'(_bak\d*|\.bak\d*)$', re.IGNORECASE)
_BACKUP_PREFIX_RE = re.compile(r'^(backup|bak)[_\-\.]', re.IGNORECASE)
_COMPOUND_EXTS = ('.bgeo.sc', '.bgeo.gz', '.bgeo.lzma', '.sim.gz', '.tar.gz')


def is_backup_dir_name(name: str) -> bool:
    """True if directory name indicates a backup folder (e.g. 'backup', 'backups', '_bak', 'tool_bak')."""
    if not name:
        return False
    lower = name.lower().strip()
    if 'bak' not in lower and 'back' not in lower:
        return False
    if lower in _BACKUP_DIR_EXACT:
        return True
    if lower.endswith(('_bak', '.bak')):
        return True
    if lower.startswith(('backup_', 'bak_')):
        return True
    return False


def is_backup_file_name(name: str) -> bool:
    """True if filename indicates a backup (e.g. 'foo_bak1.hdanc', 'bar.bak', 'backup_foo.hda')."""
    if not name:
        return False
    lower = name.lower().strip()
    if 'bak' not in lower and 'back' not in lower and not lower.endswith('~'):
        return False
    if lower.endswith(('.bak', '.backup', '~')) or '.bak.' in lower:
        return True
    if lower.endswith(_COMPOUND_EXTS):
        base = lower
        for comp in _COMPOUND_EXTS:
            if lower.endswith(comp):
                base = lower[:-len(comp)]
                break
    else:
        base = os.path.splitext(lower)[0]
    if _BACKUP_STEM_RE.search(base):
        return True
    if _BACKUP_PREFIX_RE.match(base):
        return True
    return False


def is_backup_path(path: str) -> bool:
    """True if path contains any backup folder component or points to a backup file."""
    if not path:
        return False
    norm = path.replace('\\', '/')
    parts = [p for p in norm.split('/') if p]
    if not parts:
        return False
    for dir_part in parts[:-1]:
        if is_backup_dir_name(dir_part):
            return True
    last = parts[-1]
    return is_backup_file_name(last) or is_backup_dir_name(last)



LIBRARY_ROOT_ENVS = ('GSG_LIBRARY_ROOT', 'QUIXEL_LIBRARY_ROOT', 'FAB_LIBRARY_ROOT')


@lru_cache(maxsize=8192)
def realpath_safe(path: str) -> str:
    if not path:
        return path
    path = os.path.normpath(path)
    if os.path.exists(path):
        real = os.path.realpath(path)
        return real[4:] if real.startswith('\\\\?\\') else real
    folder, name = os.path.split(path)
    if folder and os.path.exists(folder):
        real_folder = os.path.realpath(folder)
        real_folder = real_folder[4:] if real_folder.startswith('\\\\?\\') else real_folder
        return os.path.join(real_folder, name)
    return path


def _hou_getenv(var_name: str) -> str | None:
    try:
        import hou
        return hou.getenv(var_name)
    except Exception:
        return None


def get_env_roots() -> list[tuple[str, str]]:
    roots = []
    for var_name in ('JOB', 'ASSETS', 'HIP', 'STUDIO', *LIBRARY_ROOT_ENVS):
        val = _hou_getenv(var_name)
        if val:
            roots.append((f'${var_name}', os.path.normpath(val)))
    roots.sort(key=lambda item: len(item[1]), reverse=True)
    return roots


def get_all_env_roots() -> list[tuple[str, str]]:
    priority = ['SOULASSETLIB_ASSETS', 'SOULASSETLIB_ASSETS_REMOTE', 'ASSETS', 'JOB', 'HIP', 'STUDIO']
    all_env = {k: v for k, v in os.environ.items() if v and len(v) > 3}
    for var_name in priority + list(LIBRARY_ROOT_ENVS):
        if var_name not in all_env:
            val = _hou_getenv(var_name)
            if val and len(val) > 3:
                all_env[var_name] = val
    ordered = [(k, all_env[k]) for k in priority if k in all_env]
    ordered += [(k, v) for k, v in all_env.items() if k not in priority]
    # Aliases are kept: a picker must offer $ASSETS even when $SOULASSETLIB_ASSETS is the same folder.
    roots = [(f'${var_name}', os.path.normpath(var_val)) for var_name, var_val in ordered]
    # Most-specific (longest) root wins; priority breaks ties so e.g.
    # $SOULASSETLIB_ASSETS is preferred over $ASSETS at equal length.
    prio = {name: i for i, name in enumerate(priority)}
    roots.sort(key=lambda item: (-len(item[1]), prio.get(item[0][1:], len(priority))))
    return roots


@lru_cache(maxsize=512)
def _prepare_root(var_expr: str, root_str: str) -> tuple[str, str, str, str, str, str]:
    root_real = realpath_safe(root_str)
    root_cmp = os.path.normcase(os.path.normpath(root_real))
    root_drive = os.path.splitdrive(root_cmp)[0]
    root_with_sep = root_cmp if root_cmp.endswith(os.sep) else root_cmp + os.sep
    return (var_expr, root_str, root_real, root_cmp, root_drive, root_with_sep)


def to_env_relative(abs_path: str, roots: list[tuple[str, str]] | None = None) -> str | None:
    if not abs_path:
        return None
    roots = roots if roots is not None else get_all_env_roots()
    abs_real = realpath_safe(abs_path)
    abs_cmp = os.path.normcase(os.path.normpath(abs_real))
    abs_drive = os.path.splitdrive(abs_cmp)[0]
    for item in roots:
        var_expr, _, root_real, root_cmp, root_drive, root_with_sep = _prepare_root(item[0], item[1])
        if abs_drive != root_drive:
            continue
        if abs_cmp == root_cmp or abs_cmp.startswith(root_with_sep):
            try:
                rel = os.path.relpath(abs_real, root_real).replace(os.sep, '/')
                return var_expr if rel == '.' else f'{var_expr}/{rel}'
            except ValueError:
                continue
    return None


def env_relative_candidates(abs_path: str,
                            roots: list[tuple[str, str]] | None = None) -> list[str]:
    """Every $VAR-relative form of *abs_path*, most-specific root first."""
    roots = roots if roots is not None else get_all_env_roots()
    out: list[str] = []
    for root in roots:
        rel = to_env_relative(abs_path, [root])
        if rel and rel not in out:
            out.append(rel)
    return out


def path_under(child: str, parent: str) -> bool:
    """True when *child* is *parent* or lies under it.
    Both must already be normcase(normpath(...))'d."""
    if not child or not parent:
        return False
    parent_prefix = parent if parent.endswith(os.sep) else parent + os.sep
    return child == parent or child.startswith(parent_prefix)


def paths_overlap(a: str, b: str) -> bool:
    """True when *a* and *b* are the same folder or one lies under the other.
    Both must already be normcase(normpath(...))'d."""
    if not a or not b:
        return False
    # commonpath, not startswith(x + sep): a bare root ('D:\', '\\nas\share') already ends in the separator, so the prefix test never matched its children
    try:
        common = os.path.commonpath([_rooted(a), _rooted(b)])
    except ValueError:
        return False
    return common in (_rooted(a), _rooted(b))


def _rooted(p: str) -> str:
    # a bare UNC share has no tail after splitdrive and commonpath then calls it relative — give it the same shape as 'D:\'
    return p + os.sep if not os.path.splitdrive(p)[1] else p


def path_slash_marker(path: str) -> str:
    return '\\' if '\\' in path and '/' not in path else '/'


def toggle_path_slashes(path: str, current_marker: str) -> str:
    if current_marker == '\\':
        return path.replace('\\', '/')
    return path.replace('/', '\\')
