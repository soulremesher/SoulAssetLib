from contextvars import ContextVar, copy_context
from types import MappingProxyType
from typing import NamedTuple, Mapping


_environment = ContextVar('soulassetlib_worker_environment', default=None)
_FLAGS = ('SOULASSETLIB_ONDEMAND_CACHE', 'SOULASSETLIB_TRUST_CLOUD_CACHE', 'SOULASSETLIB_DEBUG')


class _Environment(NamedTuple):
    values: Mapping[str, str]
    paths: Mapping[str, str]
    missing: Mapping[str, str]


def current():
    return _environment.get()


def capture(providers):
    from .machine_config import _env_get
    from .libraries.base import _expand_path, leading_env_unset

    roots = {getattr(provider, 'remote_root', '') or '' for provider in providers}
    values = {name: _env_get(name) for name in _FLAGS}
    paths = {raw: _expand_path(raw) for raw in roots}
    missing = {raw: leading_env_unset(raw) for raw in roots}
    context = copy_context()
    context.run(_environment.set, _Environment(
        MappingProxyType(values), MappingProxyType(paths), MappingProxyType(missing)))
    return context
