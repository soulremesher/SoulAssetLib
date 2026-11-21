"""Console verbosity gate and diagnostics ring.

Routine diagnostics (cache misses, per-file thumbnail complaints) are silent for
end users and printed when debug logging is on — the Advanced pref, or
SOULASSETLIB_DEBUG=1 for a session that cannot reach the pref (a panel that fails to
build). Genuine failures go through warn()/exc(always=True) and print
unconditionally. Every line lands in a ring buffer either way, so Copy
Diagnostics can hand over what happened *before* the user thought to turn
debug on.

Line shape is fixed so a bug report parses mechanically (one event per line,
snake_case event first, quoted values, tracebacks only ever after an `exc` line):

    [SoulAssetLib 14:12:09] cache_miss lib="KB3D" reason="fingerprint changed"
"""

import collections
import os
import platform
import threading
import time
import traceback

from . import machine_config

_ENABLED = False
_RING = collections.deque(maxlen=500)
_RING_LOCK = threading.Lock()   # deque iteration raises if a worker appends mid-copy


def set_enabled(on) -> None:
    global _ENABLED
    _ENABLED = bool(on)


def enabled() -> bool:
    return _ENABLED or machine_config._env_truthy('SOULASSETLIB_DEBUG')


def quote(value) -> str:
    if isinstance(value, str):
        return '"' + value.replace('\\', '/').replace('"', '\\"').replace('\n', '\\n') + '"'
    if isinstance(value, bool):
        return '1' if value else '0'
    return str(value)


def kv(fields: dict) -> str:
    return ' '.join('{}={}'.format(k, quote(v)) for k, v in fields.items())


def format_line(event: str, fields: dict) -> str:
    return '[SoulAssetLib {}] {} {}'.format(time.strftime('%H:%M:%S'), event, kv(fields)).rstrip()


def _emit(line: str, show: bool) -> None:
    with _RING_LOCK:
        _RING.append(line)
    if show:
        print(line)


def log(event: str, **fields) -> None:
    """Debug-only: printed when enabled, always recorded."""
    _emit(format_line(event, fields), enabled())


def warn(event: str, **fields) -> None:
    """A genuine failure the user should see regardless of the pref."""
    _emit(format_line(event, fields), True)


def exc(area: str, always: bool = False, **fields) -> None:
    """Call from inside an except block. The traceback follows the `exc` line so
    a reader can attribute it; `always` promotes a swallowed exception to a
    visible failure."""
    show = always or enabled()
    _emit(format_line('exc', dict(area=area, **fields)), show)
    _emit(traceback.format_exc().rstrip(), show)


def environment_lines() -> list:
    """The machine-level half of the diagnostics header; the panel adds the
    session half (renderer, libraries, cache path)."""
    from . import about
    lines = ['build: {}'.format(about.build_string()),
             'edition: {}'.format(about.edition_string())]
    try:
        import hou
        lines.append('houdini: {} {}'.format(hou.applicationVersionString(), _hou_license()))
    except Exception as e:
        lines.append('houdini: (unavailable: {})'.format(e))
    lines.append('platform: {} {}'.format(platform.system(), platform.release()))
    lines.append('python: {}'.format(platform.python_version()))
    lines.append('debug_logging: pref={} env={}'.format(
        quote(_ENABLED), quote(machine_config._env_truthy('SOULASSETLIB_DEBUG'))))
    env = ' '.join('{}={}'.format(name, quote(os.environ.get(name, '')))
                   for name in ('SOULASSETLIB_ASSETS', 'SOULASSETLIB_ASSETS_REMOTE', 'SOULASSETLIB_ONDEMAND_CACHE',
                                'SOULASSETLIB_TRUST_CLOUD_CACHE', 'SOUL_ASSET_BROWSER_CACHE', 'HSITE'))
    lines.append('env: ' + env)
    lines.append('machine_json: {}'.format(quote(machine_config.machine_json_path())))
    return lines


def _hou_license() -> str:
    try:
        import hou
        return hou.licenseCategory().name()
    except Exception:
        return ''


def diagnostics(session_lines) -> str:
    """Header + everything the ring holds, ready for a bug report."""
    out = ['=== SoulAssetLib diagnostics {} ==='.format(time.strftime('%Y-%m-%dT%H:%M:%S'))]
    out.extend(environment_lines())
    out.extend(session_lines)
    with _RING_LOCK:
        ring = list(_RING)
    out.append('=== log ({} lines, newest last) ==='.format(len(ring)))
    out.extend(ring)
    return '\n'.join(out)


if __name__ == '__main__':
    # Run as: python -m soul_asset_browser.debug_log
    import contextlib
    import io
    set_enabled(False)
    os.environ.pop('SOULASSETLIB_DEBUG', None)
    assert not enabled()
    os.environ['SOULASSETLIB_DEBUG'] = '1'
    assert enabled(), 'env override must win while the pref is off'
    os.environ['SOULASSETLIB_DEBUG'] = '0'
    assert not enabled(), "'0' must read as off, not as a set variable"
    set_enabled(True)
    assert enabled()
    os.environ.pop('SOULASSETLIB_DEBUG', None)
    assert enabled(), 'pref must hold without the env var'
    set_enabled(False)
    assert not enabled()

    line = format_line('cache_miss', dict(lib='KB3D', reason='say "hi"\nnow', path='C:\\x', on=True, n=3))
    assert line.endswith('cache_miss lib="KB3D" reason="say \\"hi\\"\\nnow" path="C:/x" on=1 n=3'), line
    assert line.startswith('[SoulAssetLib ') and line.count('\n') == 0

    with _RING_LOCK:
        _RING.clear()
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        log('quiet', a=1)
        warn('loud', b=2)
        try:
            raise ValueError('boom')
        except ValueError:
            exc('unit', always=False)
    assert 'quiet' not in buf.getvalue() and 'loud' in buf.getvalue() and 'boom' not in buf.getvalue()
    assert len(_RING) == 4 and 'ValueError: boom' in _RING[3], list(_RING)
    text = diagnostics(['renderer: test'])
    assert text.startswith('=== SoulAssetLib diagnostics ') and 'renderer: test' in text
    assert text.index('=== log (4 lines') < text.index('ValueError: boom')
    print('ok')
