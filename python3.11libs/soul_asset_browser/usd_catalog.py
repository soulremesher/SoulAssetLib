"""SoulAssetLib's model and material index as seen by Houdini's asset galleries.

Read by ``husdplugins/datasources/soulassetlib.py`` — ``soulassetlib:`` serves models to the
Asset Catalog / Paint Instances gallery, ``soulassetlib:materials`` serves materials to
the Material LOP gallery / Material Linker. With a browser panel open the live
entries and loader (prefs, renderer) are used; otherwise the scan caches are read
directly and a loader built from the saved prefs bakes on demand.
"""

import glob
import json
import os
import re
import stat
from typing import List, Optional

from .libraries.base import AssetEntry
from . import debug_log

SOURCE_PREFIX = 'soulassetlib:'
MATERIAL_SOURCE_PREFIX = 'soulassetlib:materials'
_MAX_GALLERY_THUMB_BYTES = 512 * 1024

_root_cache: dict = {}
_cap_saves: dict = {}


def live_panel():
    """The open browser's content widget (fully built), else None."""
    try:
        import hou
        shell = getattr(hou.session, 'soul_asset_browser_panel', None)
        content = getattr(shell, '_content', None)
        if content is None or not hasattr(content, '_loader'):
            return None
        content.isVisible()   # raises once the C++ widget is gone
        return content
    except Exception:
        return None


def _package_root() -> str:
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _scan_cache_dir() -> str:
    return os.path.join(_package_root(), 'cache', 'scan')


def _config_file() -> str:
    return os.path.join(_package_root(), 'user_libraries.json')


def _saved_config() -> dict:
    try:
        with open(_config_file(), 'r', encoding='utf-8') as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {'libraries': data}
    except Exception:
        return {}


def _expand(raw: str) -> str:
    import hou
    return hou.text.expandString(os.path.expandvars(raw or ''))


def _expand_root(raw: str) -> str:
    root = _expand(raw)
    return '' if not root or '$' in root else root


_loader_cache: tuple = ()


def headless_loader():
    """An AssetLoader configured like the closed panel's, from the saved prefs;
    rebuilt when user_libraries.json changes. Only for when no panel is live."""
    global _loader_cache
    try:
        mtime = os.path.getmtime(_config_file())
    except OSError:
        mtime = 0
    if _loader_cache and _loader_cache[0] == mtime:
        return _loader_cache[1]
    import importlib
    from .asset_loader import AssetLoader
    cfg = _saved_config()
    loader = AssetLoader()
    for mod, cls in (('karma', 'KarmaBuilder'),):
        try:
            loader.register_renderer(getattr(importlib.import_module('.renderers.' + mod, __package__), cls)())
        except Exception:
            pass
    loader.configure(cfg, headless=True)
    # no isdir probe: relativization is lexical, and a stale SMB mount would block the main thread (KNOWN_ISSUES)
    roots = [(lib.get('path', ''), _expand_root(lib.get('path', ''))) for lib in cfg.get('libraries', [])]
    loader.set_path_roots([(raw, expanded) for raw, expanded in roots if expanded])
    _loader_cache = (mtime, loader)
    return loader


def _loader():
    panel = live_panel()
    return panel._loader if panel is not None else headless_loader()


def _absolute_paths() -> bool:
    panel = live_panel()
    if panel is not None:
        return bool(getattr(panel, '_use_absolute_paths', False))
    return bool(_saved_config().get('use_absolute_paths', False))


_bake_serial = 0


def note_bake():
    """Bump the gallery's refresh key after a USD bake in this process.

    The key tracks the scan and the config, not what landed on disk, so a bake
    driven from the browser (rather than the gallery's own prepareItemForUse)
    would leave a freshly packed kit showing its single pre-bake card."""
    global _bake_serial
    _bake_serial += 1


def source_key():
    """Changes when the entry set may have changed — the gallery polls updatedItemIds
    constantly, and a headless rebuild re-parses every scan cache.

    Anything that changes what `filePath()` returns belongs in this key, or the
    gallery keeps serving the old value: the active renderer (it selects the
    renderer-suffixed model USD and the material thumbnail cache), the Force
    Absolute File Paths pref ($VAR vs absolute), and $HIP — relativization
    prefers it, so Save As silently re-roots every relative path."""
    try:
        import hou
        hip = hou.text.expandString('$HIP') or ''
    except Exception:
        hip = ''
    panel = live_panel()
    if panel is not None:
        return ('panel', id(panel._all_entries), len(panel._all_entries),
                renderer_name(), bool(getattr(panel, '_use_absolute_paths', False)),
                hip, getattr(panel, '_usd_renderer_suffix', True),
                getattr(panel, '_prefer_mtlx_builder', False), _bake_serial)
    paths = [_config_file()] + glob.glob(os.path.join(_scan_cache_dir(), '*.json'))
    stamps = []
    for p in paths:
        try:
            stamps.append((p, os.path.getmtime(p)))
        except OSError:
            pass
    return ('disk', tuple(stamps), hip, _bake_serial)


def _library_entries(lib: dict, cfg: dict, saved: dict, indexed_fallback: bool = False) -> List[AssetEntry]:
    """One configured library's entries as its last scan left them, read from its scan
    cache — the library itself is never touched. Any failure is an empty library, never a
    raise: this also runs for libraries this machine has switched off, which have no live
    scan to fall back on. *cfg* is the machine config (its skip list keys the cache file);
    *saved* is the browser configuration the panel's own scans are stamped from — Sequence
    Detection lives there, and it keys the cache file exactly as the panel's scan keys it.
    *indexed_fallback* (cap positions only, never a display list) also accepts the scan the
    cache index still names for this library under another identity."""
    from . import machine_config
    from .libraries.base import cache_roots_conflict, effective_remote_root
    from .libraries.generic import GenericLibraryProvider
    from .scan_cache import _cache_file, _entry_from_dict, _identity_cache_path, _index_path

    root = _expand_root(lib.get('path', ''))
    if not root:
        return []
    name = lib.get('name', '') or os.path.basename(root)
    provider = GenericLibraryProvider(
        name, root,
        read_only=bool(lib.get('read_only', False)),
        ignore_patterns=lib.get('ignore', ''),
        ignore_dir_patterns=lib.get('ignore_dirs', ''),
        numbered_files=lib.get('numbered_files') or {},
        default_numbered_mode=saved.get('numbered_files_default', 'auto'),
        skip_dirs=machine_config.skipped_dirs(name, cfg),
    )
    # same stamping as the panel's scan, or _ensure_cached() sees a local-only lib and never pulls
    provider.synced_cache_mode = bool(lib.get('synced_cache_mode', False))
    provider.remote_root = effective_remote_root(root, lib.get('remote_root', ''), _expand)
    if provider.remote_root and cache_roots_conflict(root, _expand(provider.remote_root)):
        provider.remote_root = ''   # A5 gate, as the panel's scan applies it: overlapping roots run as a plain local library

    def _at(path: str) -> List[AssetEntry]:
        with open(path, 'r', encoding='utf-8') as fh:
            data = json.load(fh)
        return [_entry_from_dict(d, provider) for d in data.get('entries', [])]

    cache_dir = _scan_cache_dir()
    try:
        return _at(_cache_file(provider, cache_dir))
    except Exception:
        pass
    if not indexed_fallback:
        return []
    try:
        # A library switched off on this machine is never rescanned, so a preference that moved
        # after its last scan (Sequence Detection) must not leave it holding no positions at all
        with open(_index_path(cache_dir), 'r', encoding='utf-8') as fh:
            identity = json.load(fh).get(name, '')
        return _at(_identity_cache_path(identity, cache_dir))
    except Exception:
        return []


def _library_name(entry) -> str:
    return getattr(getattr(entry, 'library', None), 'name', '')


def _path_key(path: str) -> str:
    if path.startswith('\\\\?\\UNC\\'):
        path = '\\\\' + path[8:]
    elif path.startswith('\\\\?\\'):
        path = path[4:]
    return os.path.normcase(os.path.abspath(os.path.normpath(path))) if path else ''


def reserve_cap_saves(paths, entries, is_countable) -> bool:
    return not reserve_cap_saves_result(paths, entries, is_countable)


def reserve_cap_saves_result(paths, entries, is_countable) -> str:
    """Reserve writes without a quota; keep writable-library and conflict checks."""
    pending = _cap_saves.setdefault(_path_key(_package_root()), {})
    new_paths = {_path_key(path) for path in paths}
    if not new_paths:
        return ''
    if any(path in pending and pending[path][2] for path in new_paths):
        return 'pending'
    from soul_path_utils import path_under
    from . import machine_config
    disabled = set(machine_config.disabled_names())
    libraries = [(_path_key(_expand_root(lib.get('path', ''))), lib.get('name', ''),
                  lib.get('name', '') in disabled or lib.get('read_only', False))
                 for lib in _saved_config().get('libraries', [])]
    reservations = {}
    for path in new_paths:
        owners = [(root, name, readonly) for root, name, readonly in libraries
                  if root and path_under(path, root)]
        if not owners:
            return 'library'
        root, name, readonly = max(owners, key=lambda owner: len(owner[0]))
        if readonly:
            return 'library'
        reservations[path] = (name, root, True)
    pending.update(reservations)
    return ''


def release_failed_cap_saves(paths) -> None:
    pending = _cap_saves.get(_path_key(_package_root()), {})
    for raw in paths:
        path = _path_key(raw)
        if path not in pending:
            continue
        pending.pop(path, None)


def rename_cap_saves(old_name: str, new_name: str) -> None:
    pending = _cap_saves.get(_path_key(_package_root()), {})
    for path, (name, root, writing) in list(pending.items()):
        if name == old_name:
            pending[path] = (new_name, root, writing)


def move_cap_saves(source: str, destination: str) -> None:
    from soul_path_utils import path_under
    source, destination = _path_key(source), _path_key(destination)
    pending = _cap_saves.get(_path_key(_package_root()), {})
    if not pending:
        return
    from . import machine_config
    disabled = set(machine_config.disabled_names())
    libraries = [(_path_key(_expand_root(lib.get('path', ''))), lib.get('name', ''))
                 for lib in _saved_config().get('libraries', [])
                 if lib.get('name', '') not in disabled and not lib.get('read_only', False)]
    for path, (name, root, writing) in list(pending.items()):
        if not path_under(path, source):
            continue
        target = _path_key(os.path.join(destination, os.path.relpath(path, source)))
        owners = [(r, n) for r, n in libraries if r and path_under(target, r)]
        if owners:
            root, name = max(owners, key=lambda owner: len(owner[0]))
        elif root and path_under(root, source):
            root = _path_key(os.path.join(destination, os.path.relpath(root, source)))
        pending.pop(path)
        pending[target] = (name, root, writing)


_disk_entries_cache: tuple = ()


def _scan_entries_from_disk() -> List[AssetEntry]:
    from . import machine_config

    paths = [_config_file(), machine_config.machine_json_path()] + sorted(
        glob.glob(os.path.join(_scan_cache_dir(), '*.json'))
    )
    stamps = []
    for p in paths:
        try:
            stamps.append((p, os.path.getmtime(p)))
        except OSError:
            pass
    cache_key = tuple(stamps)
    global _disk_entries_cache
    if _disk_entries_cache and _disk_entries_cache[0] == cache_key:
        return _disk_entries_cache[1]

    saved = _saved_config()
    cfg = machine_config.load()
    machine_config.apply_env(cfg)
    disabled = set(machine_config.disabled_names(cfg))
    out: List[AssetEntry] = []
    for lib in saved.get('libraries', []):
        if lib.get('name', '') in disabled:
            continue
        out.extend(_library_entries(lib, cfg, saved))
    _disk_entries_cache = (cache_key, out)
    return out


def _favorites_file() -> str:
    return os.path.join(_package_root(), 'favorites.json')


_fav_cache: tuple = ()


def _favorites() -> set:
    """The live panel's favorites set, else favorites.json (mtime-cached —
    the gallery asks isStarred per item per repaint)."""
    panel = live_panel()
    if panel is not None:
        return panel._favorites
    global _fav_cache
    path = _favorites_file()
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        mtime = 0
    if not _fav_cache or _fav_cache[0] != mtime:
        from .favorites import load_favorites
        _fav_cache = (mtime, load_favorites(path))
    return _fav_cache[1]


def favorites_stamp():
    """Cheap per-poll change signal for star state. Panel mode uses len():
    every toggle is add-all or remove-all, so len always moves. A same-length
    re-key (rename migration) is missed until the next full refresh — accepted."""
    panel = live_panel()
    if panel is not None:
        return ('panel', len(panel._favorites))
    try:
        return ('disk', os.path.getmtime(_favorites_file()))
    except OSError:
        return ('disk', 0)


def is_starred(e: AssetEntry) -> bool:
    from .favorites import entry_key
    return entry_key(e) in _favorites()


def set_starred(e: AssetEntry, starred: bool) -> bool:
    from .favorites import entry_key
    if getattr(e, 'library', None) is None:
        return False   # the panel's toggle handler skips library-less entries; don't pretend
    starred = bool(starred)
    if (entry_key(e) in _favorites()) == starred:
        return False
    panel = live_panel()
    if panel is not None:
        # the panel's toggle handler owns the sync contracts (KNOWN_ISSUES → Favorites)
        panel._on_favorite_toggle_requested([e])
        return True
    from .favorites import save_favorites
    favs = set(_favorites())
    (favs.add if starred else favs.discard)(entry_key(e))
    save_favorites(_favorites_file(), favs)
    global _fav_cache
    _fav_cache = ()
    return True


def is_gallery_model(e: AssetEntry) -> bool:
    # Multi-part Cargo kits and VDB volumes have no Component Builder equivalent — bake_model_usd() would run usd_baker against an unbakeable path. VDB covers the $F VDB sequences too, which import through the volume LOP instead. Can't reuse usd_baker.is_bakeable() here: usd_baker imports hou at module level, and this function must stay hou-free (called from plain-python tests/canary tooling).
    from .libraries.user import is_vdb
    return (e.asset_type == 'model' and bool(e.metadata.get('file'))
            and not e.locked and len(e.metadata.get('parts') or []) <= 1
            and not str(e.metadata.get('file', '')).lower().endswith('.blend')
            and not is_vdb(e.metadata.get('file', '')))


def is_gallery_plant(e: AssetEntry) -> bool:
    # 'model' too: Quixel Var-packs carry vars metadata and bake through the plant path
    return (e.asset_type in ('plant', 'model') and bool(e.metadata.get('vars'))
            and not e.locked)


_piece_cache: dict = {}


def geo_prototype_variants(usd: str) -> List[str]:
    try:
        key = (usd, os.path.getmtime(usd))
    except OSError:
        return []
    if key in _piece_cache:
        return _piece_cache[key]
    from pxr import Sdf, Usd
    from .usd_baker import ALL_PIECES_VARIANT
    names: List[str] = []
    try:
        stage = Usd.Stage.Open(
            Sdf.Layer.OpenAsAnonymous(usd), load=Usd.Stage.LoadNone)
        dp = stage.GetDefaultPrim()
        vs = dp.GetVariantSets().GetVariantSet('geo') if dp else None
        if vs:
            names = [n for n in vs.GetVariantNames()
                     if n != ALL_PIECES_VARIANT]
        if len(names) < 2:
            names = []
    except Exception:
        names = []
    _piece_cache[key] = names
    return names


def baked_piece_variants(e: AssetEntry, usd: Optional[str] = None) -> List[str]:
    """'geo' variant names of an existing single-FBX kit bake, the merged
    ALL_PIECES_VARIANT excluded — [] until a piece bake exists on disk.
    Memoized by (path, mtime); the find-stat runs once per data-source refresh
    per entry, which is the accepted listing cost."""
    src = e.metadata.get('file', '')
    if os.path.splitext(src)[1].lower() != '.fbx':
        return []
    if usd is None:
        usd = existing_usd(e)
    if not usd:
        return []
    return geo_prototype_variants(usd)


_pack_cache: dict = {}


# usd_baker.PACK_PROTOTYPES, duplicated rather than imported: usd_baker imports
# hou at module level and this module stays importable without it.
PACK_PROTOTYPES = 'Prototypes'


def pack_component_paths(usd: str) -> List[str]:
    """Component prim paths inside a baked assembly PACK — [] for every other
    bake. Memoized by (path, mtime); opens with LoadNone first so regular
    component bakes skip loading payloads entirely, and loads only when root
    kind == 'assembly'."""
    try:
        key = (usd, os.path.getmtime(usd))
    except OSError:
        return []
    if key in _pack_cache:
        return _pack_cache[key]
    from pxr import Sdf, Usd
    paths: List[str] = []
    try:
        stage = Usd.Stage.Open(
            Sdf.Layer.OpenAsAnonymous(usd), load=Usd.Stage.LoadNone)
        root = stage.GetDefaultPrim()
        if root and Usd.ModelAPI(root).GetKind() == 'assembly':
            stage.Load()
            # under the prototypes scope, NOT every component in the pack: the
            # placements that lay the kit out are components too (an assembly's
            # children are, USD's model hierarchy has no other spelling), and
            # each one references the prototype a card already stands for
            protos = root.GetPath().AppendChild(PACK_PROTOTYPES)
            paths = [p.GetPath().pathString
                     for p in Usd.PrimRange(root, Usd.PrimIsModel)
                     if Usd.ModelAPI(p).GetKind() == 'component'
                     and p.GetPath().HasPrefix(protos)]
    except Exception:
        paths = []
    _pack_cache[key] = paths
    return paths


def pack_card_paths(e: AssetEntry, usd: Optional[str] = None) -> List[str]:
    """One gallery card per model in a baked kit — [] until the pack is baked
    (the group names live inside the FBX, unknowable while listing)."""
    if not is_gallery_model(e):
        return []
    if os.path.splitext(e.metadata.get('file', ''))[1].lower() != '.fbx':
        return []
    if usd is None:
        usd = existing_usd(e)
    return pack_component_paths(usd) if usd else []


def pack_card_file(usd: str, prim_path: str) -> str:
    """The model's own small USD inside a baked pack. What a card hands Houdini as
    its FILE: the Stage Manager's drop keeps only the file path, so a card
    addressed as a prim inside the pack brings the whole kit in.

    PREDICTED, never probed — the gallery reads `filePath` once before
    `prepareItemForUse` bakes and again after, and the two must agree (see the
    native-drag entry in KNOWN_ISSUES); an isfile gate would answer the pack
    before the bake and the model after."""
    from . import usd_baker
    return usd_baker.pack_model_file(usd, prim_path) if usd and prim_path else ''


def pack_card_labels(paths) -> dict:
    """Gallery labels for pack cards: the shared stem stripped at a word
    boundary, underscores spaced — ``/City/KB3D_EVC_BldgLG_A_grp`` reads as
    ``BldgLG A``."""
    leaves = [p.rsplit('/', 1)[-1] for p in paths]
    pre = os.path.commonprefix(leaves)
    pre = pre[:pre.rfind('_') + 1]
    suf = os.path.commonprefix([n[::-1] for n in leaves])[::-1]
    suf = suf[suf.find('_'):] if '_' in suf else ''
    labels = {}
    for path, leaf in zip(paths, leaves):
        stem = leaf[:len(leaf) - len(suf)] if suf else leaf
        core = stem[len(pre):]
        # 'Building_01_grp' … stripped to '01' names nothing — keep the stem
        labels[path] = (core if len(core) > 2 else stem or leaf).replace('_', ' ').strip()
    return labels


def variant_card_names(e: AssetEntry, usd: Optional[str] = None) -> List[str]:
    """One gallery card per 'geo'-set variant — [] for plain models."""
    if is_gallery_plant(e):
        return ['Var{}'.format(v['var'])
                for v in sorted(e.metadata.get('vars') or [], key=lambda v: v['var'])]
    if is_gallery_model(e):
        return baked_piece_variants(e, usd=usd)
    return []


def wants_whole_card(e: AssetEntry) -> bool:
    """Kits keep a whole-asset card (default 'All' variant) beside the piece
    cards; a plant's merged form is not meaningful, so plants do not."""
    return is_gallery_model(e) and not is_gallery_plant(e)


def item_id(e: AssetEntry) -> str:
    # folder + name + ext, not metadata['file']: the preview panel rewrites 'file' in place on a LOD pick
    return '{}|{}|{}{}'.format(getattr(e.library, 'name', ''), e.folder_path, e.name,
                               os.path.splitext(e.metadata.get('file', ''))[1].lower())


def is_gallery_material(e: AssetEntry) -> bool:
    return e.asset_type == 'material' and not e.locked


def material_item_id(e: AssetEntry) -> str:
    # 'mat|' prefix so a material never collides with a model id in a mixed drag payload
    return 'mat|{}|{}|{}'.format(getattr(e.library, 'name', ''), e.folder_path, e.name)


def material_prim_path(e: AssetEntry) -> str:
    """Prim path of the Material inside its baked layer. Also the destination
    Houdini derives from ``name``, so both ends of a drop agree."""
    from .asset_loader import _usd_safe_name
    return '/materials/' + _usd_safe_name(e.name)


def _entries() -> List[AssetEntry]:
    panel = live_panel()
    return panel._all_entries if panel is not None else _scan_entries_from_disk()


def model_entries() -> List[AssetEntry]:
    return [e for e in _entries() if is_gallery_model(e) or is_gallery_plant(e)]


def material_entries() -> List[AssetEntry]:
    return [e for e in _entries() if is_gallery_material(e)]


def native_drag_payload(entries: List[AssetEntry], kind: str = None) -> bytes:
    """`hou.qt.mimeType.asset` JSON for the gallery-eligible subset of *entries*.

    Seven parallel arrays required by husd.assetutils.getInfoFromAssetJsonData,
    which resolves ids through the soulassetlib: data sources (prepareItemForUse bakes
    at drop time — never bake here). ``assettypes`` is what routes each item:
    'material' lands at /materials/<name> and binds, anything else goes to the
    layout asset generator."""
    # homogeneous: consumers act on assets[0] without checking its assettype
    if kind == 'material':
        entries = [e for e in entries if is_gallery_material(e)]
    elif kind == 'model' or any(is_gallery_model(e) for e in entries):
        entries = [e for e in entries if is_gallery_model(e)]
    items = []
    for e in entries:
        if is_gallery_model(e):
            usd = usd_path(e)   # absolute: component_root has to stat it
            root = component_root(usd) if usd and os.path.isfile(usd) else ''
            items.append((item_id(e), 'asset', e.name, reference_path(usd),
                          {'primpath': root, 'refprimpath': root, 'variants': {}},
                          SOURCE_PREFIX))
        elif is_gallery_material(e):
            prim = material_prim_path(e)
            items.append((material_item_id(e), 'material', e.name,
                          reference_path(material_usd_path(e)),
                          {'name': prim.rsplit('/', 1)[-1], 'refprimpath': prim, 'variants': {}},
                          MATERIAL_SOURCE_PREFIX))
    if not items:
        return b''
    return json.dumps({
        'ids':        [i[0] for i in items],
        'types':      ['sidefx_usd_file_source'] * len(items),
        'assettypes': [i[1] for i in items],
        'labels':     [i[2] for i in items],
        'filepaths':  [i[3] for i in items],
        'asset_data': [json.dumps(i[4]) for i in items],
        'sources':    [[i[5], ''] for i in items],
    }).encode('utf-8')


def reference_path(path: str) -> str:
    """The form handed to Houdini for a referenced USD — `$VAR`/`$HIP`-rooted when
    the panel's path prefs allow.

    A gallery drop writes this straight into a scene (materiallinker `filepath_N`,
    assetreference), so an absolute `C:/...` there is a scene that cannot open on
    another machine. Only the boundary is rewritten: cache lookups and freshness
    checks keep using the absolute path, since `$VAR` forms never pass `isfile`.
    """
    if not path or _absolute_paths():
        return path
    try:
        # allow_spaces: USD/LOP parms take spaced paths, unlike hscript-expanded ones
        return _loader()._relativize(path, allow_spaces=True)
    except Exception:
        return path


def renderer_name() -> str:
    return 'Karma'


def _usd_renderer_name() -> str:
    return 'MaterialX' if _loader()._prefer_mtlx_builder else renderer_name()


def _cache_root() -> str:
    from .machine_config import thumbnail_root
    panel = live_panel()
    return (panel._cache_root() if panel is not None
            else _saved_config().get('thumbnail_cache_path') or thumbnail_root())


def pack_thumbnail_paths(entry: AssetEntry, prim_paths) -> dict:
    """{prim path: expected preview path} for a whole pack — one cache lookup
    for all its cards, and the files may not exist yet."""
    from . import geo_preview
    usd = existing_usd(entry)
    if not usd:
        return {}
    root = _cache_root()
    return {p: geo_preview.prim_preview_path(usd, p, root) for p in prim_paths}


def pack_thumbnail_path(entry: AssetEntry, prim_path: str) -> str:
    """Where a pack card's own picture lives — the file may not exist yet, and
    the caller falls back to the pack's while the render is queued."""
    from . import geo_preview
    usd = existing_usd(entry)
    return geo_preview.prim_preview_path(usd, prim_path, _cache_root()) if usd else ''


def queue_pack_thumbnails(entry: AssetEntry, prim_paths) -> int:
    """Render the pack's missing per-model pictures in the background."""
    usd = existing_usd(entry)
    return queue_pack_thumbnails_for_usd(usd, prim_paths)


def queue_pack_thumbnails_for_usd(usd: str, prim_paths) -> int:
    """Queue per-model pictures for an already-baked pack path."""
    try:
        from . import geo_preview
        return geo_preview.queue_prim_previews(
            usd, prim_paths, _cache_root()) if usd else 0
    except Exception as e:
        debug_log.exc('pack_thumbnails', always=True, usd=usd)
        return 0


def thumbnail_path(entry: AssetEntry) -> str:
    cache_root = _cache_root()
    if entry.asset_type == 'material':
        from . import mat_preview
        rendered = mat_preview._cache_path(
            renderer_name().lower(), mat_preview.cache_key_for_entry(entry), cache_root)
    else:
        from .hdri_preview import mirrored_thumb_path
        rendered = mirrored_thumb_path(entry, cache_root)
    if rendered and os.path.isfile(rendered):
        return rendered
    # never a raw vendor preview: ~700KB each locked the main thread (KNOWN_ISSUES)
    from .thumbnail_cache import cached_thumb_if_valid
    scaled = cached_thumb_if_valid(entry.preview_path or '', cache_root)
    if scaled:
        return scaled
    raw = entry.preview_path or ''
    if raw and os.path.isfile(raw) and os.path.getsize(raw) <= _MAX_GALLERY_THUMB_BYTES:
        return raw
    return ''   # no thumbnail beats a frozen pane — the grid caches a scaled one on next browse


def existing_usd(entry: AssetEntry) -> str:
    return _loader().find_model_usd(entry, _usd_renderer_name())


def usd_path(entry: AssetEntry) -> str:
    """Stable path for the gallery: the existing USD, or where the bake will land
    (Houdini reads filePath before prepareItemForUse and again after — it must not change)."""
    return _loader().model_usd_path(entry, _usd_renderer_name())


def ensure_usd(entry: AssetEntry) -> str:
    """Cached/native USD path for *entry*, baking on demand. Raises on failure."""
    loader = _loader()
    _pull_local(loader, entry)
    path = existing_usd(entry)
    if path:
        return path
    path = loader.bake_model_usd(entry, _usd_renderer_name(), use_absolute=_absolute_paths())
    if not path:
        raise RuntimeError('Baking "{}" to USD failed.'.format(entry.name))
    return path


def _pull_local(loader, entry: AssetEntry):
    # synchronous by contract — Houdini's prepareItemForUse is where a data source "may download the item's data"
    if not loader.ensure_local([entry]):
        raise RuntimeError('Cancelled while downloading "{}".'.format(entry.name))
    if loader._ensure_cached(entry) is False:
        raise RuntimeError('"{}" could not be cached from its remote source.'.format(entry.name))


def material_usd_path(entry: AssetEntry) -> str:
    """Stable path for the material gallery: the existing bake, or where it will land."""
    return _loader().material_usd_path(entry, _usd_renderer_name())


def ensure_material_usd(entry: AssetEntry) -> str:
    """Baked USD path for *entry*, baking on demand. Raises on failure."""
    loader = _loader()
    _pull_local(loader, entry)
    path = loader.find_material_usd(entry, _usd_renderer_name())
    if path:
        return path
    path = loader.bake_material_usd(entry, _usd_renderer_name())
    if not path:
        raise RuntimeError('Baking "{}" to USD failed.'.format(entry.name))
    return path


def component_root(usd_path: str) -> str:
    """Prim path of the component root (the layer's defaultPrim), memoised per file mtime."""
    try:
        key = (usd_path, os.path.getmtime(usd_path))
    except OSError:
        return ''
    if key in _root_cache:
        return _root_cache[key]
    from pxr import Sdf
    root = ''
    try:
        # anonymous + metadataOnly: cheap, and bypasses the layer registry, which can still hold the baker's handle
        layer = Sdf.Layer.OpenAsAnonymous(usd_path, metadataOnly=True)
        if layer is not None:
            name = layer.defaultPrim or (layer.rootPrims[0].name if layer.rootPrims else '')
            root = '/' + name if name else ''
    except Exception:
        root = ''
    _root_cache[key] = root
    return root


def show_in_gallery() -> Optional[object]:
    """Point Houdini's Asset Catalog / Paint Instances gallery at SoulAssetLib."""
    import hou
    ds = hou.AssetGalleryDataSource(SOURCE_PREFIX)
    if not ds.isValid():
        return None
    hou.ui.setSharedLayoutDataSource(ds)   # the pane follows this, not the 'layout'-named gallery slot
    return ds


def show_materials_in_gallery() -> Optional[object]:
    """Point Houdini's Material LOP gallery / Material Linker at SoulAssetLib.

    Not done on startup: unlike the layout slot, the 'material' slot has a valid
    stock default ($HH/materialCatalog.db) that we must not stomp uninvited."""
    import hou
    ds = hou.AssetGalleryDataSource(MATERIAL_SOURCE_PREFIX)
    if not ds.isValid():
        return None
    hou.ui.setSharedAssetGalleryDataSource(ds, 'material')
    return ds
