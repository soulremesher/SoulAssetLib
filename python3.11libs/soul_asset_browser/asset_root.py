import os
import re

from soul_path_utils import get_all_env_roots
from . import machine_config


DEFAULT_VARIABLE = ''


def managed_variables(cfg=None):
    cfg = machine_config.load() if cfg is None else cfg
    values = cfg.get('managed_asset_variables', {})
    return values if isinstance(values, dict) else {}


def is_managed(name):
    return bool(name and (name == DEFAULT_VARIABLE or name in managed_variables()))


def name_conflict(name):
    if name in ('ASSETS', 'HIP', 'HIPNAME', 'JOB', 'HOME', 'PATH', 'HSITE', 'STUDIO') or name.startswith('HOUDINI_'):
        return True
    return bool(machine_config._env_get(name) and not is_managed(name))


def with_managed_root(cfg, name, root, preserve_existing=False):
    if not variable_name(name) or name_conflict(name):
        raise ValueError('This variable name is already in use. Choose another name.')
    existing = resolved_root(name)
    if preserve_existing and existing and os.path.normcase(existing) != os.path.normcase(os.path.normpath(root)):
        raise ValueError('This variable points to a different folder. Choose another name.')
    cfg = dict(cfg)
    values = dict(managed_variables(cfg))
    values[name] = root
    cfg['managed_asset_variables'] = values
    if name == DEFAULT_VARIABLE:
        cfg[name] = root
    return cfg


def rename_library_paths(entries, old, new):
    pattern = re.compile(r'\$(?:\{' + re.escape(old) + r'\}|' + re.escape(old) + r'(?![A-Za-z0-9_]))')
    return [dict(entry, **{key: pattern.sub(lambda match: '${' + new + '}', value)
                          for key, value in entry.items()
                          if key in ('path', 'remote_root') and isinstance(value, str)})
            for entry in entries]


def variable_name(value):
    value = str(value or '').strip()
    if value.startswith('${') and value.endswith('}'):
        value = value[2:-1]
    else:
        value = value.removeprefix('$')
    return value if re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', value) else ''


def preferred_variable():
    return variable_name(machine_config.load().get('asset_root_variable', '')) or ''


def resolved_root(name):
    value = machine_config._env_get(name)
    if not value:
        return ''
    from .libraries.base import _expand_path
    value = _expand_path(value)
    return os.path.normpath(value) if os.path.isabs(value) and '$' not in value and '%' not in value else ''


def variable_options():
    from .libraries.base import _isdir_no_hang
    managed = set(managed_variables())
    names = {expr[1:] for expr, _ in get_all_env_roots()} | managed
    valid_names = sorted(name for name in names
                         if name
                         and (name in managed or _isdir_no_hang(resolved_root(name), timeout=0.025)))
    if DEFAULT_VARIABLE and DEFAULT_VARIABLE in valid_names:
        return [DEFAULT_VARIABLE] + [n for n in valid_names if n != DEFAULT_VARIABLE]
    return valid_names


def store_path(path, name=None):
    name = name or preferred_variable()
    root = resolved_root(name)
    if not root or not os.path.isabs(path):
        return path
    try:
        relative = os.path.relpath(path, root)
    except ValueError:
        return path
    if relative == os.pardir or relative.startswith(os.pardir + os.sep):
        return path
    return '$' + name if relative == '.' else '${}/{}'.format(name, relative.replace(os.sep, '/'))
