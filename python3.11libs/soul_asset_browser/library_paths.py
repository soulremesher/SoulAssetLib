"""Per-library import path policies and machine-local variable bindings."""
import os
from . import asset_root, machine_config
from .libraries.base import _expand_path
from soul_path_utils import to_env_relative


def relative(entry):
    return bool(entry.get('use_relative_paths', str(entry.get('path', '')).startswith('$')))


def root(entry, cfg=None):
    cfg = machine_config.load() if cfg is None else cfg
    name = asset_root.variable_name(entry.get('variable'))
    local = cfg.get('library_variable_roots', {}).get(name, '') if name else ''
    value = local or _expand_path(entry.get('path', ''))
    return os.path.normpath(value) if value and os.path.isabs(value) and '$' not in value else ''


def configure(entry, variable, folder=None, use_relative=None, entries=()):
    """Return validated config copies; absolute bindings stay machine-local."""
    name = asset_root.variable_name(variable)
    if variable and not name:
        raise ValueError('Use a variable name such as LIBX, without spaces.')
    cfg = machine_config.load()
    old_name = asset_root.variable_name(entry.get('variable'))
    if old_name and old_name != name and not any(
            e is not entry and asset_root.variable_name(e.get('variable')) == old_name
            for e in entries):
        for key in ('library_variable_roots', 'managed_asset_variables'):
            cfg[key] = dict(cfg.get(key, {}))
            cfg[key].pop(old_name, None)
    folder = folder or root(entry, cfg)
    if not folder or not os.path.isabs(folder) or '$' in folder:
        raise ValueError('Set an absolute library folder on this computer first.')
    folder = os.path.normpath(folder)
    if name:
        reserved = ('SYSTEMROOT', 'TEMP', 'TMP', 'USERPROFILE', 'APPDATA', 'LOCALAPPDATA', 'PYTHONPATH', 'CODEX_HOME')
        if name.upper() in reserved + ('ASSETS', 'HIP', 'HIPNAME', 'JOB', 'HOME', 'PATH', 'HSITE', 'STUDIO') or name.upper().startswith('HOUDINI_') or asset_root.name_conflict(name) and name not in cfg.get('library_variable_roots', {}):
            raise ValueError('This variable is reserved or already used. Choose a library-specific name.')
        if any(e is not entry and asset_root.variable_name(e.get('variable')).casefold() == name.casefold() for e in entries):
            raise ValueError('Another library already uses this variable.')
        bindings = dict(cfg.get('library_variable_roots', {}))
        bindings[name] = folder
        cfg['library_variable_roots'] = bindings
        managed = dict(cfg.get('managed_asset_variables', {}))
        managed[name] = folder
        cfg['managed_asset_variables'] = managed
    enabled = relative(entry) if use_relative is None else bool(use_relative)
    updated = dict(entry, variable=name, use_relative_paths=enabled)
    if enabled:
        stored = '$' + name if name else (asset_root.store_path(folder))
        if not name and not stored.startswith('$'):
            stored = to_env_relative(folder) or stored
        if not stored.startswith('$'):
            raise ValueError('Set this library\'s Houdini variable before enabling relative paths.')
        updated['path'] = stored
    else:
        updated['path'] = folder.replace('\\', '/')
    return updated, cfg


def install(entries, cfg=None):
    cfg = machine_config.load() if cfg is None else cfg
    machine_config.release_unused_variables({asset_root.variable_name(e.get('variable')) for e in entries})
    for entry in entries:
        name = asset_root.variable_name(entry.get('variable'))
        folder = root(entry, cfg)
        if name and folder:
            machine_config._env_put(name, folder)


def reconcile(entries):
    """Retire bindings for removed libraries without touching other settings."""
    cfg = machine_config.load()
    names = {asset_root.variable_name(e.get('variable')) for e in entries}
    old = cfg.get('library_variable_roots', {})
    current = {name: folder for name, folder in old.items() if name in names}
    if current != old:
        cfg['library_variable_roots'] = current
        if not machine_config.save(cfg):
            raise OSError('Could not save library variable bindings.')
    machine_config.release_unused_variables(names)


def path_roots(entries):
    cfg = machine_config.load()
    result = []
    for entry in entries:
        folder = root(entry, cfg)
        if not folder:
            continue
        name = asset_root.variable_name(entry.get('variable'))
        raw = ('$' + name if name else entry.get('path', '')) if relative(entry) else folder
        result.append((raw, folder))
    return result
