"""Machine-local preferences and explicit per-library environment bindings. Legacy base roots remain internal resolution aliases and are never exported. Configuration is cached until the file changes. Qt-free for startup use."""

import json
import os
import threading
from copy import deepcopy
import re

from .worker_environment import current as _worker_environment

_options = {}


def set_option(name, value):
    _options[name] = str(value)


def thumbnail_root():
    return _env_get('SOUL_ASSET_BROWSER_CACHE') or os.path.join(
        os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), 'cache', 'thumbs')


def _env_get(name: str) -> str:
    if name in _options:
        return _options[name]
    captured = _worker_environment()
    if captured is not None and name in captured.values:
        return captured.values[name]
    if threading.current_thread() is not threading.main_thread():
        return os.environ.get(name, '').strip()
    try:
        import hou
        return (hou.getenv(name) or '').strip()
    except Exception:
        return os.environ.get(name, '').strip()


def _env_truthy(name: str) -> bool:
    return _env_get(name).lower() in ('1', 'on', 'true', 'yes')


_written_variables = {}


def _env_put(name: str, value: str):
    # forward slashes: Houdini re-expands these vars into strings it evals
    # (e.g. Stage Manager's drop HUD) where backslash escapes warn or raise
    value = value.replace('\\', '/')
    previous = _written_variables.get(name, (_env_get(name) or None, None))[0]
    _written_variables[name] = (previous, value)
    os.environ[name] = value
    try:
        import hou
        hou.putenv(name, value)
    except Exception:
        pass


def release_unused_variables(names):
    """Restore only variables this session owns; preserve later external edits."""
    for name in list(_written_variables):
        if name in names:
            continue
        previous, written = _written_variables.pop(name)
        if _env_get(name) != written:
            continue
        if previous is None:
            os.environ.pop(name, None)
            try:
                import hou
                hou.unsetenv(name)
            except Exception:
                pass
        else:
            os.environ[name] = previous
            try:
                import hou
                hou.putenv(name, previous)
            except Exception:
                pass


def _pref_parent_dir() -> str:
    import hou
    return os.path.dirname(os.path.normpath(hou.homeHoudiniDirectory()))


def machine_json_path() -> str:
    try:
        return os.path.join(_pref_parent_dir(), 'soulassetlib', 'machine.json')
    except Exception:
        return os.path.expanduser('~/.soulassetlib/machine.json')


_migration_tried = False


def _migrate_legacy() -> dict:
    global _migration_tried
    _migration_tried = True
    import glob
    try:
        parent = _pref_parent_dir()
    except Exception:
        return {}
    # Tests monkeypatch machine_json_path(); never seed their sandbox from real
    # per-version files.
    canonical = os.path.join(parent, 'soulassetlib', 'machine.json')
    if os.path.normpath(machine_json_path()) != os.path.normpath(canonical):
        return {}
    try:
        pattern = os.path.join(parent, 'houdini*', 'soulassetlib', 'machine.json')
        legacy = sorted(glob.glob(pattern), key=os.path.getmtime)
    except Exception:
        return {}
    merged = {}
    for path in legacy:
        try:
            with open(path, 'r') as f:
                data = json.load(f)
            if isinstance(data, dict):
                merged.update(data)
        except Exception:
            continue
    if merged:
        save(merged)
    return merged


_load_lock = threading.RLock()
_load_signature = None
_load_data = None


def _load_uncached() -> dict:
    try:
        with open(machine_json_path(), 'r') as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        if not _migration_tried and not os.path.exists(machine_json_path()):
            return _migrate_legacy()
        return {}



def load() -> dict:
    global _load_signature, _load_data
    path = machine_json_path()
    try:
        stat = os.stat(path)
        signature = (path, stat.st_mtime_ns, stat.st_size)
    except OSError:
        signature = (path, None)
    with _load_lock:
        if _load_data is None or signature != _load_signature:
            _load_data = _load_uncached()
            _load_signature = signature
        return deepcopy(_load_data)


def save(cfg: dict) -> bool:
    try:
        from .fs_utils import atomic_write_json
        atomic_write_json(machine_json_path(), cfg, indent=2)
        global _load_signature
        _load_signature = None
        return True
    except Exception:
        return False


def disabled_names(cfg: dict = None) -> list:
    if cfg is None:
        cfg = load()
    raw = cfg.get('disabled_libraries', [])
    if not isinstance(raw, list):
        return []
    return [str(n) for n in raw]


def set_library_disabled(name: str, disabled: bool) -> bool:
    cfg = load()
    names = set(disabled_names(cfg))
    if disabled:
        names.add(name)
    else:
        names.discard(name)
    cfg['disabled_libraries'] = sorted(names)
    return save(cfg)


def _norm_rel(rel: str) -> str:
    return rel.replace('\\', '/').strip('/')


def skipped_dir_items(name: str, cfg: dict = None) -> list:
    """(path, label) pairs this machine does not scan for library *name*: root-relative,
    '/' separators, disk case kept; a path may be a glob (a vendor collection spread over
    sibling folders, e.g. materials/GSG_MC001_*) and the label names it in the tree."""
    if cfg is None:
        cfg = load()
    raw = cfg.get('skipped_dirs', {})
    if not isinstance(raw, dict):
        return []
    vals = raw.get(name, [])
    if not isinstance(vals, list):
        return []
    seen = {}
    for v in vals:
        if isinstance(v, dict):
            path, label = _norm_rel(str(v.get('path', ''))), str(v.get('label', '') or '')
        else:
            path, label = _norm_rel(str(v)), ''
        if path:
            seen.setdefault(path.lower(), (path, label or path))
    return sorted(seen.values(), key=lambda it: it[0].lower())


def skipped_dirs(name: str, cfg: dict = None) -> list:
    return [path for path, _label in skipped_dir_items(name, cfg)]


def set_dir_skipped(name: str, rel: str, skipped: bool, label: str = '') -> bool:
    cfg = load()
    key = _norm_rel(rel)
    if not key:
        return False
    items = [it for it in skipped_dir_items(name, cfg) if it[0].lower() != key.lower()]
    if skipped:
        items.append((key, label or key))
    table = cfg.get('skipped_dirs') if isinstance(cfg.get('skipped_dirs'), dict) else {}
    if items:
        table[name] = [path if label == path else {'path': path, 'label': label}
                       for path, label in sorted(items, key=lambda it: it[0].lower())]
    else:
        table.pop(name, None)
    cfg['skipped_dirs'] = table
    return save(cfg)


def drop_skipped_dirs(name: str) -> bool:
    cfg = load()
    table = cfg.get('skipped_dirs') if isinstance(cfg.get('skipped_dirs'), dict) else {}
    if name not in table:
        return True
    table.pop(name)
    cfg['skipped_dirs'] = table
    return save(cfg)


def rename_skipped_dirs(old_name: str, new_name: str) -> bool:
    cfg = load()
    table = cfg.get('skipped_dirs') if isinstance(cfg.get('skipped_dirs'), dict) else {}
    if old_name not in table:
        return True
    table[new_name] = table.pop(old_name)
    cfg['skipped_dirs'] = table
    return save(cfg)


def show_skipped_dirs(cfg: dict = None) -> bool:
    if cfg is None:
        cfg = load()
    return bool(cfg.get('show_skipped_dirs', True))


def prefetch_on_select(cfg: dict = None) -> bool:
    if cfg is None:
        cfg = load()
    return bool(cfg.get('prefetch_on_select', False))


def set_prefetch_on_select(enabled: bool) -> bool:
    cfg = load()
    cfg['prefetch_on_select'] = bool(enabled)
    return save(cfg)


def apply_env(cfg: dict):
    """Register only variables explicitly configured for user libraries."""
    for key in ('SOULASSETLIB_ONDEMAND_CACHE', 'SOULASSETLIB_TRUST_CLOUD_CACHE'):
        if key in cfg:
            set_option(key, cfg[key])
    # Legacy base roots remain resolvable without creating global variables.
    for name, value in cfg.items():
        if name in ('SOULASSETLIB_ASSETS', 'SOULASSETLIB_ASSETS_REMOTE') and isinstance(value, str):
            set_option(name, value)
    bindings = cfg.get('library_variable_roots', {})
    if isinstance(bindings, dict):
        for name, folder in bindings.items():
            if re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', name) and isinstance(folder, str):
                _env_put(name, folder)
