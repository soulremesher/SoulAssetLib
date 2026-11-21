"""Register library HDAs with Houdini without altering its search-path variables.

File discovery never calls HOM on a worker thread. Startup discovery has a fixed
budget; the regular library scan supplies the complete list and persists it for
the next launch. The index stores paths relative to each configured library.
"""
import json
import fnmatch
import os
from pathlib import Path
import threading
import time

from . import machine_config
from .asset_updates import HDA_EXTENSIONS

_installed = {}


def _index_path():
    return str(Path(machine_config.machine_json_path()).with_name('hda-libraries.json'))


def _load_index():
    try:
        data = json.loads(Path(_index_path()).read_text(encoding='utf-8'))
        if not isinstance(data, dict):
            return {}
        from .fs_utils import is_backup_path
        cleaned = {}
        changed = False
        for key, values in data.items():
            if isinstance(values, list):
                filtered = [p for p in values if isinstance(p, str) and not is_backup_path(p)]
                if len(filtered) != len(values):
                    changed = True
                cleaned[key] = filtered
        if changed:
            try:
                _save_index(cleaned)
            except Exception:
                pass
        return cleaned
    except (OSError, ValueError):
        return {}


def _save_index(data):
    from .fs_utils import atomic_write_json
    atomic_write_json(_index_path(), data, indent=2)


def configured_libraries():
    path = Path(__file__).resolve().parents[2] / 'user_libraries.json'
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        return data if isinstance(data, list) else data.get('libraries', [])
    except (OSError, ValueError, AttributeError):
        return []


def _roots(entries, cfg):
    from .library_paths import root
    disabled = set(machine_config.disabled_names(cfg))
    result = []
    for entry in entries:
        if entry.get('name') in disabled:
            continue
        folder = root(entry, cfg)
        if folder:
            key = 'variable:' + entry['variable'] if entry.get('variable') else 'library:' + entry.get('name', folder)
            result.append((key, os.path.normpath(folder)))
    return result


def _relative(path, folder):
    try:
        relative = os.path.relpath(path, folder)
    except ValueError:
        return None
    if relative == '..' or relative.startswith('..' + os.sep) or os.path.isabs(relative):
        return None
    return relative.replace('\\', '/')


def _indexed_path(folder, relative):
    if not isinstance(relative, str) or relative.startswith(('/', '\\')):
        return None
    value = relative.replace('\\', '/')
    if any(p in ('..', '') for p in value.split('/')) or ':' in value:
        return None
    target = os.path.join(folder, *value.split('/'))
    return target if Path(target).suffix.lower() in HDA_EXTENSIONS else None


def _compile_policy(entry, cfg):
    def patterns(raw):
        values = [value.strip().lower() for value in (raw or '').split(',') if value.strip()]
        return tuple('*' + value if value.startswith('.') and not any(c in value for c in '*?[') else value for value in values)

    return (
        patterns(entry.get('ignore', '')),
        patterns(entry.get('ignore_dirs', '')),
        tuple(v.lower() for v in machine_config.skipped_dirs(entry.get('name', ''), cfg)),
    )


def _allowed(relative, entry, cfg, compiled=None):
    """Use the library's file/folder exclusions for automatic discovery too."""
    from .fs_utils import is_backup_path
    if is_backup_path(relative):
        return False
    parts = relative.replace('\\', '/').split('/')
    if any(part.startswith('.') for part in parts):
        return False
    ignore_files, ignore_dirs, skipped = _compile_policy(entry, cfg) if compiled is None else compiled
    if ignore_files and any(fnmatch.fnmatch(parts[-1].lower(), pattern) for pattern in ignore_files):
        return False
    folders = parts[:-1]
    if ignore_dirs and any(fnmatch.fnmatch(folder.lower(), pattern) for folder in folders for pattern in ignore_dirs):
        return False
    if skipped:
        prefixes = ['/'.join(folders[:i+1]).lower() for i in range(len(folders))]
        return not any(fnmatch.fnmatch(prefix, value) for prefix in prefixes for value in skipped)
    return True


def install_paths(paths, force_reload=False):
    """Main-thread HOM only. Preserve existing user definition preferences."""
    if threading.current_thread() is not threading.main_thread():
        raise RuntimeError('Digital asset installation must run on the Houdini main thread.')
    errors = {}
    from .fs_utils import is_backup_path
    try:
        import hou
        loaded = {os.path.normcase(os.path.normpath(p)) for p in hou.hda.loadedFiles()}
        for p in list(hou.hda.loadedFiles()):
            if is_backup_path(p):
                try:
                    hou.hda.uninstallFile(p, change_oplibraries_file=False)
                    loaded.discard(os.path.normcase(os.path.normpath(p)))
                except Exception:
                    pass
    except (ImportError, AttributeError):
        return {}
    for raw in dict.fromkeys(paths):
        path = os.path.normpath(raw)
        if is_backup_path(path):
            continue
        key = os.path.normcase(path)
        try:
            from .fs_utils import skip_heavy_online_only
            if skip_heavy_online_only(path):
                continue
            stat = os.stat(path)
            signature = (stat.st_mtime_ns, stat.st_size)
            previous = _installed.get(key)
            if not force_reload and previous == signature and key in loaded:
                continue
            if key in loaded and (force_reload or previous is not None and previous != signature):
                hou.hda.reloadFile(path)
            else:
                hou.hda.installFile(path, change_oplibraries_file=False)
            _installed[key] = signature
            loaded.add(key)
        except Exception as exc:
            errors[path] = str(exc)
    if errors:
        from . import debug_log
        for path, reason in errors.items():
            debug_log.log('hda_registration', path=path, reason=reason)
    return errors


def register_entries(entries, libraries=None, cfg=None):
    """Reuse the completed scanner listing; never recursively walk from the UI."""
    from .fs_utils import is_backup_path
    cfg = machine_config.load() if cfg is None else cfg
    roots = _roots(configured_libraries() if libraries is None else libraries, cfg)
    index = _load_index()
    changed = False
    paths = []
    for entry in entries:
        path = entry.metadata.get('file', '')
        if not entry.metadata.get('hda_library') or Path(path).suffix.lower() not in HDA_EXTENSIONS or is_backup_path(path):
            continue
        for key, folder in roots:
            relative = _relative(path, folder)
            if relative is None or is_backup_path(relative):
                continue
            known = index.get(key, [])
            known = known if isinstance(known, list) else []
            if relative not in known:
                index[key] = sorted(set(known + [relative]))
                changed = True
            paths.append(path)
            break
    if changed:
        _save_index(index)
    return install_paths(paths)


def startup(libraries=None, cfg=None, budget=0.35):
    """Bounded disk discovery followed by main-thread definition installation."""
    from .fs_utils import is_backup_path, is_backup_dir_name, is_backup_file_name
    cfg = machine_config.load() if cfg is None else cfg
    libraries = configured_libraries() if libraries is None else libraries
    roots = _roots(libraries, cfg)
    policies = {}
    for entry in libraries:
        for key, folder in _roots([entry], cfg):
            policies[key] = (entry, _compile_policy(entry, cfg))
    if not roots:
        return {}
    index = _load_index()
    found, lock, stop = {}, threading.Lock(), threading.Event()
    deadline = time.monotonic() + budget

    def discover():
        from .fs_utils import skip_heavy_online_only

        def expired():
            return stop.is_set() or time.monotonic() >= deadline

        def add(key, folder, path):
            if expired() or is_backup_path(path):
                return
            relative = _relative(path, folder)
            entry_cfg, compiled = policies[key]
            if relative is None or is_backup_path(relative) or not _allowed(relative, entry_cfg, cfg, compiled):
                return
            try:
                if not os.path.isfile(path):
                    return
                # Do not hydrate a cloud-only file merely because it is listed.
                if skip_heavy_online_only(path):
                    return
                with lock:
                    found[path] = (key, relative)
            except OSError:
                pass

        # Known files take priority over new discovery in large libraries.
        for key, folder in roots:
            known = index.get(key, [])
            for relative in known if isinstance(known, list) else []:
                if expired():
                    return
                if is_backup_path(relative):
                    continue
                path = _indexed_path(folder, relative)
                if path:
                    add(key, folder, path)
        for key, folder in roots:
            entry_cfg, compiled = policies[key]
            for directory, subdirs, files in os.walk(folder, followlinks=False):
                if expired():
                    return
                subdirs[:] = [d for d in subdirs if not d.startswith('.')
                              and not is_backup_dir_name(d)
                              and _allowed(_relative(os.path.join(directory, d, '__discovery__.hda'), folder), entry_cfg, cfg, compiled)]
                for name in files:
                    if expired():
                        return
                    if is_backup_file_name(name):
                        continue
                    if Path(name).suffix.lower() in HDA_EXTENSIONS:
                        add(key, folder, os.path.join(directory, name))

    thread = threading.Thread(target=discover, daemon=True)
    thread.start()
    thread.join(max(0.0, budget))
    stop.set()
    with lock:
        ready = dict(found)
    changed = False
    for path, (key, relative) in ready.items():
        if relative is not None and not is_backup_path(relative) and relative not in index.get(key, []):
            index[key] = sorted(set(index.get(key, []) + [relative]))
            changed = True
    if changed:
        _save_index(index)
    return install_paths(ready)
