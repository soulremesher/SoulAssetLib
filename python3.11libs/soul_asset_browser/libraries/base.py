import os
import re
import threading
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from contextvars import copy_context
from typing import Dict, List, Optional


def _isdir_no_hang(path: str, timeout: float = 2.0) -> bool:
    """``os.path.isdir`` that can't hang the caller on a dead network mount.

    A stale SMB/VPN mount blocks ``stat()`` for a long OS timeout, which
    freezes Houdini's main thread (spinning wheel). Run the probe on a daemon
    thread and abandon it past *timeout* — the orphaned thread unblocks when the
    OS gives up or the mount returns. No answer in the window → treated as not a
    directory (unreachable), which is the safe default for reachability checks.
    """
    if not path:
        return False
    result = [False]

    def _probe():
        # scandir, not isdir: a stale macOS SMB mount answers stat() from cache but fails to list (verified 2026-08-21)
        try:
            with os.scandir(path) as it:
                next(it, None)
            result[0] = True
        except Exception:
            result[0] = False

    t = threading.Thread(target=_probe, daemon=True)
    t.start()
    t.join(timeout)
    return result[0] if not t.is_alive() else False


class _ScanAborted(Exception):
    """A scan operation was cancelled — possibly mid-blocking-call."""


def _run_abortable(fn, abort, poll: float = 0.05):
    """Run ``fn()`` on a daemon thread, waiting in *poll* slices so ``abort()``
    can interrupt the wait even while ``fn`` is stuck inside one blocking
    filesystem call — the cancel flag alone is only honored *between* calls,
    which hangs teardown's ``.wait()`` against a stuck NAS/cloud mount.

    On abort, raises :class:`_ScanAborted` and abandons the thread — the same
    abandonment ``_isdir_no_hang`` does on timeout: the daemon thread unblocks
    whenever the OS call returns (or ``fn`` hits its own next abort check) and
    exits quietly. Otherwise returns ``fn``'s result or re-raises its
    exception.
    """
    box: list = []

    def _target():
        try:
            box.append((True, fn()))
        except BaseException as exc:
            box.append((False, exc))

    context = copy_context()
    t = threading.Thread(target=context.run, args=(_target,), daemon=True)
    t.start()
    while True:
        t.join(poll)
        if not t.is_alive():
            break
        if abort():
            raise _ScanAborted()
    ok, val = box[0]
    if ok:
        return val
    raise val


@dataclass
class AssetEntry:
    name: str
    asset_type: str          # 'material' | 'hdri' | 'model' | 'texture'
    folder_path: str
    preview_path: Optional[str] = None
    metadata: Dict = field(default_factory=dict)
    library: Optional[object] = None  # LibraryProvider that owns this entry
    preview_resolved: bool = False    # lazy cache-thumbnail backfill done for this entry (not serialised)
    preview_is_remote: bool = False   # preview_path points at the NAS (synced cache) — display path must not stat/decode it on the main thread (not serialised)
    locked: bool = False              # past the free-tier cap: shown but not loadable; a licence decision, never serialised into the scan cache
    _norm_folder: Optional[str] = None  # normcase(normpath(folder_path)), memoized at scan-finish for nav/drill-down lookups (not serialised)

    def uses_plant_geo(self) -> bool:
        """Plant-shaped geometry (per-Var FBX merged/varianted by the plant
        machinery): true plants and Quixel 3d Var-pack models alike."""
        return self.asset_type == 'plant' or bool(self.metadata.get('vars'))


def _expand_path(raw: str) -> str:
    if not raw:
        return ''
    from ..worker_environment import current
    from .. import machine_config
    for name in ('SOULASSETLIB_ASSETS_REMOTE', 'SOULASSETLIB_ASSETS'):
        value = machine_config._options.get(name)
        if value:
            raw = re.sub(r'\$(?:\{' + name + r'\}|' + name + r'(?![A-Za-z0-9_]))', lambda m: value, raw)
    captured = current()
    if captured is not None and raw in captured.paths:
        return captured.paths[raw]
    if threading.current_thread() is not threading.main_thread():
        return os.path.normpath(os.path.expandvars(raw))
    try:
        import hou
        e = hou.text.expandString(raw)
        if e:
            return os.path.normpath(e)
    except Exception:
        pass
    return os.path.normpath(os.path.expandvars(raw))


def leading_env_unset(raw: str) -> str:
    """Name of the env var *raw* leads with when that var expands to nothing,
    else ''. os.path.expandvars leaves unset vars verbatim, so a plain
    expansion test can't detect a rootless path."""
    m = re.match(r'\$\{?(\w+)\}?', raw or '')
    if not m:
        return ''
    var = m.group(1)
    from ..worker_environment import current
    captured = current()
    if captured is not None and raw in captured.missing:
        return captured.missing[raw]
    if threading.current_thread() is not threading.main_thread():
        return '' if os.environ.get(var, '') else var
    try:
        import hou
        val = hou.text.expandString('$' + var)
    except Exception:
        val = os.environ.get(var, '')
    return '' if val else var


def rel_dir(folder_path: str, lib_root: str) -> str:
    """Library-relative '/'-joined folder of an entry, '' for the library root
    (or when folder_path can't be expressed under lib_root). Shared by
    asset_tree's folder-hierarchy nav and the Solaris gallery data source so
    the two never drift on what counts as a root-escape."""
    if not folder_path or not lib_root:
        return ''
    try:
        rel = os.path.relpath(os.path.normpath(folder_path), os.path.normpath(lib_root))
    except ValueError:
        return ''
    rel = rel.replace('\\', '/').strip('/')
    return '' if rel in ('', '.') or rel.startswith('../') or rel == '..' else rel


def is_writable_library(provider) -> bool:
    """True when a library accepts user mutations (folder drag-move, new dir,
    delete, drop). Writable == not read-only. Replaces the old
    isinstance(provider, UserLibraryProvider) checks now that one provider class
    serves every library and read-only is a per-library config flag."""
    return provider is not None and not bool(getattr(provider, 'read_only', False))


def asset_delete_kind(entry) -> str:
    """How _delete_assets can delete *entry*: 'node_tree' (one .json),
    'files' (its own files), 'folder' (the vendor asset dir IS the asset), or
    '' when it is not user-deletable. The grid menu and the delete path MUST
    both read this — offering an action that resolves to '' is what surfaced
    as the misleading 'No valid asset files to delete'."""
    if getattr(entry, 'asset_type', None) == 'node_tree':
        return 'node_tree'
    if getattr(entry, 'asset_type', None) == 'folder':
        return 'folder'
    if is_writable_library(getattr(entry, 'library', None)):
        md = getattr(entry, 'metadata', None) or {}
        if md.get('minimal_viable_structure') or md.get('unpacked_structure') == 'minimal_viable':
            return 'folder'
        return 'files'
    # Fab and generic read-only libs stay blocked: multi-format vault dirs that
    # may hold sibling assets.
    if (getattr(entry, 'metadata', None) or {}).get('_reader') in ('gsg', 'quixel'):
        return 'folder'
    return ''


_FRAME_TOKEN_RE = re.compile(r'\$F(?![A-Za-z_])')


def entry_paths(entry) -> list:
    """Every concrete on-disk path *entry* references: geometry, every texture
    resolution (channels + mat_channels), sequence/UDIM members, preview."""
    md = getattr(entry, 'metadata', None) or {}
    try:
        files = list((entry.library.get_asset_files(entry) or {}).values())
    except Exception:
        files = []
    if md.get('file'):
        files.append(md['file'])
    if md.get('source_path'):
        files.append(md['source_path'])
    for res_map in (md.get('channels') or {}).values():
        files.extend(res_map.values())
    for channel_data in (md.get('mat_channels') or {}).values():
        for res_map in channel_data.values():
            files.extend(res_map.values())
    files.extend(md.get('members') or [])
    files.extend(md.get('polyhaven_files') or [])
    files.extend(md.get('polyhaven_manifests') or [])
    for ver in (md.get('hdri_versions') or ()):
        if isinstance(ver, dict):
            for k in ('file', 'manifest', 'preview'):
                if ver.get(k):
                    files.append(ver[k])
    if getattr(entry, 'preview_path', None):
        files.append(entry.preview_path)
    return [p for p in files if p and '<UDIM>' not in p and not _FRAME_TOKEN_RE.search(p)]


def _norm(path: str) -> str:
    return os.path.normcase(os.path.normpath(path))


def other_cards_by_folder(all_entries, entries) -> dict:
    """{normcased folder: [cards of that folder NOT in *entries*]} — what a
    partial move/delete must leave intact: a format sibling (`Crate (OBJ)`), a
    KB3D pack's material cards, a `(base)`/LOD pair, or a co-located `.sbsar`
    beside its baked `pbr` card. A Maps-mode channel entry (`wood — basecolor`)
    is a view of its set, so the set is not 'other'."""
    op_ids = {id(e) for e in entries}
    op_items: Dict[str, list] = {}
    for e in entries:
        if getattr(e, 'folder_path', None):
            op_items.setdefault(_norm(e.folder_path), []).append(
                (getattr(e, 'asset_type', None), e.name.split(' — ')[0])
            )
    out: Dict[str, list] = {}
    for o in all_entries:
        if id(o) in op_ids:
            continue
        fp = getattr(o, 'folder_path', None)
        pairs = op_items.get(_norm(fp)) if fp else None
        if pairs is None or o.asset_type == 'folder':
            continue
        o_type = getattr(o, 'asset_type', None)
        o_base = o.name.split(' — ')[0]
        same_logical = any(
            o_base == bname and (o_type == etype or {o_type, etype} == {'pbr', 'texture'})
            for etype, bname in pairs
        )
        if same_logical:
            continue
        out.setdefault(_norm(fp), []).append(o)
    return out


def paths_held_by_others(all_entries, entries) -> set:
    """Normcased paths some card outside *entries* still needs (see
    other_cards_by_folder) — moving or trashing them with a partial selection
    would leave that card broken."""
    held = set()
    for others in other_cards_by_folder(all_entries, entries).values():
        for o in others:
            held.update(_norm(p) for p in entry_paths(o))
    return held


def swap_root(val: str, old_root: str, new_root: str) -> str:
    """*val* rewritten from under old_root to the same tail under new_root;
    unchanged when empty, out-of-root, or on a different drive."""
    if not val:
        return val
    try:
        rel = os.path.relpath(os.path.normpath(val), old_root)
    except ValueError:
        return val
    if rel.startswith('..') or os.path.isabs(rel):
        return val
    return os.path.join(new_root, rel).replace(os.path.sep, '/')


def normalize_tags(raw, type_tokens=frozenset()) -> frozenset:
    # only a bare space-joined string (Quixel) is word-split — its phrase boundaries are already lost
    if not raw:
        return frozenset()
    if isinstance(raw, (list, tuple, set)):
        items = raw
    elif ',' in raw:
        items = raw.split(',')
    else:
        items = raw.split()
    out = set()
    for item in items:
        tok = re.sub(r'^\W+|\W+$', '', str(item).strip().lower())
        if tok and tok not in type_tokens:
            out.add(tok)
    return frozenset(out)


def effective_remote_root(local_expanded: str, remote_root: str, expand) -> str:
    """The remote a synced-cache row actually resolves to: its explicit
    remote_root, else the $SOULASSETLIB_ASSETS→$SOULASSETLIB_ASSETS_REMOTE swap of its local
    path (portable $VAR form), else ''. Every reader of a row's remote MUST go
    through this — reading the raw config key misses derived rows (B1)."""
    if remote_root:
        return remote_root
    from ..machine_config import _env_get
    if not (_env_get('SOULASSETLIB_ASSETS') and _env_get('SOULASSETLIB_ASSETS_REMOTE') and local_expanded):
        return ''
    base = os.path.normpath(expand('$SOULASSETLIB_ASSETS'))
    swapped = swap_root(local_expanded, base, '$SOULASSETLIB_ASSETS_REMOTE')
    return swapped if swapped != local_expanded else ''


def cache_roots_conflict(local_expanded: str, remote_expanded: str) -> str:
    """'' when the local cache and remote source may be paired, else a one-line
    reason. Equal or nested roots (either direction, through junction/symlink
    aliases) would scan the cache as remote content and grow cache/cache/… (A5).
    Unavailable paths are NOT a conflict — reachability is remote_reachable's job."""
    if not local_expanded or not remote_expanded:
        return ''
    def _canon(p):
        p = os.path.normcase(os.path.normpath(p))
        # a bare UNC share ('\\nas\assets') has no tail after splitdrive and commonpath then calls it relative — give it the same shape as 'D:\'
        return p + os.sep if not os.path.splitdrive(p)[1] else p
    remote = _canon(remote_expanded)
    # ponytail: only the local side is realpath'd — it is a local disk by contract, so no main-thread I/O against a possibly-dead NAS; a remote junction aliasing INTO the cache is not caught. Lexical pair first: a shared alias prefix would otherwise be un-matched by the one-sided realpath.
    for local in (_canon(local_expanded), _canon(os.path.realpath(local_expanded))):
        try:
            common = os.path.commonpath([local, remote])   # root-aware: 'D:/' vs 'D:/cache' (paths_overlap's sep-append misses drive roots)
        except ValueError:
            continue                                       # different drives / mixed abs-rel
        if local == remote:
            return 'the local cache folder and the remote source are the same folder'
        if common == remote:
            return 'the local cache folder is inside the remote source'
        if common == local:
            return 'the remote source is inside the local cache folder'
    return ''


def _ondemand_cache_allowed() -> bool:
    """Per-machine switch: on-demand caching is OFF by default and opt-in per
    machine via env SOULASSETLIB_ONDEMAND_CACHE=1. This lets the per-library config stay
    shared across machines while a machine that already holds all assets locally
    simply leaves it off (the package ships it as 0)."""
    from ..machine_config import _env_truthy
    return _env_truthy('SOULASSETLIB_ONDEMAND_CACHE')


def _cloud_cache_trusted() -> bool:
    """Per-machine switch: trusting a detected cloud-sync library's (Dropbox/
    OneDrive/iCloud/Synology Drive) scan cache WITHOUT re-verifying it is OFF by
    default and opt-in per machine via env SOULASSETLIB_TRUST_CLOUD_CACHE=1. Found
    2026-07-24: a stale/wrong pre-existing cache can otherwise be served silently
    (the freshness check that would have caught it is exactly what this skips) —
    default OFF means a cloud-backed library behaves like a plain local one (always
    verified) until the user deliberately accepts that trade-off for speed."""
    from ..machine_config import _env_truthy
    return _env_truthy('SOULASSETLIB_TRUST_CLOUD_CACHE')


class LibraryProvider(ABC):

    # Per-provider cache invalidation: a subclass declares its own when its detection logic changes (bump rules: KNOWN_ISSUES "Scan & Cache"); _SCHEMA_VERSION covers serialization-format / cross-provider changes
    DETECTION_VERSION = 1

    # Writable by default; the panel stamps read_only=True from the per-library config flag.
    read_only = False

    # ------------------------------------------------------------------
    # On-demand caching (synced_cache_mode): scan the remote root, keep
    # in-memory paths local-rooted, pull missing files local on load.
    # synced_cache_mode / remote_root are stamped onto the provider by the
    # panel; they default off so non-cache providers are unaffected.
    # ------------------------------------------------------------------

    def _cache_enabled(self) -> bool:
        return (bool(getattr(self, 'synced_cache_mode', False))
                and bool(getattr(self, 'remote_root', ''))
                and _ondemand_cache_allowed())

    def _remote_backed(self) -> bool:
        """True when this library's local tree lives on a remote/cloud-backed
        mount AT ALL — SMB on-demand OR a detected cloud-sync root — regardless
        of the _cloud_cache_trusted() opt-in below. Use this for anything that's
        fundamentally about the STORAGE being remote and needs to stay true no
        matter what: sync badges, background pull-queue eligibility, or (the
        reason this exists) avoiding an unconditionally-slow direct
        _dir_fingerprint call — those don't get faster just because the user
        hasn't opted into trusting the scan cache. NOT for "should freshness-
        checking be skipped" — that's the separate _on_demand() below."""
        return self._cache_enabled() or bool(getattr(self, '_cloud_backed', False))

    def _on_demand(self) -> bool:
        """True when the local directory-fingerprint walk should be SKIPPED for
        this library, for either of two DIFFERENT reasons — don't let this
        merged boolean imply a single shared rationale:
          - _cache_enabled(): the old on-demand-SMB opt-in (synced_cache_mode
            + remote_root). The local tree is PARTIAL, so content-based
            freshness checks are skipped and a shared/synced cache is trusted.
          - _cloud_backed (stamped by the panel from detected cloud-sync roots
            — Dropbox/OneDrive/iCloud/Synology Drive) AND the per-machine
            _cloud_cache_trusted() opt-in: the local tree is COMPLETE (Drive/
            cloud placeholders mirror the whole structure), just slow to stat
            over a remote-backed mount. Skipped purely to avoid that latency,
            not because the listing would be incomplete — but unlike the SMB
            case, this one requires an explicit opt-in (default OFF): skipping
            verification can silently serve a stale/wrong pre-existing cache,
            found live 2026-07-24, so a cloud-backed library behaves like a
            plain local one (always verified) until the user deliberately
            accepts that trade-off for speed.
        Single source of truth for "skip content-based freshness checks" so
        scan_cache's fingerprint gate doesn't drift from this definition. Only
        for the fingerprint-skip decision itself — see _remote_backed() above
        for anything that should stay true regardless of the opt-in."""
        return self._cache_enabled() or (bool(getattr(self, '_cloud_backed', False))
                                          and _cloud_cache_trusted())

    def _remote_root_expanded(self) -> str:
        return _expand_path(getattr(self, 'remote_root', '')) if self._cache_enabled() else ''

    def remote_reachable(self, cached: bool = False) -> bool:
        # cached=True serves a ~10s memo for per-entry display loops AND the scan root — the scan GATE probes fresh and the root must reuse that same probe (a second probe flapping False mid-pass caches the partial local tree as truth); load paths stay fresh
        now = time.monotonic()
        if cached:
            memo = getattr(self, '_reach_memo', None)
            if memo is not None and now - memo[0] < 10.0:
                return memo[1]
        r = self._remote_root_expanded()
        # _isdir_no_hang, not os.path.isdir: a stale NAS/VPN mount blocks
        # stat() and would freeze the main thread (scan + load both call this).
        result = bool(r) and _isdir_no_hang(r)
        self._reach_memo = (now, result)
        return result

    def remote_misconfigured(self) -> str:
        """The env var remote_root leads with when it expands to nothing, else ''.
        A rootless remote ('/02_Assets/…') is a per-machine misconfig — report it
        as such, not as a down NAS."""
        return leading_env_unset(getattr(self, 'remote_root', '') or '')

    def _get_scan_root(self) -> str:
        # cached=True: reuse the scan-gate probe taken moments earlier (one probe
        # per scan pass) — see remote_reachable's memo note.
        if self._cache_enabled() and self.remote_reachable(cached=True):
            return self._remote_root_expanded()
        return self.root

    def to_remote_path(self, local_path: str) -> Optional[str]:
        """Map a local-root path to its remote-root equivalent (same relative tail)."""
        if not self._cache_enabled() or not local_path:
            return None
        remote_root = self._remote_root_expanded()
        if not remote_root:
            return None
        try:
            rel = os.path.relpath(os.path.normpath(local_path), os.path.normpath(self.root))
        except ValueError:
            return None
        if rel.startswith('..') or os.path.isabs(rel):
            return None
        return os.path.join(remote_root, rel).replace(os.path.sep, '/')

    def _swap_root(self, val, old_root: str, new_root: str):
        """Recursively rewrite any string under old_root to the same relative
        tail under new_root, leaving non-path strings and out-of-root paths
        untouched. Works on str / dict / list (e.g. an AssetEntry.metadata)."""
        if isinstance(val, str):
            return swap_root(val, old_root, new_root)
        if isinstance(val, dict):
            return {k: self._swap_root(v, old_root, new_root) for k, v in val.items()}
        if isinstance(val, list):
            return [self._swap_root(v, old_root, new_root) for v in val]
        return val

    def _normalize_entries_to_local_root(self, entries: List['AssetEntry'], scan_root: str) -> List['AssetEntry']:
        """After a remote scan, rewrite every entry path from the (remote) scan
        root to the local root so in-memory paths are always local-rooted; load
        and preview resolution then fall back to the remote equivalent."""
        local_root = os.path.normpath(self.root)
        scan_root = os.path.normpath(scan_root)
        if scan_root == local_root:
            return entries
        for e in entries:
            e.folder_path = self._swap_root(e.folder_path, scan_root, local_root)
            e.preview_path = self._swap_root(e.preview_path, scan_root, local_root)
            e.metadata = self._swap_root(e.metadata, scan_root, local_root)
        return entries

    @property
    @abstractmethod
    def name(self) -> str:
        """Display name for this library."""
        ...

    @property
    @abstractmethod
    def root(self) -> str:
        """Absolute path to the library root folder."""
        ...

    @abstractmethod
    def scan(self) -> List[AssetEntry]:
        """Walk the library and return all discoverable assets."""
        ...

    @abstractmethod
    def get_asset_files(self, entry: AssetEntry) -> Dict[str, str]:
        """
        Return a dict mapping channel name -> absolute file path for the given entry.

        For materials: {'basecolor': '/path/to/file.jpg', 'roughness': '...', ...}
        For single-file assets (hdri, model, texture): {'file': '/path/to/file.ext'}
        """
        ...
