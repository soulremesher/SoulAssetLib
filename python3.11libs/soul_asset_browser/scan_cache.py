"""
Disk-based scan cache for library providers.

Each provider gets one JSON file keyed by a hash of the provider's scan identity.
The file stores a directory fingerprint (mtime of root + 4 levels of subdirs) and
the serialised AssetEntry list.  On load, the stored fingerprint is compared to the
current one; a mismatch means the library has changed and a fresh scan is needed.

Atomic writes (write-to-tmp then os.replace) prevent corrupt cache files.
"""

import hashlib
import itertools
import json
import os
import platform
import threading
import time
from pathlib import Path
from typing import List, Optional

from .libraries.base import AssetEntry, LibraryProvider, _ScanAborted
from . import debug_log

try:
    from .detection_stamp import DETECTION_STAMP
except ImportError:
    DETECTION_STAMP = {}

_SCHEMA_VERSION = 17

# provider_name -> (timestamp, reason) for the most recent cache miss — debugging surface ("why did my library re-scan?")
LAST_MISS_REASONS: dict = {}

_CACHE_PUBLISH_LOCK = threading.RLock()
_CACHE_GENERATION_LOCK = threading.Lock()
_CACHE_GENERATIONS = {}
_CACHE_GENERATION_COUNTER = itertools.count(1)
_CACHE_GENERATION_DROPPED = object()


def _generation_key(provider: LibraryProvider, cache_dir: str):
    return (os.path.normcase(os.path.abspath(cache_dir)), provider.name)


def _generation_name_key(provider_name: str, cache_dir: str):
    return (os.path.normcase(os.path.abspath(cache_dir)), provider_name)


def begin_scan_cache_generation(provider: LibraryProvider, cache_dir: str):
    if not cache_dir:
        return None
    key = _generation_key(provider, cache_dir)
    with _CACHE_GENERATION_LOCK:
        token = (next(_CACHE_GENERATION_COUNTER), threading.Event())
        _CACHE_GENERATIONS[key] = token
        provider._scan_cache_generation = (key, token)
    return token


def invalidate_scan_cache_generation(provider: LibraryProvider, generation=None,
                                     cache_dir: Optional[str] = None) -> None:
    if generation is None:
        state = getattr(provider, '_scan_cache_generation', None)
        if not state:
            return
        key, token = state
    else:
        if not cache_dir:
            return
        key = _generation_key(provider, cache_dir)
        token = generation
    with _CACHE_GENERATION_LOCK:
        token[1].set()
        if _CACHE_GENERATIONS.get(key) is token:
            _CACHE_GENERATIONS[key] = None


def _invalidate_scan_cache_name(provider_name: str, cache_dir: str) -> None:
    key = _generation_name_key(provider_name, cache_dir)
    with _CACHE_GENERATION_LOCK:
        token = _CACHE_GENERATIONS.get(key)
        if token is not None and token is not _CACHE_GENERATION_DROPPED:
            token[1].set()
        _CACHE_GENERATIONS[key] = _CACHE_GENERATION_DROPPED


def _ensure_scan_cache_generation(provider: LibraryProvider, cache_dir: str):
    key = _generation_key(provider, cache_dir)
    state = getattr(provider, '_scan_cache_generation', None)
    with _CACHE_GENERATION_LOCK:
        current = _CACHE_GENERATIONS.get(key)
        if current is _CACHE_GENERATION_DROPPED:
            raise _ScanAborted()
        if state and state[0] == key:
            token = state[1]
            if current is token and not token[1].is_set():
                return token
            if current is not None or not token[1].is_set():
                raise _ScanAborted()
        elif current is not None:
            raise _ScanAborted()
        token = (next(_CACHE_GENERATION_COUNTER), threading.Event())
        _CACHE_GENERATIONS[key] = token
        provider._scan_cache_generation = (key, token)
        return token


def _generation_is_current(provider: LibraryProvider, cache_dir: str, token) -> bool:
    key = _generation_key(provider, cache_dir)
    with _CACHE_GENERATION_LOCK:
        return _CACHE_GENERATIONS.get(key) is token and not token[1].is_set()


def _assert_publish_current(provider: LibraryProvider, cache_dir: str, token) -> None:
    abort = getattr(provider, '_abort_scan', None)
    if not _generation_is_current(provider, cache_dir, token) or (abort is not None and abort()):
        raise _ScanAborted()


def _before_publish(_provider: LibraryProvider, _path: str) -> None:
    return None


def _record_miss(provider_name: str, reason: str) -> None:
    # Recorded unconditionally, printed only under debug: a first scan of a new
    # library misses by definition, so this is expected traffic, not a fault.
    LAST_MISS_REASONS[provider_name] = (time.time(), reason)
    debug_log.log('cache_miss', lib=provider_name, reason=reason)


def _ago(ts) -> str:
    if not ts:
        return 'unknown time'
    try:
        secs = max(0, int(time.time() - ts))
    except (TypeError, ValueError, OverflowError):
        return 'unknown time'
    if secs < 90:
        return '{}s ago'.format(secs)
    if secs < 5400:
        return '{}m ago'.format(secs // 60)
    if secs < 172800:
        return '{}h ago'.format(secs // 3600)
    return '{}d ago'.format(secs // 86400)


def _index_path(cache_dir: str) -> str:
    return os.path.join(cache_dir, 'scan_index.json')


def _identity_diff(old: str, new: str) -> str:
    old_lines, new_lines = old.split('\n'), new.split('\n')
    changed = ['{!r} -> {!r}'.format(o, n) for o, n in zip(old_lines, new_lines) if o != n]
    # the detect= field is appended only when bumped, so length deltas are the common case — name the lines
    for line in new_lines[len(old_lines):]:
        changed.append('added {!r}'.format(line))
    for line in old_lines[len(new_lines):]:
        changed.append('removed {!r}'.format(line))
    return '; '.join(changed)


def _rekey_hint(provider: LibraryProvider, cache_dir: str) -> str:
    try:
        with open(_index_path(cache_dir), 'r', encoding='utf-8') as fh:
            last = json.load(fh).get(provider.name, '')
    except Exception:
        return ''
    if not isinstance(last, str) or not last:
        return ' (no previous save recorded for this library)'
    diff = _identity_diff(last, _provider_scan_identity(provider))
    if diff:
        return ' — identity re-keyed since last save: ' + diff
    return ' (identity unchanged — file was deleted externally)'


def _write_index(idx: dict, cache_dir: str) -> None:
    try:
        from .fs_utils import atomic_write_json
        atomic_write_json(_index_path(cache_dir), idx, indent=1, ensure_ascii=False)
    except Exception:
        pass


def _identity_cache_path(identity: str, cache_dir: str) -> str:
    key = hashlib.md5(identity.encode('utf-8')).hexdigest()
    return os.path.join(cache_dir, f"scan_{key}.json")


def _update_index(provider: LibraryProvider, cache_dir: str, generation=None) -> None:
    if generation is not None:
        _assert_publish_current(provider, cache_dir, generation)
    try:
        with open(_index_path(cache_dir), 'r', encoding='utf-8') as fh:
            idx = json.load(fh)
    except Exception:
        idx = {}
    if not isinstance(idx, dict):
        idx = {}
    new = _provider_scan_identity(provider)
    old = idx.get(provider.name)
    if isinstance(old, str) and old and old != new:
        if generation is not None:
            _assert_publish_current(provider, cache_dir, generation)
        # identity re-keyed (detection bump / type change) — the old file is unreachable, don't let it rot
        try:
            os.unlink(_identity_cache_path(old, cache_dir))
        except OSError:
            pass
    if generation is not None:
        _assert_publish_current(provider, cache_dir, generation)
    idx[provider.name] = new
    _write_index(idx, cache_dir)
    if generation is not None:
        _assert_publish_current(provider, cache_dir, generation)


def _finish_cache_publish(provider: LibraryProvider, cache_dir: str,
                          path: str, generation) -> None:
    try:
        _update_index(provider, cache_dir, generation)
    except _ScanAborted:
        try:
            os.unlink(path)
        except OSError:
            pass
        try:
            with open(_index_path(cache_dir), 'r', encoding='utf-8') as fh:
                idx = json.load(fh)
        except Exception:
            idx = {}
        identity = _provider_scan_identity(provider)
        if isinstance(idx, dict) and idx.get(provider.name) == identity:
            idx.pop(provider.name)
            _write_index(idx, cache_dir)
        raise


def rename_cached_scan(old_name: str, new_name: str, cache_dir: str) -> None:
    if not cache_dir or old_name == new_name:
        return
    _invalidate_scan_cache_name(old_name, cache_dir)
    with _CACHE_PUBLISH_LOCK:
        try:
            with open(_index_path(cache_dir), 'r', encoding='utf-8') as fh:
                idx = json.load(fh)
        except (OSError, ValueError):
            idx = {}
        if not isinstance(idx, dict):
            idx = {}
        idx = {name: identity for name, identity in idx.items() if isinstance(identity, str) and identity}
        if old_name not in idx:
            found = {}
            for path in Path(cache_dir).glob('*.json'):
                try:
                    data = json.loads(path.read_text(encoding='utf-8'))
                    identity = data.get('provider_identity', '')
                    parts = identity.split('\n')
                    if data.get('schema_version') == _SCHEMA_VERSION and len(parts) >= 3:
                        stamp = path.stat().st_mtime
                        if stamp >= found.get(parts[2], (0, ''))[0]:
                            found[parts[2]] = (stamp, identity)
                except (OSError, ValueError, AttributeError):
                    continue
            idx = {**{name: value[1] for name, value in found.items()}, **idx}
        if old_name not in idx:
            return
        idx[new_name] = idx.pop(old_name)
        from .fs_utils import atomic_write_json
        # Keep the old identity for cap-only lookup; enabling the renamed library still rescans.
        atomic_write_json(_index_path(cache_dir), idx, indent=1, ensure_ascii=False)


def drop_cached_scan(provider_name: str, cache_dir: str) -> None:
    """Delete a library's saved scan + index entry when it is renamed or removed."""
    if not cache_dir or not provider_name:
        return
    _invalidate_scan_cache_name(provider_name, cache_dir)
    # UI callers may briefly wait here so a removed entry cannot be resurrected by a concurrent final publish.
    with _CACHE_PUBLISH_LOCK:
        try:
            with open(_index_path(cache_dir), 'r', encoding='utf-8') as fh:
                idx = json.load(fh)
        except Exception:
            return
        if not isinstance(idx, dict):
            return
        old = idx.pop(provider_name, None)
        if old is None:
            return
        if isinstance(old, str):
            try:
                os.unlink(_identity_cache_path(old, cache_dir))
            except OSError:
                pass
        _write_index(idx, cache_dir)


# ---------------------------------------------------------------------------
# Fingerprinting
# ---------------------------------------------------------------------------

def _collect_mtimes(path: str, depth: int, out: list, _mtime=None, progress_cb=None,
                    abort=None):
    if abort is not None and abort():
        raise _ScanAborted()
    # _mtime lets a parent pass the child's already-known mtime from its
    # os.scandir DirEntry (cached, free on Windows) instead of forcing a second
    # stat per directory — same output, ~35% fewer syscalls on big trees.
    if _mtime is None:
        try:
            _mtime = os.path.getmtime(path)
        except OSError:
            return
    out.append(f"{path}:{_mtime:.3f}")
    if progress_cb is not None:
        progress_cb(len(out))
    if depth > 0:
        try:
            dirs = []
            with os.scandir(path) as it:
                for entry in it:
                    if abort is not None and abort():
                        raise _ScanAborted()
                    try:
                        if entry.is_dir():
                            dirs.append(entry)
                    except OSError:
                        continue
            dirs.sort(key=lambda e: e.name)
        except OSError:
            return
        for entry in dirs:
            if abort is not None and abort():
                raise _ScanAborted()
            try:
                cm = entry.stat().st_mtime
            except OSError:
                continue
            _collect_mtimes(entry.path, depth - 1, out, _mtime=cm,
                            progress_cb=progress_cb, abort=abort)


def _dir_fingerprint(root: str, progress_cb=None, count_out: list = None,
                     abort=None) -> str:
    """Return an MD5 hex string based on the mtime of root and 4 levels of subdirs.

    Depth-4 covers:
      GSG:    root → materials/hdris/models/textures/ → individual collection dirs → files
      Quixel: root → Downloaded/Custom/ → surface/3d/3dplant/atlas/ → asset folders
      User:   root → vendor → collection → asset folder → per-asset subfolders
    (depth 3 missed deletes inside a user lib's per-asset subfolders; the extra
    level costs ~100ms across all libraries, paid in the scan worker)

    progress_cb (optional): called with a running "folders checked" count,
    throttled to ~150ms — this walk can be genuinely slow against a remote/
    cloud-backed root (found 2026-07-24: a plain blocking os.scandir per
    folder, same class of issue as the scan walk itself), and previously gave
    zero feedback while it ran.

    count_out (optional): if given, the final folder count is appended to it —
    lets a caller record "how many folders this walk touched" for next time,
    without walking twice just to count first.

    abort (optional): checked once per directory; when it turns true the walk
    raises _ScanAborted instead of finishing — this walk previously had NO
    cancel path at all, so a Reload against a slow cloud root was committed to
    the full multi-minute walk once started.
    """
    items: list = []
    _cb = None
    if progress_cb is not None:
        _last_t = [0.0]
        def _cb(n):
            _now = time.monotonic()
            if _now - _last_t[0] >= 0.15:
                _last_t[0] = _now
                progress_cb(n)
    _collect_mtimes(root, depth=4, out=items, progress_cb=_cb, abort=abort)
    if count_out is not None:
        count_out.append(len(items))
    return hashlib.md5('\n'.join(items).encode('utf-8')).hexdigest()


# ---------------------------------------------------------------------------
# Cache file path
# ---------------------------------------------------------------------------

def _cache_file(provider: LibraryProvider, cache_dir: str) -> str:
    return _identity_cache_path(_provider_scan_identity(provider), cache_dir)


def _effective_synced(provider: LibraryProvider) -> bool:
    """True when the local directory-fingerprint walk should be SKIPPED for
    this provider — either the old on-demand-SMB opt-in (synced_cache_mode +
    remote_root + the per-machine SOULASSETLIB_ONDEMAND_CACHE opt-in — local tree is
    partial, trust the shared index) or a cloud-sync-backed root (Dropbox/
    OneDrive/iCloud/Synology Drive — local tree is complete, just too slow to
    stat; see LibraryProvider._on_demand for the full reasoning on both). Use
    this (not the raw synced_cache_mode flag) for cache validation, because a
    machine/library that qualifies for neither DOES need fingerprinting."""
    fn = getattr(provider, '_on_demand', None)
    try:
        return bool(fn and fn())
    except Exception:
        return False


def _provider_scan_identity(provider: LibraryProvider) -> str:
    # Deliberately machine-neutral (no absolute root / synced / remote): a cache built on one of a user's machines must be reused on another pointing at the same synced repo. Entries are always stored local-root-relative, so synced and non-synced builds are identical, and remote_root never affects serialized entries (used live at pull time only).
    parts = [
        provider.__class__.__module__,
        provider.__class__.__name__,
        provider.name,
    ]
    # canary revs moved OUT of the identity into the payload's detection_revs
    # (schema 16) so a detection bump no longer re-keys the cache FILENAME;
    # the manual class DETECTION_VERSION stays here as the re-key-everything
    # override for detection changes the fixtures don't cover
    _dv = getattr(provider.__class__, 'DETECTION_VERSION', 1)
    if _dv > 1:
        # omitted at the initial version so shipping this mechanism re-keys nothing
        parts.append('detect={}'.format(_dv))
    # per-directory numbered-files overrides change grouping with no mtime change; omitted when empty so libraries without one keep their cache
    numbered = getattr(provider, 'numbered_files', None)
    if numbered:
        parts.append('numbered={}'.format(json.dumps(numbered, sort_keys=True)))
    default_numbered = getattr(provider, 'default_numbered_mode', 'auto')
    if default_numbered != 'auto':
        parts.append('numbered_default={}'.format(default_numbered))
    # per-MACHINE skip list (machine.json): its own cache file, so two machines sharing a synced cache dir with different skips never invalidate each other
    skip = getattr(provider, 'skip_dirs', None)
    if skip:
        parts.append('skip={}'.format(json.dumps(list(skip))))
    return '\n'.join(parts)


def _registry_names() -> str:
    try:
        from .libraries import readers
        return ','.join(sorted(getattr(m, 'NAME', '') for m in readers.REGISTRY))
    except Exception:
        return ''


def _detection_revs(entries, provider=None) -> dict:
    """What this scan's detection output depended on: the generic grouper
    (always — every library can hold fall-through content), one 'reader:<NAME>'
    per reader that claimed entries, and the installed reader set. Stored in
    the payload and validated on load, so a bump re-keys only the caches that
    recorded the bumped path. NOT caught here: an existing reader broadening
    its sniff() into folders it never claimed — that needs a manual class
    DETECTION_VERSION bump (contract in KNOWN_ISSUES.md § Scan & Cache)."""
    keys = {'generic'}
    for e in entries:
        r = (getattr(e, 'metadata', None) or {}).get('_reader')
        if r:
            keys.add('reader:' + r)
    for r in getattr(provider, '_detection_readers', ()):
        keys.add('reader:' + r)
    revs = {k: DETECTION_STAMP.get(k, {}).get('rev', 1) for k in sorted(keys)}
    revs['__registry__'] = _registry_names()
    return revs


# ---------------------------------------------------------------------------
# Serialisation helpers
# ---------------------------------------------------------------------------

_NORM_ROOT_CACHE: dict[str, tuple[str, str]] = {}


def _norm_root_info(root: str) -> tuple[str, str]:
    info = _NORM_ROOT_CACHE.get(root)
    if info is None:
        nr = os.path.normpath(root)
        nc = os.path.normcase(nr)
        prefix = nc if nc.endswith(os.sep) else (nc + os.sep)
        info = (nr, prefix)
        if len(_NORM_ROOT_CACHE) > 256:
            _NORM_ROOT_CACHE.clear()
        _NORM_ROOT_CACHE[root] = info
    return info


def _relativize_path(path: str | None, root: str | None) -> str | None:
    if not path or not root or not os.path.isabs(path):
        return path
    norm_root, root_prefix = _norm_root_info(root)
    norm_path = os.path.normpath(path)
    nc_path = os.path.normcase(norm_path)
    if nc_path == root_prefix[:-1]:
        return "@ROOT/."
    if not nc_path.startswith(root_prefix):
        return path
    rel = norm_path[len(norm_root):].lstrip('\\/')
    return "@ROOT/" + (rel.replace(os.path.sep, '/') if rel else '.')


def _expand_path(path: str | None, root: str | None) -> str | None:
    if not path or not root:
        return path
    if path.startswith("@ROOT/"):
        return os.path.join(root, path[len("@ROOT/"):]).replace("\\", "/")
    return path


def _relativize_val(val, root):
    if isinstance(val, str):
        return _relativize_path(val, root)
    elif isinstance(val, dict):
        return {k: _relativize_val(v, root) for k, v in val.items()}
    elif isinstance(val, list):
        return [_relativize_val(v, root) for v in val]
    return val


def _expand_val(val, root):
    if isinstance(val, str):
        return _expand_path(val, root)
    elif isinstance(val, dict):
        return {k: _expand_val(v, root) for k, v in val.items()}
    elif isinstance(val, list):
        return [_expand_val(v, root) for v in val]
    return val


# mirrors renderer_icons.VIRTUAL_PREFIX (Qt-free here); virtual icons are re-resolved lazily on load, never stored
_VIRTUAL_PREFIX = 'renderer:'


def _entry_to_dict(entry: AssetEntry) -> dict:
    root = entry.library.root if entry.library else None
    return {
        'name':         entry.name,
        'asset_type':   entry.asset_type,
        'folder_path':  _relativize_path(entry.folder_path, root),
        'preview_path': (None if str(entry.preview_path or '').startswith(_VIRTUAL_PREFIX)
                         else _relativize_path(entry.preview_path, root)),
        'metadata':     _relativize_val(entry.metadata, root),
    }


def _entry_from_dict(d: dict, provider: LibraryProvider) -> AssetEntry:
    if (not isinstance(d, dict)
            or any(not isinstance(d.get(key), str) for key in ('name', 'asset_type', 'folder_path'))
            or not isinstance(d.get('metadata', {}), dict)):
        raise ValueError('Invalid cached asset entry.')
    root = provider.root
    return AssetEntry(
        name=d['name'],
        asset_type=d['asset_type'],
        folder_path=_expand_path(d['folder_path'], root),
        preview_path=_expand_path(d.get('preview_path'), root),
        metadata=_expand_val(d.get('metadata', {}), root),
        library=provider,
    )


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def _root_has_children(root: str) -> bool:
    """Cheap 'is there anything at all under this root' probe — first hit wins,
    so it never walks the tree."""
    try:
        with os.scandir(root) as it:
            for _ in it:
                return True
    except OSError:
        pass
    return False


def load_scan_cache(provider: LibraryProvider,
                    cache_dir: str) -> Optional[List[AssetEntry]]:
    """Return cached entries, or None if the cache is absent or stale."""
    # cache_disabled providers (per-hip $HIP/tex) never touch disk — identity is name-keyed and would collide across hips; not a "miss"
    if getattr(provider, 'cache_disabled', False):
        return None
    if not cache_dir:
        _record_miss(provider.name, 'no cache directory configured')
        return None
    path = _cache_file(provider, cache_dir)
    if not os.path.isfile(path):
        # an identity change re-keys the FILENAME, so it surfaces here — diff against the index's last-saved identity to name the cause
        _record_miss(provider.name, 'cache file absent: {}{}'.format(
            os.path.basename(path), _rekey_hint(provider, cache_dir)))
        return None
    try:
        with open(path, 'r', encoding='utf-8') as fh:
            data = json.load(fh)
    except Exception as exc:
        _record_miss(provider.name, 'cache file unreadable: {!r}'.format(exc))
        return None
    if not isinstance(data, dict):
        # every .get() below is outside the try — a hand-edited/corrupt file would
        # raise into the worker loop and abandon the REMAINING libraries, not just this one
        _record_miss(provider.name, 'cache file is not an object ({}) - rescanning'.format(type(data).__name__))
        return None

    stored_identity = data.get('provider_identity', '')
    stored_revs = data.get('detection_revs', {})
    dir_count = data.get('dir_count')
    if (not isinstance(stored_identity, str) or not isinstance(stored_revs, dict)
            or (dir_count is not None and (type(dir_count) is not int or not 0 <= dir_count < 2 ** 31))):
        _record_miss(provider.name, 'cache metadata is malformed - rescanning')
        return None

    # Stash last-known counts BEFORE any slow re-fingerprint/re-scan below, so
    # the progress display can show an estimated total ("N / ~M") instead of
    # just a bare running count. Read dynamically by _progress_cb at call
    # time — not threaded through as an explicit arg, so this stays a no-op
    # for every caller that doesn't care about it.
    provider._est_dir_count = dir_count

    if data.get('schema_version') != _SCHEMA_VERSION:
        _record_miss(provider.name, 'schema version {} != current {} (full re-scan by design)'.format(
            data.get('schema_version'), _SCHEMA_VERSION))
        return None

    current_identity = _provider_scan_identity(provider)
    if stored_identity != current_identity:
        # name the exact identity line(s) that changed — "why did my library re-scan?" answered precisely
        old_lines, new_lines = stored_identity.split('\n'), current_identity.split('\n')
        changed = [f'{o!r} -> {n!r}' for o, n in zip(old_lines, new_lines) if o != n]
        if len(old_lines) != len(new_lines):
            changed.append('field count {} -> {}'.format(len(old_lines), len(new_lines)))
        _record_miss(provider.name, 'identity changed: ' + ('; '.join(changed) or '<unknown>'))
        return None

    if stored_revs.get('__registry__') != _registry_names():
        _record_miss(provider.name, 'reader registry changed: {!r} -> {!r}'.format(
            stored_revs.get('__registry__'), _registry_names()))
        return None
    for key, rev in stored_revs.items():
        if key == '__registry__':
            continue
        cur = DETECTION_STAMP.get(key, {}).get('rev', 1)
        if cur != rev:
            _record_miss(provider.name, 'detection changed: {} {}->{}'.format(key, rev, cur))
            return None

    _built_on = data.get('built_machine')
    if _built_on and _built_on != platform.node():
        debug_log.log('cache_built_elsewhere', lib=provider.name, machine=_built_on,
                      age=_ago(data.get('built_ts')))
    # Skipped for two different reasons (see LibraryProvider._on_demand): a synced
    # consumer scans a remote root (its local tree is partial), so it trusts the
    # shared index; a cloud-backed root's local tree is complete but slow to stat,
    # so it's trusted purely to avoid that latency. A plain local machine holds the
    # full local tree and fingerprints it, so a foreign/partial cache it can't match
    # is rebuilt rather than trusted — this is what stops a partial scan from
    # poisoning the shared cache.
    if not _effective_synced(provider):
        _fp = _dir_fingerprint(provider.root, progress_cb=getattr(provider, '_progress_cb', None),
                               abort=getattr(provider, '_abort_scan', None))
        if data.get('fingerprint') != _fp:
            _record_miss(provider.name, 'directory fingerprint changed (library files were modified)')
            return None

    if data.get('ignore_patterns', '') != getattr(provider, '_ignore_raw', ''):
        _record_miss(provider.name, 'ignore patterns changed: {!r} -> {!r}'.format(
            data.get('ignore_patterns', ''), getattr(provider, '_ignore_raw', '')))
        return None
    if data.get('ignore_dir_patterns', '') != getattr(provider, '_ignore_dir_raw', ''):
        _record_miss(provider.name, 'ignore dir patterns changed: {!r} -> {!r}'.format(
            data.get('ignore_dir_patterns', ''), getattr(provider, '_ignore_dir_raw', '')))
        return None

    # An empty result for a root that plainly has content is a failed scan, not a
    # true empty — and a matching fingerprint doesn't clear it: SoulAssetLib cached 0
    # entries on 2026-07-26, the tree never changed, and a rescan yields 37. Never
    # trusting it self-heals caches already poisoned on disk. Skipped for synced
    # providers, whose local tree is legitimately partial (they scan the remote).
    if (not data.get('entries') and not _effective_synced(provider)
            and _root_has_children(provider.root)):
        _record_miss(provider.name, 'cached scan is empty but the library root has content - rescanning')
        return None

    try:
        return [_entry_from_dict(d, provider) for d in data.get('entries', [])]
    except Exception as exc:
        _record_miss(provider.name, 'entry deserialization failed: {!r}'.format(exc))
        return None


def load_scan_cache_fast(provider: LibraryProvider,
                         cache_dir: str) -> Optional[List[AssetEntry]]:
    """Return cached entries without running a directory fingerprint walk.

    Intended for cold-start UI paths (e.g. Quick Search) where responsiveness
    matters more than verifying live filesystem mtimes. Falls back to the
    previous identity cache when the current identity file is unavailable.
    """
    if getattr(provider, 'cache_disabled', False) or not cache_dir:
        return None
    path = _cache_file(provider, cache_dir)
    if os.path.isfile(path):
        try:
            with open(path, 'r', encoding='utf-8') as fh:
                data = json.load(fh)
            if isinstance(data, dict) and data.get('schema_version') == _SCHEMA_VERSION:
                raw_entries = data.get('entries', [])
                if isinstance(raw_entries, list):
                    return [_entry_from_dict(d, provider) for d in raw_entries]
        except Exception as exc:
            _record_miss(provider.name, 'fast cache read failed: {!r}'.format(exc))
    return load_stale_scan_cache(provider, cache_dir)


def load_offline_scan_cache(provider: LibraryProvider,
                            cache_dir: str) -> Optional[List[AssetEntry]]:
    """Last-good listing while the remote is unreachable: current identity,
    else the validated previous identity (re-key while offline), else None —
    the caller must then keep whatever it already shows and NEVER save the
    result (B2). Shared by the scan worker and the scoped sync reload so the
    two offline paths cannot drift."""
    entries = load_scan_cache(provider, cache_dir)
    if entries is not None:
        return entries
    entries = load_stale_scan_cache(provider, cache_dir)
    if entries is not None:
        _record_miss(provider.name,
                     'remote unreachable — serving the previous-identity cache as a '
                     'degraded listing ({} assets; re-scans when the remote is '
                     'reachable)'.format(len(entries)))
    return entries


def load_stale_scan_cache(provider: LibraryProvider,
                          cache_dir: str) -> Optional[List[AssetEntry]]:
    """Last-good entries under the PREVIOUS identity (via scan_index.json) —
    offline degraded fallback when a re-key lands while the remote is
    unreachable. The caller must never save_scan_cache the result: that would
    freeze stale data as the new identity's truth."""
    if getattr(provider, 'cache_disabled', False) or not cache_dir:
        return None
    try:
        with open(_index_path(cache_dir), 'r', encoding='utf-8') as fh:
            index = json.load(fh)
    except Exception as exc:
        _record_miss(provider.name, 'stale cache index unreadable: {!r}'.format(exc))
        return None
    if not isinstance(index, dict):
        _record_miss(provider.name, 'stale cache index is not an object ({})'.format(
            type(index).__name__))
        return None
    old = index.get(provider.name)
    # same identity → load_scan_cache already tried (and missed) this file
    if not old or old == _provider_scan_identity(provider):
        return None
    try:
        with open(_identity_cache_path(old, cache_dir), 'r', encoding='utf-8') as fh:
            data = json.load(fh)
    except Exception as exc:
        _record_miss(provider.name, 'stale cache file unreadable: {!r}'.format(exc))
        return None
    if not isinstance(data, dict):
        _record_miss(provider.name, 'stale cache file is not an object ({})'.format(
            type(data).__name__))
        return None
    if data.get('schema_version') != _SCHEMA_VERSION:
        _record_miss(provider.name, 'stale cache schema does not match')
        return None
    raw_entries = data.get('entries', [])
    if not isinstance(raw_entries, list):
        _record_miss(provider.name, 'stale cache entries are not a list')
        return None
    try:
        return [_entry_from_dict(d, provider) for d in raw_entries]
    except Exception as exc:
        _record_miss(provider.name, 'stale cache entry deserialization failed: {!r}'.format(exc))
        return None


def save_scan_cache(provider: LibraryProvider,
                    cache_dir: str,
                    entries: List[AssetEntry]) -> None:
    """Persist the scan result to disk (atomic write)."""
    if getattr(provider, 'cache_disabled', False):
        return
    if not cache_dir:
        return
    try:
        os.makedirs(cache_dir, exist_ok=True)
    except OSError:
        return

    generation = _ensure_scan_cache_generation(provider, cache_dir)
    path = _cache_file(provider, cache_dir)
    # No local fingerprint when caching is effectively active (we scanned remote, not local).
    _dir_count: list = []
    _fp = "" if _effective_synced(provider) else _dir_fingerprint(
        provider.root, progress_cb=getattr(provider, '_progress_cb', None), count_out=_dir_count,
        abort=getattr(provider, '_abort_scan', None))
    data = {
        'schema_version':  _SCHEMA_VERSION,
        'provider_identity': _provider_scan_identity(provider),
        'fingerprint':     _fp,
        'ignore_patterns':     getattr(provider, '_ignore_raw', ''),
        'ignore_dir_patterns': getattr(provider, '_ignore_dir_raw', ''),
        'skipped_dirs':    list(getattr(provider, 'skip_dirs', [])),
        'detection_revs':  _detection_revs(entries, provider),
        'root':            provider.root,
        'built_machine':   platform.node(),
        'built_ts':        time.time(),
        'entries':         [_entry_to_dict(e) for e in entries],
        # Last-known folder count from _dir_fingerprint's walk — read back on
        # the NEXT scan as an estimated total for the progress display, so it
        # can show "N / ~M folders" instead of just "N folders" with no sense
        # of how much is left. Absent (None) when this run had no local
        # fingerprint (effectively-synced provider) — estimate stays unknown.
        'dir_count':       _dir_count[0] if _dir_count else None,
    }
    _abort = getattr(provider, '_abort_scan', None)
    if _abort is not None and _abort():
        raise _ScanAborted()   # last check before the write — covers the no-fingerprint synced branch and the abandoned-thread window, so a cancelled save never lands over a newer worker's cache
    try:
        from .fs_utils import atomic_write_json
        atomic_write_json(
            path, data, ensure_ascii=False,
            _before_publish=lambda: _before_publish(provider, path),
            _publish_lock=_CACHE_PUBLISH_LOCK,
            _before_replace=lambda: _assert_publish_current(
                provider, cache_dir, generation),
            _after_replace=lambda: _finish_cache_publish(
                provider, cache_dir, path, generation))
    except _ScanAborted:
        raise
    except Exception:
        pass


if __name__ == '__main__':
    import shutil
    import tempfile

    class _P:
        name = 'LibA'
        root = '/tmp/liba'
    _p = _P()
    _d = tempfile.mkdtemp(prefix='scan_cache_selftest_')
    try:
        # stale-serve: index points at an OLD identity whose file still exists
        _old = _provider_scan_identity(_p) + '\ndetect=1'
        _write_index({'LibA': _old}, _d)
        json.dump({'schema_version': _SCHEMA_VERSION,
                   'entries': [{'name': 'a', 'asset_type': 'model',
                                'folder_path': '@ROOT/a', 'metadata': {}}]},
                  open(_identity_cache_path(_old, _d), 'w'))
        _stale = load_stale_scan_cache(_p, _d)
        assert _stale and _stale[0].name == 'a' and _stale[0].folder_path.endswith('/a')
        # same identity → None (load_scan_cache owns that file)
        _write_index({'LibA': _provider_scan_identity(_p)}, _d)
        assert load_stale_scan_cache(_p, _d) is None
        _update_index(_p, _d)
        _f = _cache_file(_p, _d)
        open(_f, 'w').write('{}')
        drop_cached_scan('LibA', _d)
        assert not os.path.exists(_f)
        assert 'LibA' not in json.load(open(_index_path(_d)))

        _update_index(_p, _d)
        open(_cache_file(_p, _d), 'w').write('{}')
        _idx = json.load(open(_index_path(_d)))
        _stale = _idx['LibA'] + '\ndetect=99'
        _idx['LibA'] = _stale
        _write_index(_idx, _d)
        _stale_f = _identity_cache_path(_stale, _d)
        open(_stale_f, 'w').write('{}')
        _update_index(_p, _d)
        assert not os.path.exists(_stale_f)
        assert os.path.exists(_cache_file(_p, _d))

        drop_cached_scan('NoSuchLib', _d)
        drop_cached_scan('LibA', os.path.join(_d, 'nope'))
    finally:
        shutil.rmtree(_d, ignore_errors=True)

    # Cloud-backed (e.g. Synology Drive) providers skip the fingerprint walk
    # ONLY when the user has opted in via SOULASSETLIB_TRUST_CLOUD_CACHE (default OFF —
    # found 2026-07-24: a stale pre-existing cache was served silently before
    # this gate existed). Exercise the real _on_demand()/_cloud_cache_trusted()
    # wiring end-to-end for BOTH states, not just the boolean in isolation.
    class _Cloud(_P):
        # _P is a bare stub, not a real LibraryProvider subclass, so it has no
        # _on_demand() to inherit — give this one directly, matching exactly
        # what a real provider's LibraryProvider._on_demand() computes for a
        # _cloud_backed-but-not-_cache_enabled library.
        _cloud_backed = True
        def _on_demand(self):
            from .libraries.base import _cloud_cache_trusted
            return bool(self._cloud_backed) and _cloud_cache_trusted()

    _prior_env = os.environ.pop('SOULASSETLIB_TRUST_CLOUD_CACHE', None)
    try:
        # Default OFF: still fingerprinted, same as a plain local library.
        assert _effective_synced(_Cloud()) is False
        _cd = tempfile.mkdtemp(prefix='scan_cache_selftest_cloud_off_')
        try:
            save_scan_cache(_Cloud(), _cd, [])
            _saved = json.load(open(_cache_file(_Cloud(), _cd)))
            assert _saved['fingerprint'] != '' and _saved['dir_count'] is not None
        finally:
            shutil.rmtree(_cd, ignore_errors=True)

        # Opted in: fingerprint walk actually skipped.
        os.environ['SOULASSETLIB_TRUST_CLOUD_CACHE'] = '1'
        assert _effective_synced(_Cloud()) is True
        _cd = tempfile.mkdtemp(prefix='scan_cache_selftest_cloud_on_')
        try:
            save_scan_cache(_Cloud(), _cd, [])
            _saved = json.load(open(_cache_file(_Cloud(), _cd)))
            assert _saved['fingerprint'] == '' and _saved['dir_count'] is None
        finally:
            shutil.rmtree(_cd, ignore_errors=True)
    finally:
        if _prior_env is None:
            os.environ.pop('SOULASSETLIB_TRUST_CLOUD_CACHE', None)
        else:
            os.environ['SOULASSETLIB_TRUST_CLOUD_CACHE'] = _prior_env

    assert _effective_synced(_P()) is False   # plain stub: no _cache_enabled, no _cloud_backed/_on_demand at all

    print('scan_cache self-check OK')
