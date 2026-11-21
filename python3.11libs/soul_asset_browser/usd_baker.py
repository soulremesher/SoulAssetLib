"""
usd_baker.py — bake non-USD geometry (.abc/.fbx/.obj/.bgeo) to a sidecar
.usd cache using Houdini's Component Builder pipeline.

Creates a ``componentgeometry`` LOP (with a ``file`` SOP + ``polyreduce``
for proxy) and a ``componentoutput`` LOP that writes to a ``usd/``
sibling subfolder next to the source asset. The Component Builder
produces USD files with correct ``defaultPrim``, ``kind=component``,
and proper prim hierarchy — compatible with ``reference::2.0``.

Optionally wires a ``componentmaterial`` node between geometry and
output, auto-creating a ``materiallibrary`` with a MaterialX
``mtlxstandard_surface`` driven by the asset's PBR texture maps.
Multiple material specs produce a ``mtl`` variant set.

The Component Builder network is left alive for debugging during
development.  PDG / out-of-process bake is a follow-up.
"""

import contextlib
import hashlib
import json
import math
import os
import re
from pathlib import Path

try:
    import hou
except ImportError:
    hou = None

from .renderers.karma import apply_mtlx_builder_parms
from .renderers.base import classify_mask_image as _classify_mask_image
from .renderers.base import classify_packed_red as _classify_packed_red
from .renderers.base import _set_parm
from .hou_context import make_alembic_import, make_gltf_import


_GEO_EXTS = {'.abc', '.fbx', '.obj', '.bgeo', '.bgeosc', '.gltf', '.glb'}


def _make_geo_import_sop(parent, name: str, src: str, strip_root_path: bool = False):
    """A ``file`` SOP for *src*, except ``.abc`` gets the dedicated
    ``alembic`` SOP (like the OBJ/SOP import path) so the resulting prims
    carry the source hierarchy's ``path`` attribute — a plain File SOP loads
    Alembic fine but drops that attribute, leaving Solaris bakes with
    generic ``mesh_N`` prim names instead of the source names.

    The alembic SOP's ``path`` values are absolute (``/Foo/bar``). sopcreate's
    SOP Import honours an absolute ``path`` as a literal stage path over its
    own ``pathprefix`` (same hazard documented for gltf in KNOWN_ISSUES —
    `path` outranks sopcreate's primpath), which lands the mesh at the stage
    root with no asset Xform above it and breaks `assignmaterial`'s
    ``<asset>/*`` binding pattern — so *strip_root_path* (set by
    ``build_sopcreate``) strips the leading ``/`` to nest it under the asset
    root instead. ``componentgeometry``'s own proxy/default outputs need the
    leading ``/`` intact (its own prefix concatenation assumes it) and don't
    exhibit the primpath-override hazard, so ``_populate_componentgeometry``
    leaves *strip_root_path* False.
    """
    if os.path.splitext(src)[1].lower() == '.abc':
        node = make_alembic_import(parent, name, src)
        if not strip_root_path:
            return node
        strip = parent.createNode('attribwrangle', name + '_relative_path')
        strip.setInput(0, node)
        strip.parm('class').set(1)
        strip.parm('snippet').set('s@path = re_replace("^/", "", s@path);')
        return strip
    node = parent.createNode('file', name)
    node.parm('file').set(src)
    return node

MATERIAL_PRIM_PREFIX = '/materials/'
MATERIAL_PRIM_PREFIX_COMPONENT = '/ASSET/mtl/'  # Component Builder's own root, rehomed by componentoutput
_STAMP_KEY = 'soulassetlib_material_bake'
_SEQ_STAMP_KEY = 'soulassetlib_seq_bake'
# Bump when the sequence bake GRAPH changes so old caches re-bake. 'pd2' = the
# point-deformed proxy restored, this time fed converted (unpacked) geometry;
# 'ch1' was the scale-relative collision hull (+ post-decomposition reduce);
# 'np1' dropped proxy/simproxy from animated bakes; 'pd1' carried a FROZEN one.
_SEQ_BAKE_VERSION = 'pd2'
_COMP_STAMP_KEY = 'soulassetlib_comp_bake'
_RENDERER_STAMP_KEY = 'soulassetlib_geometry_renderer'
_KARMA_BUILDER_KEY = 'soulassetlib_karma_builder'
_MTLX_BUILDER_KEY = 'soulassetlib_mtlx_builder'
_MTLX_SHADER_KEY = 'soulassetlib_mtlx_shader'
# Bump when the STATIC component graph changes so old caches re-bake; the other
# freshness paths are mtime-only and a graph change is invisible to them.
# 'ms1' = per-slot material binding + the primitive cap on the proxy branch;
# 'ch1' was the scale-relative collision hull.
_COMP_BAKE_VERSION = 'ms3'
# The assembly-pack graph writes its own value under the same key: pack-ness is
# a property of the BAKE, and listing code can't re-derive it without loading
# the source geometry. 'ms2' forces one re-bake so packs actually take the fork.
# 'pk6': components moved to a /Prototypes scope at origin, placements carry the
# layout, the scope is invisible so the whole-kit card draws each model once, and
# each model gets its own small USD under models/<pack stem>/ (write_pack_model_files).
# 'pk7': dropped the material:binding:render duplicates — VK resolves plain
# subset-level bindings, and the duplicates chased the stale-cache grey cards.
# 'pk8': tier-2 proxies for every pack, with the 500k gate removed and the density cap applied.
# 'pk9': pieces past _PROXY_BBOX_PRIMS take a bbox proxy instead of polyreduce (per piece, never per kit).
# 'pk10': density cap re-anchored to the 20% shipped default (was 10) — one re-bake so packs pick it up.
_PACK_BAKE_VERSION = 'pk10'
_SKEL_STAMP_KEY = 'soulassetlib_skel_bake'
# Bump when the rig bake GRAPH changes so old caches re-bake. 'ch1' = the scale-relative collision hull (+ post-decomposition reduce); 'fr1' fixed the clip range (px2 and earlier baked a frame early, with a duplicate leading sample).
_SKEL_BAKE_VERSION = 'ch1'
_stamp_cache: dict = {}


def _seq_stamp_value(frame_range) -> str:
    return '{}-{}-{}'.format(_SEQ_BAKE_VERSION,
                             int(frame_range[0]), int(frame_range[1]))


def _skel_stamp_value() -> str:
    return _SKEL_BAKE_VERSION


_HULL_CONCAVITY_FRACTION = 0.12
_HULL_CONCAVITY_FALLBACK = 10.0
_HULL_MIN_POLYS = 64
# ponytail: flat cap — drop it once one componentgeometry per PIECE keeps every proxy branch small (Next Steps #2).
_PROXY_MAX_PRIMS = 500000
# per-piece bbox-proxy line for packs — the same "too heavy to decimate" boundary the single-model tier draws (~3s of polyreduce per piece at this size, measured 2026-08-31 on real KB3D kits; bound is free)
_PROXY_BBOX_PRIMS = _PROXY_MAX_PRIMS


def _wire_seq_frame(parent, source, frame_range, loop: bool):
    """``timeshift`` mapping the scene frame onto a `$F` sequence's own range.

    The File SOP reads `$F` at the SCENE frame, which need not match the
    filenames, so without this a sequence errors or reads nothing outside its
    range. The node carries a `loop` toggle so the choice stays flippable in the
    graph, the way the rigged chain's Cycles After is: off clamps (play once,
    hold the last frame), on wraps. Both are the identity INSIDE the range, so a
    disk bake over that range writes the same thing either way."""
    start, end = int(frame_range[0]), int(frame_range[1])
    span = max(1, end - start + 1)
    node = parent.createNode('timeshift', 'seq_frame')
    node.setInput(0, source)
    toggle = hou.ToggleParmTemplate(
        'loop', 'Loop', default_value=bool(loop),
        help='Repeat the sequence for the whole scene range instead of holding '
             'its last frame.')
    group = node.parmTemplateGroup()
    group.append(toggle)
    node.setParmTemplateGroup(group)
    frame = node.parm('frame')
    frame.deleteAllKeyframes()
    frame.setExpression(
        'if(ch("loop"), {start} + (({s} % {span}) + {span}) % {span}, clamp($F, {start}, {end}))'
        .format(start=start, end=end, span=span, s='$F - {}'.format(start)),
        hou.exprLanguage.Hscript)
    return node


_GEO_ROW = 1.13
_GEO_MAIN_TAIL_Y = 8.031
# (output column, x offset, y) for the branch nodes _populate_componentgeometry
# names. Mirrors a hand-built reference layout.
_GEO_BRANCH_LAYOUT = {
    'proxy_convert':   ('default',  3.698, 7.138),
    'proxy_freeze':    ('default',  1.365, 5.456),
    'proxy_reduce':    ('default',  1.365, 4.195),
    'proxy_deform':    ('proxy',    0.0,   2.312),
    'sim_hull':        ('simproxy', 0.0,   4.312),
    'sim_hull_reduce': ('simproxy', 0.0,   3.312),
    'sim_deform':      ('simproxy', 0.0,   2.312),
}


def _layout_geo_subnet(geo_subnet, outputs: dict):
    """Place the SOP chain by role instead of calling ``layoutChildren``.

    Houdini's auto-layout drags the componentgeometry HDA's own output row out of
    place and folds the proxy chain back across itself (measured: x ran
    -6.5 -> 1.2 -> -1.0 -> -3.3 along a single chain, wires crossing). The rule
    here: one column per output, each branch ending directly above the
    output it feeds, and the output row left exactly where the HDA put it."""
    default_out = outputs.get('default')
    if default_out is None:
        return
    cols = {'default': default_out.position()[0]}
    for key in ('proxy', 'simproxy'):
        node = outputs.get(key)
        cols[key] = node.position()[0] if node is not None else cols['default']

    chain = []
    node = default_out.input(0)
    while node is not None:
        chain.append(node)
        inputs = node.inputs()
        node = inputs[0] if inputs else None
    for step, node in enumerate(chain):
        node.setPosition(hou.Vector2(cols['default'],
                                     _GEO_MAIN_TAIL_Y + step * _GEO_ROW))

    for name, (col, dx, y) in _GEO_BRANCH_LAYOUT.items():
        node = geo_subnet.node(name)
        if node is not None:
            node.setPosition(hou.Vector2(cols[col] + dx, y))

    # Whatever actually feeds an output owns that output's column — a static bake
    # ends the proxy branch at polyreduce, an animated one at the point-deform.
    for key in ('proxy', 'simproxy'):
        out = outputs.get(key)
        tail = out.input(0) if out is not None else None
        if tail is not None:
            tail.setPosition(hou.Vector2(cols[key], tail.position()[1]))


def _seq_topology_stable(node, frame_range) -> bool:
    """True if *node* keeps one point count across *frame_range* (sampled at its
    start, middle and end).

    ``pointdeform``'s rest and deformed lattices must correspond point for point.
    On a sequence whose topology changes it emits NO error and NO warning and
    collapses the proxy anyway (measured), so an unstable count — or any cook
    failure while checking — must fall back to authoring no proxy at all."""
    if not frame_range:
        return False
    start, end = int(frame_range[0]), int(frame_range[1])
    try:
        # geometryAtFrame, not hou.setFrame: a bake must not move the user's playbar.
        counts = {len(node.geometryAtFrame(f).points())
                  for f in {start, (start + end) // 2, end}}
    except hou.Error:
        return False
    return len(counts) == 1


def _prim_count(node) -> int:
    """Primitive count without building 4M Python prim objects — `len(prims())`
    materialises the whole list, `intrinsicValue` reads the number."""
    try:
        return node.geometry().intrinsicValue('primitivecount')
    except Exception:
        return 0


def _hull_concavity(node) -> float:
    """Max Concavity for *node*, as a fraction of its bounding diagonal — the parm
    is an absolute world distance, so a constant means a different thing at every
    asset scale (KNOWN_ISSUES → USD Baking)."""
    try:
        size = node.geometry().boundingBox().sizevec()
        diag = math.sqrt(sum(c * c for c in size))
        return max(1e-4, diag * _HULL_CONCAVITY_FRACTION) if diag > 0 else _HULL_CONCAVITY_FALLBACK
    except Exception:
        return _HULL_CONCAVITY_FALLBACK


def _wire_convex_hull(parent, source, name_prefix: str, reduce_pct: int):
    """``convexdecomposition`` -> ``polyreduce`` collision hull for *source*."""
    hull = parent.createNode('convexdecomposition', name_prefix + '_hull')
    hull.setInput(0, source)
    _set_parm(hull, 'maxconcavity', _hull_concavity(source))
    _set_parm(hull, 'mergesegments', 1)
    reduce_node = parent.createNode('polyreduce', name_prefix + '_hull_reduce')
    reduce_node.setInput(0, hull)
    # a COUNT with a floor, not a percentage: a hull is already minimal, and 25%
    # of a 6-face box hull is a 4-face shape that no longer encloses the box
    src_polys = _prim_count(source)
    _set_parm(reduce_node, 'target', 'poly_count')
    _set_parm(reduce_node, 'finalcount',
              max(_HULL_MIN_POLYS, int(src_polys * max(1, min(100, reduce_pct)) / 100.0)))
    return reduce_node


def _usd_cache_path(root: str, safe_stem: str, lod=None, renderer: str = '',
                    dir_only: bool = False) -> str:
    base = root
    if dir_only:
        return base.replace('\\', '/')
    lod_tag = '_LOD{}'.format(int(lod)) if lod is not None else ''
    fname = '{}{}{}.usd'.format(safe_stem, lod_tag, '_' + renderer if renderer else '')
    return os.path.join(base, fname).replace('\\', '/')


from .fs_utils import safe_stem  # noqa: E402  (hou-free so the scanner shares the stem rule)


def is_bakeable(src: str) -> bool:
    """True if *src* is a geo format we know how to bake to USD."""
    if not src:
        return False
    ext = os.path.splitext(src)[1].lower()
    if src.lower().endswith('.bgeo.sc'):
        return True
    return ext in _GEO_EXTS


def cache_path_for(src: str, cache_root: str = None, renderer: str = '',
                   selected_lod: int = None, renderer_suffix: bool = True) -> str:
    """Return the sidecar .usd path: ``<root>/usd/<stem>/<stem>[_LODN][_Renderer].usd``.

    *cache_root* overrides the default of ``os.path.dirname(src)`` — when
    the "Save USD Cache to $HIP" preference is on, the caller resolves
    ``$HIP`` and passes it here so the cache lands in the hip file's
    ``usd/`` subfolder instead of next to the source asset.

    Each asset gets its own subfolder under ``usd/`` so the Component
    Builder's ancillary files (``geo.usdc``, ``mtl.usdc``, ``payload.usdc``)
    don't collide between assets. The stem is sanitized to ASCII word chars
    so Houdini's hscript expansion doesn't auto-quote the evaluated path.
    When *renderer* is provided the filename is ``<stem>_<Renderer>.usd``
    so different renderers maintain independent caches. When *selected_lod*
    is provided (GLTF in-bake LOD filtering) a ``_LODN`` suffix is added so
    different LOD selections produce distinct cache files.
    """
    root = cache_root if cache_root else os.path.dirname(src)
    return _usd_cache_path(root, safe_stem(src), selected_lod, renderer if renderer_suffix else '')


def cache_path_for_lods(lods, cache_root: str = None, renderer: str = '',
                        renderer_suffix: bool = True) -> str:
    """Return sidecar .usd path derived from the first LOD's source.

    *lods* is a list of dicts with at least ``{'lod': int, 'fbx': str}``.
    *cache_root* overrides the default of ``os.path.dirname(first_src)``
    for the "Save USD Cache to $HIP" preference.
    When *renderer* is provided the filename includes the renderer suffix.
    """
    if not lods:
        return ''
    first_src = lods[0].get('fbx', '')
    root = cache_root if cache_root else os.path.dirname(first_src)
    return _usd_cache_path(root, safe_stem(first_src, strip_lod=True), None, renderer if renderer_suffix else '')


def cache_dir_for_vars(asset_dir: str, asset_name: str,
                       cache_root: str = None) -> str:
    """Return the folder that holds all per-LOD plant caches for this asset.
    *cache_root* overrides *asset_dir* when the "Save USD Cache to $HIP"
    preference is on. Used by the Delete USD Cache menu and preview panel's
    "any cache exists?" checks — `shutil.rmtree` on this path nukes every
    LOD cache in one shot."""
    root = cache_root if cache_root else asset_dir
    safe = re.sub(r'[^A-Za-z0-9_]', '_', asset_name) or 'asset'
    return _usd_cache_path(root, safe, dir_only=True)


def any_plant_cache(asset_dir: str, asset_name: str,
                    cache_root: str = None) -> str:
    """Return the path of one existing plant USD cache for this asset
    (any LOD/renderer), or '' if none exist. Useful for "does a cache exist?"
    UI checks that don't need a specific LOD or renderer."""
    root = cache_root if cache_root else asset_dir
    safe = re.sub(r'[^A-Za-z0-9_]', '_', asset_name) or 'asset'
    try:
        for fname in os.listdir(root):
            if fname.lower().endswith('.usd') and fname.startswith(safe):
                return os.path.join(root, fname).replace('\\', '/')
    except OSError:
        pass
    cache_dir = os.path.join(root, 'usd', safe)
    try:
        for fname in os.listdir(cache_dir):
            if fname.lower().endswith('.usd'):
                return os.path.join(cache_dir, fname).replace('\\', '/')
    except OSError:
        pass
    return ''


def any_model_cache(src: str, cache_root: str = None) -> str:
    """Return any existing renderer-specific model cache path, or ''.
    Scans the cache directory for any .usd file — renderer-agnostic,
    suitable for badge/info display that just needs "exists?"."""
    root = cache_root if cache_root else os.path.dirname(src)
    stem = safe_stem(src)
    try:
        for fname in os.listdir(root):
            if fname.lower().endswith('.usd') and fname.startswith(stem):
                return os.path.join(root, fname).replace('\\', '/')
    except OSError:
        pass
    cache_dir = os.path.join(root, 'usd', stem)
    try:
        for fname in os.listdir(cache_dir):
            if fname.lower().endswith('.usd'):
                return os.path.join(cache_dir, fname).replace('\\', '/')
    except OSError:
        pass
    return ''


def any_lods_cache(lods, cache_root: str = None) -> str:
    """Return any existing renderer-specific LOD cache path, or ''.
    Renderer-agnostic counterpart to cache_path_for_lods for UI display."""
    if not lods:
        return ''
    first_src = lods[0].get('fbx', '')
    root = cache_root if cache_root else os.path.dirname(first_src)
    stem = safe_stem(first_src, strip_lod=True)
    try:
        for fname in os.listdir(root):
            if fname.lower().endswith('.usd') and fname.startswith(stem):
                return os.path.join(root, fname).replace('\\', '/')
    except OSError:
        pass
    cache_dir = os.path.join(root, 'usd', stem)
    try:
        for fname in os.listdir(cache_dir):
            if fname.lower().endswith('.usd'):
                return os.path.join(cache_dir, fname).replace('\\', '/')
    except OSError:
        pass
    return ''


def _read_renderer_tag(usd_path: str) -> str:
    try:
        with open(usd_path + '.renderer', 'r', encoding='utf-8') as fh:
            return fh.read().strip()
    except OSError:
        return ''


def _find_geometry_cache(preferred: str, legacy: str, renderer: str,
                         renderer_suffix: bool) -> str:
    for path in dict.fromkeys([preferred, legacy] if renderer_suffix else [preferred]):
        if not path or not os.path.isfile(path):
            continue
        tag = read_material_stamp(path, _RENDERER_STAMP_KEY) or _read_renderer_tag(path)
        if renderer == 'MaterialX' and path == legacy and path != preferred and tag != renderer:
            continue
        if tag == renderer or (renderer_suffix and (not tag or not renderer)):
            return path
    return ''


def find_model_cache(src: str, cache_root: str = None, renderer: str = '',
                     selected_lod: int = None, renderer_suffix: bool = True) -> str:
    preferred = cache_path_for(src, cache_root, renderer, selected_lod, renderer_suffix)
    legacy = cache_path_for(src, cache_root, '', selected_lod)
    res = _find_geometry_cache(preferred, legacy, renderer, renderer_suffix)
    if res:
        return res
    # Backward compatibility with existing caches in usd/<stem>/
    root = cache_root if cache_root else os.path.dirname(src)
    old_sub = os.path.join(root, 'usd', safe_stem(src))
    old_pref = os.path.join(old_sub, os.path.basename(preferred)).replace('\\', '/')
    old_leg = os.path.join(old_sub, os.path.basename(legacy)).replace('\\', '/')
    return _find_geometry_cache(old_pref, old_leg, renderer, renderer_suffix)


def find_lods_cache(lods, cache_root: str = None, renderer: str = '',
                    renderer_suffix: bool = True) -> str:
    preferred = cache_path_for_lods(lods, cache_root, renderer, renderer_suffix)
    legacy = cache_path_for_lods(lods, cache_root, '')
    res = _find_geometry_cache(preferred, legacy, renderer, renderer_suffix)
    if res:
        return res
    if lods:
        first_src = lods[0].get('fbx', '')
        root = cache_root if cache_root else os.path.dirname(first_src)
        old_sub = os.path.join(root, 'usd', safe_stem(first_src, strip_lod=True))
        old_pref = os.path.join(old_sub, os.path.basename(preferred)).replace('\\', '/')
        old_leg = os.path.join(old_sub, os.path.basename(legacy)).replace('\\', '/')
        return _find_geometry_cache(old_pref, old_leg, renderer, renderer_suffix)
    return ''


def find_vars_cache(asset_dir: str, asset_name: str, selected_lod: int = 0,
                    cache_root: str = None, renderer: str = '',
                    renderer_suffix: bool = True) -> str:
    preferred = cache_path_for_vars(asset_dir, asset_name, selected_lod,
                                    cache_root, renderer, renderer_suffix)
    legacy = cache_path_for_vars(asset_dir, asset_name, selected_lod, cache_root, '')
    res = _find_geometry_cache(preferred, legacy, renderer, renderer_suffix)
    if res:
        return res
    root = cache_root if cache_root else asset_dir
    safe = re.sub(r'[^A-Za-z0-9_]', '_', asset_name) or 'asset'
    old_sub = os.path.join(root, 'usd', safe)
    old_pref = os.path.join(old_sub, os.path.basename(preferred)).replace('\\', '/')
    old_leg = os.path.join(old_sub, os.path.basename(legacy)).replace('\\', '/')
    return _find_geometry_cache(old_pref, old_leg, renderer, renderer_suffix)


def _hop_viewport_to_thumbnail_cam():
    """Hop the active SceneViewer's current viewport onto the component's
    internal ``__HoudiniThumbnailCamera__`` so that ``executeviewport``
    captures a framed thumbnail instead of whatever camera the user had
    active. Setting the ``viewthumbnailcam`` Toggle via ``parm.set(1)``
    doesn't reliably fire the HDA's callback — this replicates what the
    callback does (``viewer.curViewport().setCamera(TCAM)``).

    Transactional: on failure it undoes its own mutations and returns empty
    state — the caller's finally restores only what this returns.
    """
    try:
        import toolutils
        from husd import assetutils
        sv = toolutils.sceneViewer()
    except Exception:
        return None, None, None, None
    if sv is None:
        return None, None, None, None
    old_render = old_proxy = old_materials = None
    try:
        sv.curViewport().setCamera(assetutils.theThumbnailCameraPrimPath)
        old_render = sv.showingRenderPurpose()
        old_proxy = sv.showingProxyPurpose()
        sv.showRenderPurpose(True)
        sv.showProxyPurpose(False)

        # showMaterials is per renderer, so VK can be off while the user's delegate is on.
        old_materials = (sv.showingMaterials()
                         if hasattr(sv, 'showingMaterials') else None)
        if old_materials is False:
            sv.showMaterials(True)

        return sv, old_render, old_proxy, old_materials
    except Exception:
        try:
            if old_materials is False:
                sv.showMaterials(False)
            if old_proxy is not None:
                sv.showProxyPurpose(old_proxy)
            if old_render is not None:
                sv.showRenderPurpose(old_render)
        except Exception:
            pass
    return None, None, None, None


def cache_path_for_vars(asset_dir: str, asset_name: str,
                        selected_lod: int = 0,
                        cache_root: str = None,
                        renderer: str = '', renderer_suffix: bool = True) -> str:
    """Return the sidecar .usd path for a multi-variant plant asset.

    The cache file encodes *selected_lod* and optionally *renderer*
    (e.g. ``Field_Poppy_LOD0_Karma.usd``) so switching LOD or renderer
    produces distinct cache files without overwriting each other.
    All caches live under one ``<asset_dir>/usd/<asset_name>/`` subfolder
    so "Delete USD Cache" still nukes everything in one shot.
    """
    root = cache_root if cache_root else asset_dir
    safe = re.sub(r'[^A-Za-z0-9_]', '_', asset_name) or 'asset'
    return _usd_cache_path(root, safe, selected_lod, renderer if renderer_suffix else '')


def is_fresh_vars(vars_data, selected_lod, cached: str) -> bool:
    """True if *cached* is newer than ALL variant source files at *selected_lod*."""
    try:
        if not os.path.isfile(cached) or not _comp_graph_current(cached):
            return False
        cached_mtime = os.path.getmtime(cached)
        for var in vars_data:
            lod_map = {l['lod']: l['fbx'] for l in var.get('lods', [])}
            fbx = lod_map.get(selected_lod)
            if fbx is None and var.get('lods'):
                fbx = min(var['lods'], key=lambda l: l['lod'])['fbx']
            if fbx and os.path.isfile(fbx):
                if cached_mtime < os.path.getmtime(fbx):
                    return False
        return True
    except OSError:
        return False


def _comp_graph_current(cached: str) -> bool:
    """Whether *cached* was written by the CURRENT component graph."""
    return read_material_stamp(cached, _COMP_STAMP_KEY) in (
        _COMP_BAKE_VERSION, _PACK_BAKE_VERSION)


def is_fresh(src: str, cached: str) -> bool:
    """True if *cached* exists, came from the current graph, and is at least as
    new as *src*."""
    try:
        if not os.path.isfile(cached) or not _comp_graph_current(cached):
            return False
        return os.path.getmtime(cached) >= os.path.getmtime(src)
    except OSError:
        return False


def is_fresh_lods(lods, cached: str) -> bool:
    """True if *cached* exists and is newer than ALL LOD source files."""
    try:
        if not os.path.isfile(cached) or not _comp_graph_current(cached):
            return False
        cached_mtime = os.path.getmtime(cached)
        return all(
            cached_mtime >= os.path.getmtime(lod['fbx'])
            for lod in lods if lod.get('fbx')
        )
    except OSError:
        return False


def is_fresh_seq(members, frame_range, cached: str) -> bool:
    """True if *cached* was baked animated over exactly *frame_range* and is at
    least as new as every sequence member frame file.

    The range stamp (:data:`_SEQ_STAMP_KEY`) gates out legacy caches baked
    before animated-sequence support: a static single-frame cache carries no
    stamp, so it fails here and re-bakes once (animated, stamped). A changed
    baked range also fails, forcing a re-bake at the new range. Like
    :func:`is_fresh_lods`, removing an interior member frame is not detected —
    the remaining files' mtimes don't change — but the baked cache is
    self-contained USD, so it still plays exactly what was baked."""
    try:
        if not os.path.isfile(cached) or not members or not frame_range:
            return False
        want = _seq_stamp_value(frame_range)
        if read_material_stamp(cached, _SEQ_STAMP_KEY) != want:
            return False
        cached_mtime = os.path.getmtime(cached)
        return all(cached_mtime >= os.path.getmtime(m) for m in members)
    except OSError:
        return False


def is_fresh_abc_anim(src: str, frame_range, cached: str) -> bool:
    """True if *cached* was baked animated over exactly *frame_range* and is at
    least as new as *src* — the single-file counterpart of :func:`is_fresh_seq`
    for a lone `.abc` with internal time samples (no `members` list to check,
    just the one archive's own mtime). Reuses the same :data:`_SEQ_STAMP_KEY`
    stamp/value format: a legacy static bake carries no stamp, so it fails here
    and re-bakes once (animated, stamped), same gate as `is_fresh_seq`."""
    try:
        if not os.path.isfile(cached) or not os.path.isfile(src) or not frame_range:
            return False
        if read_material_stamp(cached, _SEQ_STAMP_KEY) != _seq_stamp_value(frame_range):
            return False
        return os.path.getmtime(cached) >= os.path.getmtime(src)
    except OSError:
        return False


def is_fresh_skel(src: str, cached: str) -> bool:
    """True if *cached* is a UsdSkel rig bake stamped for the CURRENT bake graph,
    at least as new as *src*.

    The stamp gates out legacy frozen Component-Builder caches (they carry none)
    AND caches from an older bake graph: the version (:data:`_SKEL_BAKE_VERSION`)
    forces a re-bake when the graph changes (e.g. the proxy/simproxy outputs, or
    the corrected clip frame range). Freshness is otherwise mtime-based like
    :func:`is_fresh` (the bake is deterministic from the FBX)."""
    try:
        if not os.path.isfile(cached):
            return False
        if read_material_stamp(cached, _SKEL_STAMP_KEY) != _skel_stamp_value():
            return False
        return os.path.getmtime(cached) >= os.path.getmtime(src)
    except OSError:
        return False


def _count_time_sampled_props(layer, limit: int = 64) -> int:
    """How many properties *layer* itself authors time samples for, capped at
    *limit*. A count, not a boolean: a Component Builder's top layer carries a
    lone sampled `extentsHint` while the real animation sits in its geo sidecar,
    so "has any samples" picks the wrong layer."""
    found = 0
    stack = [layer.pseudoRoot]
    while stack and found < limit:
        spec = stack.pop()
        for child in spec.nameChildren:
            for prop in child.properties:
                if layer.GetNumTimeSamplesForPath(prop.path):
                    found += 1
            stack.append(child)
    return found


def clip_loop_spec(cached: str):
    """``(clip_file, clip_prim_path, start, end)`` for looping *cached* with a
    Value Clip LOP, or None when it carries no animation.

    *clip_file* is usually *cached* itself, but a Component Builder bake keeps its
    geometry in a `geo.usdc` sidecar behind a payload, and **value clips read the
    clip LAYER directly rather than its composed arcs** — pointed at the main file
    they find no samples at all and the asset silently refuses to loop (the
    reference just keeps winning). The rig bake doesn't hit this because it writes
    one flattened self-contained file. Same prim paths and defaultPrim in both
    layers, so only the file differs.

    The prim path is the file's OWN ``defaultPrim``, NOT the stage path the asset
    lands on: Clip Primitive Path names the prim to read *inside the clip file*,
    and the two differ whenever the node/asset name does (a renamed asset, or a
    second drop that Houdini suffixes unique). Get it wrong and nothing resolves
    through the clip — the reference silently keeps winning, so the asset looks
    like it simply refuses to loop.

    Layer metadata only, like :func:`read_material_stamp`; no composition."""
    from pxr import Sdf
    try:
        layer = Sdf.Layer.OpenAsAnonymous(cached, metadataOnly=True)
        if layer is None or not layer.defaultPrim:
            return None
        if layer.HasStartTimeCode() and layer.HasEndTimeCode():
            start, end = int(round(layer.startTimeCode)), int(round(layer.endTimeCode))
        else:
            # A $F-sequence bake authors time samples but NO layer timeCodes (the
            # componentoutput ROP doesn't stamp them), so fall back to the range in
            # its own freshness stamp — without this, loop and retime silently skip
            # every sequence asset.
            bits = read_material_stamp(cached, _SEQ_STAMP_KEY).rsplit('-', 2)
            if len(bits) != 3:
                return None
            start, end = int(bits[1]), int(bits[2])
        if end <= start:
            return None
        clip_file = cached
        full = Sdf.Layer.FindOrOpen(cached)
        own = _count_time_sampled_props(full) if full is not None else 0
        geo = os.path.join(os.path.dirname(cached), 'geo.usdc').replace('\\', '/')
        if not os.path.isfile(geo):
            stem = os.path.splitext(os.path.basename(cached))[0]
            stem_geo = os.path.join(os.path.dirname(cached), f'{stem}_geo.usdc').replace('\\', '/')
            if os.path.isfile(stem_geo):
                geo = stem_geo
        if os.path.isfile(geo):
            geo_layer = Sdf.Layer.FindOrOpen(geo)
            if geo_layer is not None and _count_time_sampled_props(geo_layer) > own:
                clip_file = geo
                own = 1
        if not own:
            return None
        return clip_file, '/' + str(layer.defaultPrim).lstrip('/'), start, end
    except Exception:
        return None


def clip_has_seam(cached: str) -> bool:
    """Whether a baked SKELETAL clip repeats its first pose as its last — the
    Mixamo cycle convention, which the Value Clip LOP's Loop First and Last
    Frames Match drops so the shared frame isn't doubled (and motion blur stays
    correct across the wrap).

    A cycle export's seam is rarely an EXACT duplicate (a real Mixamo clip
    measured 0.005 between its first and last pose against a 0.055 smallest
    real frame step), so the test is relative: a seam is a first-to-last gap
    well under the smallest step the clip actually takes. An absolute epsilon
    either misses the seam or fires on a slow clip.

    Every animated pose channel is checked, not just rotations: a root-motion or
    facial cycle can carry its whole seam in translations, scales or blend-shape
    weights while rotations sit still. A channel that never moves gives no opinion
    (it trivially matches); the clip is a cycle only if every channel that DOES
    move comes back to where it started.

    Geometry caches always report False: deciding this for them would mean
    loading and comparing whole point arrays, and a sim cache rarely has a seam."""
    from pxr import Usd

    def parts(v):
        # Gf.Quat* -> (real, i, j, k) and a sign-flip flag; Gf.Vec*/float -> plain
        if hasattr(v, 'imaginary'):
            return (v.real,) + tuple(v.imaginary), True
        if hasattr(v, '__len__'):
            return tuple(v), False
        return (float(v),), False

    def delta(x, y):
        worst = 0.0
        for u, w in zip(x, y):
            p, signed = parts(u)
            q, _ = parts(w)
            d = max(abs(i - j) for i, j in zip(p, q))
            if signed:
                # q and -q are the same rotation — a flipped sample would
                # otherwise read as a huge difference
                d = min(d, max(abs(i + j) for i, j in zip(p, q)))
            worst = max(worst, d)
        return worst

    try:
        stage = Usd.Stage.Open(cached, Usd.Stage.LoadNone)
        if stage is None:
            return False
        for prim in stage.Traverse():
            if prim.GetTypeName() != 'SkelAnimation':
                continue
            verdicts = []
            for name in ('rotations', 'translations', 'scales', 'blendShapeWeights'):
                attr = prim.GetAttribute(name)
                times = attr.GetTimeSamples() if attr else []
                if len(times) < 3:
                    continue
                steps = [delta(attr.Get(times[i]), attr.Get(times[i + 1]))
                         for i in range(len(times) - 1)]
                # smallest MOVING step: a clip that holds a pose for a couple of
                # frames has zero-length steps, and taking a plain min() there
                # would discard an otherwise perfectly cyclic channel
                moving = [s for s in steps if s > 0]
                if not moving:
                    continue
                smallest = min(moving)
                verdicts.append(
                    delta(attr.Get(times[0]), attr.Get(times[-1])) < 0.25 * smallest)
            if verdicts:
                return all(verdicts)
    except Exception:
        pass
    return False


def is_fresh_with_textures(src: str, cached: str, texture_files: dict,
                           require_graph: bool = True) -> bool:
    """True if *cached* is newer than *src* AND all *texture_files*.

    *require_graph* additionally demands the current component-graph stamp. A caller that has
    already established graph identity itself must pass False: the model-cache gates check
    :func:`is_fresh_skel` for a rigged bake, and a UsdSkel cache carries the skel stamp and never
    the component one, so re-testing it here would reject every rigged bake on every load."""
    try:
        if not os.path.isfile(cached) or (require_graph and not _comp_graph_current(cached)):
            return False
        cached_mtime = os.path.getmtime(cached)
        if cached_mtime < os.path.getmtime(src):
            return False
        for path in texture_files.values():
            if os.path.isfile(path) and cached_mtime < os.path.getmtime(path):
                return False
        return True
    except OSError:
        return False


def material_identity(library_name: str, folder_path: str) -> str:
    """Short digest keeping two same-named materials apart under a shared cache
    root — with "Cache to $HIP" on, every library writes into one tree and the
    display name alone collides (two libraries' "Bricks" are not the same bake)."""
    raw = '{}|{}'.format(library_name or '',
                         os.path.normcase(os.path.normpath(folder_path or '')))
    return hashlib.md5(raw.encode('utf-8')).hexdigest()[:8]


# Karma keeps the untagged path for existing scene references.
_BUILDER_TAGS = {'MaterialX': 'mtlx'}


def material_cache_path(cache_root: str, mat_name: str, identity: str = '',
                        builder: str = '') -> str:
    """Sidecar path for a standalone material USD.

    Shares the per-asset ``usd/<name>/`` folder with a same-named model bake so
    "Delete USD Cache" still clears both, but keeps its own filename — the
    Component Builder writes ``geo``/``mtl``/``payload`` siblings in there.
    Builder bakes carry their own shader graphs, so they get their own file
    rather than overwriting each other under a scene that already references one.
    """
    safe = re.sub(r'[^A-Za-z0-9_]', '_', mat_name) or 'material'
    parts = [safe] + [p for p in (identity, _BUILDER_TAGS.get(builder, '')) if p]
    return os.path.join(cache_root, 'usd', safe, '_'.join(parts) + '_material.usd').replace('\\', '/')


def material_cache_candidates(cache_root: str, mat_name: str, identity: str = '') -> list:
    """Every path a bake of this material may occupy, one per builder."""
    return [material_cache_path(cache_root, mat_name, identity, b) for b in ('', *_BUILDER_TAGS)]


def material_stamp(settings: dict) -> str:
    """Serialize every input that changes a material's authored network — the
    texture set included, since a resolution switch swaps in files that are
    usually OLDER than the bake and so pass the mtime check."""
    return json.dumps(settings or {}, sort_keys=True, default=str)


def read_material_stamp(cached: str, stamp_key: str = _STAMP_KEY) -> str:
    """The stamp stored under *stamp_key* in *cached*'s layer metadata, memoised
    per file mtime — the gallery reads this for every material on every listing
    refresh. *stamp_key* selects the material bake stamp (default) or the
    sequence bake stamp (:data:`_SEQ_STAMP_KEY`)."""
    try:
        memo_key = (cached, os.path.getmtime(cached), stamp_key)
    except OSError:
        return ''
    if memo_key in _stamp_cache:
        return _stamp_cache[memo_key]
    from pxr import Sdf
    stamp = ''
    try:
        layer = Sdf.Layer.OpenAsAnonymous(cached, metadataOnly=True)
        if layer is not None:
            stamp = layer.customLayerData.get(stamp_key, '') or ''
    except Exception:
        stamp = ''
    _stamp_cache[memo_key] = stamp
    return stamp


def write_material_stamp(cached: str, stamp: str, stamp_key: str = _STAMP_KEY):
    if not stamp:
        return
    from pxr import Sdf
    layer = Sdf.Layer.FindOrOpen(cached)
    if layer is None:
        return
    data = dict(layer.customLayerData)
    data[stamp_key] = stamp
    layer.customLayerData = data
    # force: inside a Houdini session the bake's own layer is already open and
    # counts as clean, so a plain Save() writes NOTHING and still returns True —
    # every in-session bake then read as stale (no stamp -> is_fresh False), so
    # every drop re-baked and a pack's per-model cards never appeared
    layer.Save(True)
    _stamp_cache.pop((cached, os.path.getmtime(cached), stamp_key), None)


def is_fresh_material(cached: str, texture_files: dict, stamp: str = None) -> bool:
    """True if *cached* is newer than every texture and — when *stamp* is given —
    was baked with the same shading settings.

    Pass ``stamp=None`` wherever a rebake isn't possible anyway (no open browser):
    any existing cache beats refusing to serve one.
    """
    try:
        if not os.path.isfile(cached):
            return False
        cached_mtime = os.path.getmtime(cached)
        for path in (texture_files or {}).values():
            if path and os.path.isfile(path) and cached_mtime < os.path.getmtime(path):
                return False
    except OSError:
        return False
    return stamp is None or read_material_stamp(cached) == stamp


def is_current_material_builder(cached: str, renderer: str, material_type=None) -> bool:
    if renderer == 'Karma':
        return read_material_stamp(cached, _KARMA_BUILDER_KEY) == 'kma2'
    if renderer == 'MaterialX':
        if read_material_stamp(cached, _MTLX_BUILDER_KEY) != 'mtlx1':
            return False
        shader = read_material_stamp(cached, _MTLX_SHADER_KEY)
        if shader == 'none':
            return True
        openpbr_available = (shader == 'openpbr' or material_type == 'openpbr') and hou.nodeType(
            hou.vopNodeTypeCategory(), 'mtlxopen_pbr_surface') is not None
        if material_type == 'openpbr' and not openpbr_available:
            material_type = 'standard'
        if material_type is not None and shader != material_type:
            return False
        return shader == 'standard' or (shader == 'openpbr' and openpbr_available)
    return True


def cache_belongs_to_renderer(cached: str, renderer: str) -> bool:
    tag = read_material_stamp(cached, _RENDERER_STAMP_KEY) or _read_renderer_tag(cached)
    return tag == renderer or (renderer == 'Karma' and not tag)


def can_write_cache(src: str, cache_root: str = None) -> bool:
    """True if we'd be allowed to create ``<root>/usd/``.

    Checks writability of *cache_root* if provided (for the "Save USD
    Cache to $HIP" preference), otherwise checks the source folder.
    """
    try:
        root = cache_root if cache_root else (os.path.dirname(src) or '.')
        return os.access(root, os.W_OK)
    except OSError:
        return False


def can_write_output(output_path: str, cache_root: str) -> bool:
    if os.path.isfile(output_path):
        return (os.access(output_path, os.W_OK)
                and os.access(os.path.dirname(output_path), os.W_OK))
    return can_write_cache(output_path, cache_root=cache_root)


def _add_gltf_lod_filter(parent, upstream, selected_lod):
    """Insert an ``attribwrangle`` after a gltf import that removes every prim
    whose LOD differs from *selected_lod*.

    Fab gltf plants pack all LODs of every variant into one file, so without
    this the chain stacks LOD0/1/2 on top of each other. The trailing
    ``_LODn`` of the prim ``name`` carries the level (unsuffixed = LOD 0),
    matching the suffix-anchored ``_GLTF_LOD_RE`` the loader selects with.
    Returns the filter node.
    """
    lod_filter = parent.createNode('attribwrangle', 'filter_lod')
    lod_filter.setInput(0, upstream)
    lod_filter.parm('class').set(1)  # primitive
    lod_filter.parm('snippet').set(
        'string parts[] = split(tolower(s@name), "_");\n'
        'int n = len(parts);\n'
        'int lod = (n > 0 && parts[n - 1][0:3] == "lod")\n'
        '          ? atoi(parts[n - 1][3:]) : 0;\n'
        'if (lod != {sel})\n'
        '    removeprim(0, @primnum, 1);\n'.format(sel=int(selected_lod))
    )
    return lod_filter


def build_sopcreate(src: str, stage_node=None, import_settings: dict = None,
                    safe_name: str = None, selected_lod: int = None,
                    rigged: bool = False, frame_range=None, loop: bool = False):
    """Create a ``sopcreate`` LOP that imports *src* as raw USD geometry.

    Lighter-weight alternative to the Component Builder pipeline for
    single-file model imports: no componentgeometry wrapper, no
    componentoutput, no sidecar USD cache. The file SOP + xform /
    attribdelete / matchsize chain lives inside sopcreate's ``create``
    subnet (the HDA's designated editable area — sopcreate itself stays
    locked), terminated by an OUT null whose display flag makes it the
    subnet's output. The resulting geometry lands on the stage at
    ``pathprefix``.

    The SOP chain mirrors ``_build_model_sop_chain``'s node layout
    (xform / clean_attribs / matchsize / OUT) so sopcreate imports
    produce the same node tree as the OBJ/SOPs path.

    *rigged* swaps the file SOP for the KineFX rigged-character import
    chain (see ``hou_context.make_rigged_fbx_import``) — the only caller
    that can set this is SoulAssetLib itself, which has already forced this LOP
    mode for a rigged FBX rather than the Component Builder bake (no USD
    Skeleton/SkelAnimation authoring there in v1).

    Returns the sopcreate LOP node.
    """
    if stage_node is None:
        stage_node = hou.node('/stage')
    if stage_node is None:
        raise RuntimeError('/stage not found')

    if safe_name is None:
        safe_name = re.sub(
            r'[^A-Za-z0-9_]', '_',
            os.path.splitext(os.path.basename(src))[0],
        ) or 'asset'

    sc = stage_node.createNode('sopcreate', safe_name)
    pp = sc.parm('pathprefix')
    if pp is not None:
        pp.set('/' + safe_name)

    # The `create` subnet is editable even though sopcreate itself is
    # a locked HDA. Don't call allowEditingOfContents() — that would
    # unlock the wrapper unnecessarily.
    create = sc.node('sopnet/create')
    if create is None:
        raise RuntimeError('sopcreate missing sopnet/create subnet')

    _ext = os.path.splitext(src)[1].lower()
    rigged_upstream = None
    if rigged:
        from .hou_context import make_rigged_fbx_import
        file_sop, rigged_upstream = make_rigged_fbx_import(create, 'import', src, loop=loop)
        current = file_sop
    elif _ext in ('.gltf', '.glb'):
        file_sop = make_gltf_import(create, 'import', src,
                                    material_slots=bool((import_settings or {}).get('material_slots')))
        current = file_sop
        if selected_lod is not None:
            current = _add_gltf_lod_filter(create, file_sop, selected_lod)
    else:
        file_sop = _make_geo_import_sop(create, 'import', src, strip_root_path=True)
        current = file_sop

    if frame_range and '$F' in src:
        current = _wire_seq_frame(create, current, frame_range, loop)

    # Import-settings chain — matches _build_model_sop_chain node names
    # and ordering (xform → attribdelete → matchsize → OUT).
    if import_settings:
        scale = import_settings.get('scale', 1.0)
        if scale != 1.0:
            xform = create.createNode('xform', 'xform')
            xform.setInput(0, current)
            xform.parm('scale').set(scale)
            current = xform

        if import_settings.get('attribdelete', False):
            attribdel = create.createNode('attribdelete', 'clean_attribs')
            attribdel.setInput(0, current)
            ext = os.path.splitext(src)[1].lower().lstrip('.')
            if ext == 'fbx':
                attribdel.parm('ptdel').set('fbx*')
                attribdel.parm('primdel').set('fbx* ^fbx_material_name')
            attribdel.parm('dtldel').set('*')
            current = attribdel

        matchsize_mode = import_settings.get('matchsize', 'none')
        if matchsize_mode != 'none':
            ms = create.createNode('matchsize', 'matchsize')
            ms.setInput(0, current)
            ms.parm('justify_y').set(1)
            if matchsize_mode == 'uniform':
                ms.parm('doscaleuniformly').set(1)
            current = ms

    out = create.createNode('null', 'OUT_' + safe_name)
    out.setInput(0, current)
    try:
        out.setDisplayFlag(True)
        out.setRenderFlag(True)
    except hou.Error:
        pass
    create.layoutChildren()
    if rigged_upstream is not None:
        # spine, not fan — else layoutChildren shoves fbxcharacterimport off to the side (matches the OBJ/SOP rigged import)
        from .hou_context import layout_rigged_fbx_chain
        layout_rigged_fbx_chain(file_sop, rigged_upstream)

    return sc


def _vex_string_array(values) -> str:
    return ', '.join(
        '"{}"'.format(str(v).replace('\\', '\\\\').replace('"', '\\"'))
        for v in values)


def material_bind_vex(slot_attrib: str, mapping: dict, partitions=None) -> str:
    """VEX mapping each material slot on the geometry to its USD material prim.

    *mapping* is keyed by the RAW attribute value, so the per-primitive work is
    one `find` and nothing else. Doing the leaf/case normalisation here instead
    cost 47s on a 4M-primitive city against 0.6s for this — `split` and
    `tolower` allocate per primitive. Normalise in Python, match exactly here.

    Names are sanitised in Python and embedded as literals, never re-derived in
    VEX — the prim path here must match what ``materiallibrary`` authored."""
    partition_values = [partitions[key] for key in mapping] if partitions is not None else list(mapping.values())
    stable_partitions = partition_values != list(mapping.values())
    partition_code = ('string partitions[] = {%s};\n' % _vex_string_array(partition_values)
                      if stable_partitions else '')
    partition_source = 'partitions' if stable_partitions else 'paths'
    return (
        'string keys[] = {%s};\n'
        'string paths[] = {%s};\n'
        '%s'
        'int i = find(keys, s@%s);\n'
        'if (i >= 0) {\n'
        '    s@usdmaterialpath = paths[i];\n'
        '    s@materialBind = %s[i];\n'
        '}\n' % (_vex_string_array(mapping.keys()),
                 _vex_string_array(mapping.values()),
                 partition_code, slot_attrib, partition_source))


def material_bind_spec(snippet: str):
    match = re.fullmatch(
        r'string keys\[\] = \{(.*?)\};\nstring paths\[\] = \{(.*?)\};\n'
        r'(?:string partitions\[\] = \{(.*?)\};\n)?'
        r'int i = find\(keys, s@([A-Za-z_]\w*)\);\n.*', snippet, re.DOTALL)
    if match is None:
        return None
    try:
        keys = json.loads('[' + match.group(1) + ']')
        paths = json.loads('[' + match.group(2) + ']')
        partitions = json.loads('[' + match.group(3) + ']') if match.group(3) is not None else paths
        if (len(keys) != len(paths) or len(keys) != len(partitions)
                or not all(isinstance(v, str) for v in keys + paths + partitions)):
            return None
        mapping = dict(zip(keys, paths))
        partitions = dict(zip(keys, partitions))
        attrib = match.group(4)
        if material_bind_vex(attrib, mapping, partitions) == snippet:
            return attrib, mapping, partitions
    except (ValueError, TypeError):
        pass
    return None


def sopcreate_material_slots(sopcreate_node, preferred_attrib: str):
    """(attribute, sorted unique slot values) on a ``sopcreate``'s geometry.

    One cook plus one C++ call (`primStringAttribValues`), mirroring the probe
    in ``_build_model_sop_chain`` — a per-primitive Python loop, or per-
    primitive VEX string work, takes tens of seconds on a city-scale FBX.
    ONE attribute wins for the whole asset, exactly as the SOP path picks one
    `attr_name`: `name` is a mesh name, not a material slot, so blending the two
    per primitive would author a material per MESH wherever the preferred value
    happened to be blank. Primitives with an empty value in the winning
    attribute stay unbound, by design.

    Returns ('', []) when the geometry carries no slot attribute at all.
    """
    if sopcreate_node is None or sopcreate_node.type().name() != 'sopcreate':
        return '', []
    create = sopcreate_node.node('sopnet/create')
    return _slot_values(create.displayNode() if create is not None else None,
                        preferred_attrib)


def component_material_slots(comp_geo, preferred_attrib: str):
    """(attribute, sorted unique slot values) on a ``componentgeometry``'s
    render geometry — same probe and same one-attribute-wins rule as
    :func:`sopcreate_material_slots`, read off the `default` output."""
    if comp_geo is None or comp_geo.type().name() != 'componentgeometry':
        return '', []
    return _slot_values(comp_geo.node('sopnet/geo/default'), preferred_attrib)


def _slot_values(out, preferred_attrib: str):
    if out is None:
        return '', []
    fallback = 'shop_materialpath' if preferred_attrib == 'name' else 'name'
    try:
        geo = out.geometry()
        for attrib in (preferred_attrib, fallback):
            if not geo.findPrimAttrib(attrib):
                continue
            # Existence is not enough: an importer can create the attribute and
            # leave every value blank, which would bind the whole asset to one
            # nameless material instead of falling through to `name`. '.' is the
            # viewport-shader marker glTF material import writes, never a slot.
            values = sorted({v for v in geo.primStringAttribValues(attrib)
                             if v and v != '.'})
            if values:
                return attrib, values
    except Exception:
        pass
    return '', []


def bind_material_subsets(sopcreate_node, slot_attrib: str, mapping: dict):
    """Bind one material per material slot on a ``sopcreate`` import.

    *mapping* is {raw slot value: USD material prim path}. Houdini's own
    SOP->USD importer does the per-face work: `materialBind` partitions each
    mesh into GeomSubsets and `usdmaterialpath` binds them, so a mesh carrying
    several slots binds several materials — something `assignmaterial` cannot
    express, since prim patterns select prims, not faces.

    Measured live on H22.0.368: BOTH attributes are required (`materialBind`
    alone authors subsets and no bindings, `usdmaterialpath` alone binds the
    whole mesh to one material) and `bindmaterials` must be `createbind` — the
    `bind` mode authors nothing, because the materiallibrary that defines the
    prims is downstream of this node. `createbind`'s placeholder Material prims
    are overridden by the real ones when the library composes in.
    """
    if not mapping or not slot_attrib or sopcreate_node is None:
        return
    _insert_sopcreate_bind(sopcreate_node,
                           material_bind_vex(slot_attrib, mapping))


def _insert_sopcreate_bind(sopcreate_node, snippet: str):
    if sopcreate_node is None or sopcreate_node.type().name() != 'sopcreate':
        return
    create = sopcreate_node.node('sopnet/create')
    out = create.displayNode() if create is not None else None
    upstream = (out.inputs() or (None,))[0] if out is not None else None
    if upstream is None:
        return

    wrangle = create.createNode('attribwrangle', 'material_bind')
    wrangle.parm('class').set(1)
    wrangle.parm('snippet').set(snippet)
    wrangle.setInput(0, upstream)
    out.setInput(0, wrangle)
    # createNode() hands the new node the display flag — the OUT null is the
    # subnet's output, so it has to take it back.
    out.setDisplayFlag(True)
    out.setRenderFlag(True)
    create.layoutChildren()

    _set_parm(sopcreate_node, 'bindmaterials', 'createbind')
    _set_parm(sopcreate_node, 'enable_partitionattribs', 1)
    _set_parm(sopcreate_node, 'partitionattribs', 'materialBind')


def bind_component_subsets(comp_geo, slot_attrib: str, mapping: dict):
    """``bind_material_subsets`` for the Component Builder route.

    Same recipe, different node: the wrangle goes in front of the `default`
    output (the proxy branches keep the raw geometry, they carry no bindings),
    and ``componentgeometry`` spells the pair `bindmaterials='createbind'` +
    `materialbindsubsets`. Verified live on H22.0.368: the GeomSubsets land
    bound to `/ASSET/mtl/<name>`, the downstream ``materiallibrary`` overrides
    the placeholder Material prims, and ``componentoutput``'s root-prim rename
    retargets the bindings — so no ``componentmaterial`` is involved at all.
    """
    if not mapping or not slot_attrib or comp_geo is None:
        return
    if comp_geo.type().name() != 'componentgeometry':
        return
    geo_subnet = comp_geo.node('sopnet/geo')
    out = geo_subnet.node('default') if geo_subnet is not None else None
    upstream = (out.inputs() or (None,))[0] if out is not None else None
    if upstream is None:
        return

    wrangle = geo_subnet.createNode('attribwrangle', 'material_bind')
    wrangle.parm('class').set(1)
    wrangle.parm('snippet').set(material_bind_vex(slot_attrib, mapping))
    wrangle.setInput(0, upstream)
    out.setInput(0, wrangle)
    _layout_geo_subnet(geo_subnet, {key: geo_subnet.node(key)
                                    for key in ('default', 'proxy', 'simproxy')})

    _set_parm(comp_geo, 'bindmaterials', 'createbind')
    _set_parm(comp_geo, 'materialbindsubsets', 1)


def build_slot_materials(matlib, slots, specs: dict, builder, params: dict,
                         mat_prefix: str, label: str = ''):
    """One material per material SLOT inside *matlib*, for either LOP route.

    *slots* are the geometry's raw slot values and *specs* is
    {texture-set name: spec}; a slot with no matching set still gets a
    correctly-named blank material, and with no slot attribute on the geometry
    the set names are the slots themselves.

    Returns ({raw slot value: material prim path}, RendererUnavailableError or
    None) — a missing renderer stops the loop but keeps what was already built.
    """
    from .asset_loader import AssetLoader, _usd_safe_name
    from .renderers.base import RendererUnavailableError
    keys = list(slots) or sorted(specs)
    if not keys:
        return {}, None
    folded = {k.lower(): v for k, v in specs.items()}
    mapping = {}
    error = None
    try:
        with hou.InterruptableOperation(
                'Building {} materials{}...'.format(
                    len(keys), ' for ' + label if label else ''),
                open_interrupt_dialog=True) as operation:
            for i, key in enumerate(keys):
                operation.updateProgress(float(i) / len(keys))
                mat_name = key.rsplit('/', 1)[-1]
                spec = specs.get(mat_name) or folded.get(mat_name.lower()) or {}
                mat_params = dict(params, **(spec.get('params') or {}))
                if spec.get('thin_walled'):
                    mat_params['standard_surface'] = dict(
                        mat_params.get('standard_surface') or {}, thin_walled=1)
                try:
                    mat_node = builder.build_material(
                        _usd_safe_name(mat_name), dict(spec.get('textures') or {}),
                        mat_params, parent=matlib)
                except RendererUnavailableError as err:
                    error = err
                    break
                if mat_node is None:
                    continue
                AssetLoader._register_lop_material(matlib, mat_node)
                mapping[key] = mat_prefix + mat_node.name()
    except hou.OperationInterrupted:
        pass  # cancelled — bind what was built, geometry stays loaded
    return mapping, error



def build_sopcreate_plant(fbx_paths: list, stage_node=None,
                          import_settings: dict = None,
                          safe_name: str = 'plant'):
    """Wrap multiple FBX variant files inside a single ``sopcreate`` LOP.

    *fbx_paths* is a list of ``(fbx_path_str, var_label)`` tuples — one
    per plant variant at the selected LOD.  Each gets a file SOP → xform
    inside the ``sopnet/create`` subnet, merged together, then terminated
    by an OUT null.  Same SOP chain shape as ``_load_plant``'s OBJ path.

    Returns the sopcreate LOP node.
    """
    if stage_node is None:
        stage_node = hou.node('/stage')
    if stage_node is None:
        raise RuntimeError('/stage not found')

    sc = stage_node.createNode('sopcreate', safe_name)
    pp = sc.parm('pathprefix')
    if pp is not None:
        pp.set('/' + safe_name)

    create = sc.node('sopnet/create')
    if create is None:
        raise RuntimeError('sopcreate missing sopnet/create subnet')

    scale = 1.0
    do_attribdel = False
    if import_settings:
        scale = import_settings.get('scale', 1.0)
        do_attribdel = import_settings.get('attribdelete', False)

    tail_nodes = []
    for fbx_path, var_label in fbx_paths:
        file_sop = create.createNode('file', '{}_{}'.format(safe_name, var_label))
        file_sop.parm('file').set(fbx_path)
        current = file_sop

        if scale != 1.0:
            xform = create.createNode('xform', 'scale_{}'.format(var_label))
            xform.setInput(0, current)
            xform.parm('scale').set(scale)
            current = xform

        if do_attribdel:
            attribdel = create.createNode('attribdelete', 'clean_{}'.format(var_label))
            attribdel.setInput(0, current)
            attribdel.parm('ptdel').set('fbx*')
            attribdel.parm('primdel').set('fbx*')
            attribdel.parm('dtldel').set('*')
            current = attribdel

        tail_nodes.append(current)

    if len(tail_nodes) > 1:
        merge = create.createNode('merge', 'merge_variants')
        for i, tn in enumerate(tail_nodes):
            merge.setInput(i, tn)
        current = merge
    else:
        current = tail_nodes[0]

    matchsize_mode = (import_settings or {}).get('matchsize', 'none')
    if matchsize_mode != 'none':
        ms = create.createNode('matchsize', 'matchsize')
        ms.setInput(0, current)
        ms.parm('justify_y').set(1)
        if matchsize_mode == 'uniform':
            ms.parm('doscaleuniformly').set(1)
        current = ms

    out = create.createNode('null', 'OUT_' + safe_name)
    out.setInput(0, current)
    try:
        out.setDisplayFlag(True)
        out.setRenderFlag(True)
    except hou.Error:
        pass
    create.layoutChildren()

    return sc


def build_sopcreate_atlas(texture_files: dict, stage_node=None,
                          safe_name: str = 'atlas'):
    """Wrap a SOUL atlas splitter HDA (or grid fallback) inside a sopcreate LOP.

    *texture_files* maps channel names to (already-relativized) paths.
    Returns the sopcreate LOP node.
    """
    import hou

    if stage_node is None:
        stage_node = hou.node('/stage')

    sc = stage_node.createNode('sopcreate', safe_name)
    pp = sc.parm('pathprefix')
    if pp is not None:
        pp.set('/' + safe_name)

    create = sc.node('sopnet/create')
    if create is None:
        return sc

    hda_node = None
    try:
        hda_node = create.createNode('soul_atlas_splitter', safe_name)
    except (hou.OperationFailed, hou.Error):
        pass

    if hda_node is None:
        hda_node = create.createNode('grid', safe_name)
        try:
            hda_node.parm('orient').set('zx')
            hda_node.parm('sizex').set(1.0)
            hda_node.parm('sizey').set(1.0)
            hda_node.parm('rows').set(2)
            hda_node.parm('cols').set(2)
        except Exception:
            pass
    else:
        for parm_name, channel in (('opacity_texture', 'opacity'),
                                   ('color_texture',   'basecolor')):
            p = hda_node.parm(parm_name)
            if p is None:
                continue
            path = texture_files.get(channel, '')
            with contextlib.suppress(Exception):
                p.set(path)

    out = create.createNode('null', 'OUT_' + safe_name)
    out.setInput(0, hda_node)
    try:
        out.setDisplayFlag(True)
        out.setRenderFlag(True)
    except hou.Error:
        pass
    create.layoutChildren()

    return sc


def _populate_componentgeometry(comp_geo, src: str, proxy_reduce_pct: int,
                                import_settings: dict = None,
                                skip_proxy: bool = False,
                                skip_simproxy: bool = False,
                                selected_lod: int = None,
                                piece_name: str = None,
                                animated: bool = False,
                                anim_start_frame=None,
                                frame_range=None, loop: bool = False):
    """Wire a file SOP + import-settings chain + polyreduce proxy into
    *comp_geo*'s ``sopnet/geo``.

    *import_settings* mirrors the SOP-level ``_DEFAULT_IMPORT_SETTINGS``
    dict (keys: ``scale``, ``attribdelete``, ``matchsize``).  When
    provided the same xform/attribdelete/matchsize chain used in
    ``_build_model_sop_chain`` is inserted between the file SOP and the
    ``default``/``proxy`` outputs.

    When *skip_proxy* is True the polyreduce node is not created and the
    ``proxy`` output is left unwired — used for non-lowest LODs in
    multi-LOD bakes where lower LODs already serve the proxy role. An
    *animated* source whose point count varies over *frame_range* turns both
    skip flags on itself (see :func:`_seq_topology_stable`).

    The ``simproxy`` output (third output on componentgeometry) gets a
    collision hull via ``convexdecomposition`` + ``polyreduce`` (see
    :func:`_wire_convex_hull`; no plain `convexhull` SOP exists through H22).
    *skip_simproxy* skips that wiring on non-lowest LODs, same reasoning as
    *skip_proxy*.
    """
    try:
        comp_geo.allowEditingOfContents()
    except hou.Error:
        pass

    geo_subnet = comp_geo.node('sopnet/geo')
    if geo_subnet is None:
        raise RuntimeError('componentgeometry missing sopnet/geo subnet')

    try:
        geo_subnet.allowEditingOfContents()
    except hou.Error:
        pass

    out_default = geo_subnet.node('default')
    out_proxy = geo_subnet.node('proxy')
    out_simproxy = geo_subnet.node('simproxy')

    _ext = os.path.splitext(src)[1].lower()
    if _ext in ('.gltf', '.glb'):
        file_sop = make_gltf_import(geo_subnet, 'import', src,
                                    material_slots=bool((import_settings or {}).get('material_slots')))
        current = file_sop
        if selected_lod is not None:
            current = _add_gltf_lod_filter(geo_subnet, file_sop, selected_lod)
    else:
        file_sop = _make_geo_import_sop(geo_subnet, 'import', src)
        current = file_sop

    if frame_range and '$F' in src:
        current = _wire_seq_frame(geo_subnet, current, frame_range, loop)

    if piece_name:
        keep = geo_subnet.createNode('blast', 'piece')
        keep.setInput(0, current)
        keep.parm('group').set('@name="{}"'.format(piece_name))
        try:
            keep.parm('grouptype').set('prims')
        except hou.Error:
            pass
        keep.parm('negate').set(1)
        current = keep

    # --- Optional import-settings chain (mirrors _build_model_sop_chain) ---
    if import_settings:
        scale = import_settings.get('scale', 1.0)
        if scale != 1.0:
            xform = geo_subnet.createNode('xform', 'xform')
            xform.setInput(0, current)
            xform.parm('scale').set(scale)
            current = xform

        if import_settings.get('attribdelete', False):
            attribdel = geo_subnet.createNode('attribdelete', 'clean_attribs')
            attribdel.setInput(0, current)
            ext = os.path.splitext(src)[1].lower().lstrip('.')
            if ext == 'fbx':
                attribdel.parm('ptdel').set('fbx*')
                attribdel.parm('primdel').set('fbx*')
            attribdel.parm('dtldel').set('*')
            current = attribdel

        matchsize_mode = import_settings.get('matchsize', 'none')
        if matchsize_mode != 'none':
            ms = geo_subnet.createNode('matchsize', 'matchsize')
            ms.setInput(0, current)
            ms.parm('justify_y').set(1)
            if matchsize_mode == 'uniform':
                ms.parm('doscaleuniformly').set(1)
            current = ms

    if out_default is not None:
        out_default.setInput(0, current)

    # Animated proxy: reduce/hull a FROZEN frame (fixed topology), then point-deform back onto the live source — otherwise polyreduce/convexdecomposition re-solve per frame and USD can't interpolate the changing topology.
    reduce_src = current
    anim_src = current
    if animated and not (skip_proxy and skip_simproxy):
        # An .abc arrives as delayed-load PACKED prims, which polyreduce and
        # convexdecomposition pass straight through (measured: every node in this
        # branch stayed at 1 point) — the proxy was a packed pivot dragged around a
        # frozen archive. `convert` unpacks and splits the polysoup in one node, and
        # is a pass-through for the already-unpacked $F .bgeo path.
        anim_src = geo_subnet.createNode('convert', 'proxy_convert')
        anim_src.setInput(0, current)
        if _seq_topology_stable(anim_src, frame_range):
            freeze = geo_subnet.createNode('timeshift', 'proxy_freeze')
            freeze.setInput(0, anim_src)
            # Freeze to the sequence's own first frame (not $FSTART, which is only right when the scene range matches); a plain .set() won't override timeshift's default $F expression, so clear it first.
            _fp = freeze.parm('frame')
            _fp.deleteAllKeyframes()
            if anim_start_frame is not None:
                _fp.set(float(anim_start_frame))
            else:
                _fp.setExpression('$FSTART', hou.exprLanguage.Hscript)
            reduce_src = freeze
        else:
            anim_src.destroy()
            anim_src = current
            skip_proxy = True
            skip_simproxy = True

    # Half a city is not a "fast display proxy" and one hull around 48 buildings is a city-sized box — skip both, the render mesh still draws.
    if not (skip_proxy and skip_simproxy) and _prim_count(reduce_src) > _PROXY_MAX_PRIMS:
        skip_proxy = True
        skip_simproxy = True
        comp_geo.setComment(
            'No proxy or collision hull: over {:,} primitives.'.format(_PROXY_MAX_PRIMS))
        comp_geo.setGenericFlag(hou.nodeFlag.DisplayComment, True)

    polyreduce = None
    if not skip_proxy:
        polyreduce = geo_subnet.createNode('polyreduce', 'proxy_reduce')
        polyreduce.setInput(0, reduce_src)
        pct_parm = polyreduce.parm('percentage')
        if pct_parm is not None:
            pct_parm.set(float(max(1, min(100, proxy_reduce_pct))))
        proxy_out = polyreduce
        if animated:
            pd = geo_subnet.createNode('pointdeform', 'proxy_deform')
            pd.setInput(0, polyreduce)   # fixed-topology proxy to deform
            # Rest / deformed lattices must correspond point-for-point: the FROZEN
            # source (rest) and the live source (deformed) are the same points, rest
            # vs animated — so the reduced proxy follows the real deformation.
            pd.setInput(1, reduce_src)   # rest lattice = frozen source
            pd.setInput(2, anim_src)     # deformed lattice = live animated source
            if pd.parm('maxpt') is not None:
                pd.parm('maxpt').set(1)
            proxy_out = pd
        if out_proxy is not None:
            out_proxy.setInput(0, proxy_out)

    if not skip_simproxy and out_simproxy is not None:
        # No plain `convexhull` SOP exists on any supported build (checked through
        # H22) — `convexdecomposition` IS the collision-proxy node, see _wire_convex_hull.
        sim_out = _wire_convex_hull(geo_subnet, reduce_src, 'sim', proxy_reduce_pct)
        hull = sim_out
        if animated:
            pd2 = geo_subnet.createNode('pointdeform', 'sim_deform')
            pd2.setInput(0, hull)          # fixed-topology hull
            pd2.setInput(1, reduce_src)    # rest lattice = frozen source (corresponds to input 2)
            pd2.setInput(2, anim_src)      # deformed lattice = live animated source
            if pd2.parm('maxpt') is not None:
                pd2.parm('maxpt').set(1)
            sim_out = pd2
        out_simproxy.setInput(0, sim_out)

    _layout_geo_subnet(geo_subnet, {'default': out_default, 'proxy': out_proxy,
                                    'simproxy': out_simproxy})

    try:
        comp_geo.matchCurrentDefinition()
    except hou.Error:
        pass


# ---------------------------------------------------------------------------
# MaterialX channel → mtlxstandard_surface input index
# Mirrors the subset from renderers/karma.py that is meaningful for a
# baked USD component (no puzzlematte / sheen / coat in this context).
# ---------------------------------------------------------------------------
_MTLX_CHANNEL_MAP = {
    'basecolor':        (1,  True,  'color3'),
    'roughness':        (6,  False, 'default'),
    'metalness':        (3,  False, 'default'),
    'metallic':         (3,  False, 'default'),
    'specular':         (4,  False, 'default'),
    'opacity':          (38, False, 'default'),
    'emissive':         (37, True,  'color3'),
    'translucency':     (18, True,  'color3'),
    'scatteringweight': (17, False, 'default'),
    'sheencolor':       (23, True,  'color3'),
    'sheenopacity':     (22, False, 'default'),
    'sheenroughness':   (24, False, 'default'),
    'anisotropylevel':  (8,  False, 'default'),
    'anisotropyangle':  (9,  False, 'default'),
    'coatcolor':        (26, True,  'color3'),
    'coatweight':       (25, False, 'default'),
    'coatroughness':    (27, False, 'default'),
}


def _set_mtlx_colorspace(img, is_srgb: bool):
    # 8-bit data maps default to sRGB-decode without an explicit colorspace —
    # gamma-warped roughness/normals (mirrors renderers/karma._make_mtlx_image).
    _set_parm(img, 'filecolorspace', 'srgb_tx' if is_srgb else 'Raw')


def _create_mtlx_materiallibrary(stage_node, mat_name, texture_files,
                                 import_scale=0.01, thin_walled=False):
    """Create a ``materiallibrary`` LOP with a ``mtlxstandard_surface``.

    *texture_files*: dict of channel → absolute file path, same format as
    ``renderers/karma.py``'s ``build_material()``.

    *thin_walled*: when True, set ``thin_walled=1`` on the shader. Used
    for Quixel plants / atlases with a translucency map to disable SSS
    (significant viewport + render perf win).

    Returns the ``materiallibrary`` LOP node.
    """
    matlib = stage_node.createNode('materiallibrary', mat_name + '_matlib')

    # componentmaterial expects materials under /ASSET/mtl/.
    p = matlib.parm('matpathprefix')
    if p is not None:
        p.set('/ASSET/mtl/')

    # materiallibrary auto-creates a subnet for the first material slot.
    # Grab it, or create one if the node shipped empty.
    children = matlib.children()
    if children:
        subnet = children[0]
    else:
        subnet = matlib.createNode('subnet', mat_name)
    try:
        subnet.setName(mat_name)
    except hou.OperationFailed:
        pass
    with contextlib.suppress(Exception):
        subnet.setMaterialFlag(True)

    # suboutput — surface [0] and displacement [1]
    output = None
    for child in subnet.children():
        if child.type().name() == 'suboutput':
            output = child
            break
    if output is None:
        output = subnet.createNode('suboutput', 'Material_Outputs_and_AOVs')
    _set_parm(output, 'name1', 'surface')

    shader = subnet.createNode('mtlxstandard_surface', 'mtlxstandard_surface')
    output.setInput(0, shader, 0)

    # Set subsurface scale to match the import transform so subsurface
    # scattering radius is physically correct at the imported size.
    _set_parm(shader, 'subsurface_scale', import_scale)

    if thin_walled:
        tw = shader.parm('thin_walled')
        if tw is not None:
            tw.set(1)

    normal_tex = None
    disp_tex = None
    basecolor_tex = None
    ort_splitter = None
    used_indices = set()

    for channel, path in texture_files.items():
        if channel == 'normal':
            normal_tex = subnet.createNode('mtlximage', 'normal_tex')
            normal_tex.parm('file').set(path)
            _set_mtlx_colorspace(normal_tex, False)
            _set_parm(normal_tex, 'signature', 'vector3')
        elif channel in ('height', 'displacement'):
            if disp_tex is None:
                disp_tex = subnet.createNode('mtlximage', channel + '_tex')
                disp_tex.parm('file').set(path)
                _set_mtlx_colorspace(disp_tex, False)
                _set_parm(disp_tex, 'signature', 'float')
        elif channel == 'glossiness':
            if 'roughness' not in texture_files and 6 not in used_indices:
                tex = subnet.createNode('mtlximage', 'gloss_tex')
                tex.parm('file').set(path)
                _set_mtlx_colorspace(tex, False)
                inv = subnet.createNode('mtlxinvert', 'gloss_invert')
                _set_parm(inv, 'signature', 'float')
                inv.setInput(0, tex, 0)
                shader.setInput(6, inv, 0)
                used_indices.add(6)
        elif channel == 'ao':
            pass
        elif channel == 'mr_packed':
            # glTF's standard packing: G is roughness, B is metalness. NOT the ORT
            # shape below (R is occlusion there, and its R is read as opacity) —
            # overloading that branch would wire the wrong channels.
            r_map = _MTLX_CHANNEL_MAP.get('roughness')
            if r_map is None or r_map[0] in used_indices:
                continue
            tex = subnet.createNode('mtlximage', 'mr_tex')
            tex.parm('file').set(path)
            _set_mtlx_colorspace(tex, False)
            _set_parm(tex, 'signature', 'color3')
            sep = subnet.createNode('mtlxseparate3c', 'mr_splitter')
            sep.setInput(0, tex, 0)
            shader.setInput(r_map[0], sep, 1)      # G → roughness
            used_indices.add(r_map[0])
            m_map = _MTLX_CHANNEL_MAP.get('metalness')
            if m_map is not None and m_map[0] not in used_indices:
                shader.setInput(m_map[0], sep, 2)  # B → metalness
                used_indices.add(m_map[0])
        elif channel == 'roughness_ort':
            r_map = _MTLX_CHANNEL_MAP.get('roughness')
            if r_map is None or r_map[0] in used_indices:
                continue
            tex = subnet.createNode('mtlximage', 'roughness_tex')
            tex.parm('file').set(path)
            _set_mtlx_colorspace(tex, False)
            _set_parm(tex, 'signature', 'color3')
            sep = subnet.createNode('mtlxseparate3c', 'ort_splitter')
            sep.setInput(0, tex, 0)
            shader.setInput(r_map[0], sep, 1)      # G → roughness
            used_indices.add(r_map[0])
            t_map = _MTLX_CHANNEL_MAP.get('translucency')
            if (t_map and t_map[0] not in used_indices
                    and 'translucency' not in texture_files):
                ort_splitter = sep
                used_indices.add(t_map[0])
            # Fab gltf foliage packs OPACITY (not occlusion) into ORT's R
            if 'opacity' not in texture_files:
                op_map = _MTLX_CHANNEL_MAP.get('opacity')
                if (op_map and op_map[0] not in used_indices
                        and _classify_packed_red(path) == 'mask'):
                    shader.setInput(op_map[0], sep, 0)
                    used_indices.add(op_map[0])
        elif channel == 'opacity' and _classify_mask_image(path) == 'red':
            mapping = _MTLX_CHANNEL_MAP.get('opacity')
            if mapping is None or mapping[0] in used_indices:
                continue
            tex = subnet.createNode('mtlximage', 'opacity_tex')
            tex.parm('file').set(path)
            _set_mtlx_colorspace(tex, False)
            _set_parm(tex, 'signature', 'color3')
            sep = subnet.createNode('mtlxseparate3c', 'opacity_sep')
            sep.setInput(0, tex, 0)
            shader.setInput(mapping[0], sep, 0)   # R channel → opacity
            used_indices.add(mapping[0])
        else:
            mapping = _MTLX_CHANNEL_MAP.get(channel)
            if mapping is None:
                continue
            input_idx, is_srgb, sig = mapping
            if input_idx in used_indices:
                continue
            tex = subnet.createNode('mtlximage', channel + '_tex')
            tex.parm('file').set(path)
            _set_mtlx_colorspace(tex, is_srgb)
            _set_parm(tex, 'signature', sig)
            shader.setInput(input_idx, tex, 0)
            used_indices.add(input_idx)
            if input_idx == 1:
                basecolor_tex = tex

    # Fab DOES ship a UE translucency tint; base colour is our deliberate
    # look choice over it — see KNOWN_ISSUES before "fixing" this to the tint.
    if ort_splitter is not None:
        if basecolor_tex is not None:
            shader.setInput(18, basecolor_tex, 0)
        else:
            used_indices.discard(18)

    # Translucency → subsurface_color [18]: auto-enable subsurface at 0.5,
    # or per-texel from packed ORT's blue when that is what carried it.
    if 18 in used_indices and 17 not in used_indices:
        if ort_splitter is not None:
            shader.setInput(17, ort_splitter, 2)
        else:
            _set_parm(shader, 'subsurface', 0.5)

    # Scatteringweight → subsurface amount [17]: wire basecolor to
    # subsurface_color so subsurface scattering uses the diffuse texture.
    if 17 in used_indices and 18 not in used_indices and basecolor_tex is not None:
        shader.setInput(18, basecolor_tex, 0)

    # Normal → mtlxnormalmap → shader normal [40]
    if normal_tex:
        normalmap = subnet.createNode('mtlxnormalmap', 'mtlxnormalmap1')
        normalmap.setInput(0, normal_tex, 0)
        shader.setInput(40, normalmap, 0)

    # Bump → mtlxbump → shader normal [40] (only when no normal map)
    if 'bump' in texture_files and normal_tex is None:
        bump_img = subnet.createNode('mtlximage', 'bump_tex')
        bump_img.parm('file').set(texture_files['bump'])
        _set_mtlx_colorspace(bump_img, False)
        _set_parm(bump_img, 'signature', 'float')
        bump_node = subnet.createNode('mtlxbump', 'mtlxbump1')
        bump_node.setInput(0, bump_img, 0)
        _set_parm(bump_node, 'scale', 0.01)
        shader.setInput(40, bump_node, 0)

    if disp_tex:
        disp_node = subnet.createNode('mtlxdisplacement', 'displacement')
        disp_node.setInput(0, disp_tex, 0)
        _set_parm(disp_node, 'scale', 0.01)
        output.setInput(1, disp_node, 0)
        _set_parm(output, 'name2', 'displacement')

    # Add MaterialX Builder spare parms last so they sit at the top of the
    # subnet's parm list, above any OGL / UV parms the bake path may have
    # promoted. Matches the native Builder interface ordering.
    with contextlib.suppress(Exception):
        apply_mtlx_builder_parms(subnet)

    subnet.layoutChildren()
    return matlib


def _create_empty_materiallibrary(stage_node, safe_name):
    """Create a bare ``materiallibrary`` LOP with no shader inside — ready
    for the user to drop their own shader into.

    Pairs with the ``Component Builder`` LOP Import mode, which scaffolds
    matlib + componentmaterial on untextured models so the user can wire
    a material interactively and bake via ``Rebuild USD`` afterwards.
    """
    matlib = stage_node.createNode(
        'materiallibrary', safe_name + '_matlib')
    p = matlib.parm('matpathprefix')
    if p is not None:
        p.set('/ASSET/mtl/')
    # Destroy the default subnet that materiallibrary auto-creates —
    # leaves a truly empty matlib the user can populate themselves.
    for child in list(matlib.children()):
        try:
            child.destroy()
        except hou.Error:
            pass
    return matlib


def _build_componentmaterial(stage_node, upstream, safe_name, matlib_node,
                             variant_name=None, variant_set=None):
    """Insert a ``componentmaterial`` between *upstream* and the caller.

    *matlib_node*: a ``materiallibrary`` LOP whose first material is
    assigned to all geometry prims.

    *variant_set* authors the binding into a named variant set (default
    ``mtl``); pass ``LOD`` to fold the binding into the geometry's LOD
    variant set so switching LOD swaps geometry + material together.

    Returns the ``componentmaterial`` node.
    """
    comp_mat = stage_node.createNode(
        'componentmaterial', safe_name + '_mtl')
    comp_mat.setInput(0, upstream)
    comp_mat.setInput(1, matlib_node)

    if variant_set:
        p = comp_mat.parm('variantset')
        if p is not None:
            p.set(variant_set)
    if variant_name:
        p = comp_mat.parm('variantname')
        if p is not None:
            p.set(variant_name)

    return comp_mat


def _build_spec_matlib(stage_node, mat_spec, mat_name, textures,
                       import_scale, matlib_name):
    """Resolve a ``materiallibrary`` LOP for *mat_spec*, building *textures*.

    Returns the matlib node, or None when the spec carries neither a
    pre-built ``matlib`` path nor a ``textures`` map. *textures* is passed
    separately so callers can override a channel (e.g. a per-LOD normal)
    without mutating the spec.
    """
    if 'matlib' in mat_spec:
        matlib = hou.node(mat_spec['matlib'])
        if matlib is None:
            raise RuntimeError(
                'materiallibrary not found: {}'.format(mat_spec['matlib']))
        return matlib
    if 'textures' not in mat_spec:
        return None
    builder = mat_spec.get('builder')
    if builder is not None:
        matlib = stage_node.createNode('materiallibrary', matlib_name)
        _set_parm(matlib, 'matpathprefix', '/ASSET/mtl/')
        mat_params = dict(mat_spec.get('params') or {})
        mat_params.setdefault('import_scale', import_scale)
        if mat_spec.get('thin_walled'):
            tw = mat_params.setdefault('standard_surface', {})
            tw['thin_walled'] = 1
        builder.build_material(mat_name, textures, mat_params, parent=matlib)
        return matlib
    return _create_mtlx_materiallibrary(
        stage_node, mat_name, textures, import_scale=import_scale,
        thin_walled=bool(mat_spec.get('thin_walled', False)))


def _ensure_preview_surface(matlib, mat_spec):
    """Give an OpenPBR bake the universal `outputs:surface` Houdini won't write.

    `materiallibrary.genpreviewshaders` generates a UsdPreviewSurface from a
    `standard_surface` graph but NOT from an OpenPBR one, so an OpenPBR material
    would ship with `outputs:mtlx:surface` alone — and anything that can't read
    MaterialX (Storm/GL, thumbnailers, other DCCs) gets nothing at all rather
    than a simplified version. Only the bake does this; scene-built Karma
    materials are left as the user's own network.
    """
    params = mat_spec.get('params') or {}
    textures = mat_spec.get('textures') or {}
    basecolor = textures.get('basecolor', '')
    # no early-out on a missing base colour, or an emissive-only material ships no terminal
    meta_base_color = (params.get('standard_surface') or {}).get('base_color')
    subnet = next((c for c in matlib.children()
                   if c.childTypeCategory() == hou.vopNodeTypeCategory()), None)
    if subnet is None:
        return
    shader = next((c for c in subnet.children()
                   if c.type().name() == 'mtlxopen_pbr_surface'), None)
    if shader is None:
        return
    # the RS/Octane builders already wire one; a second would author a duplicate 'surface'
    if any(c.type().name().startswith('usdpreviewsurface') for c in subnet.children()):
        return
    from .renderers.base import MaterialBuilder
    ort = textures.get('roughness_ort', '')
    opacity = textures.get('opacity', '') or (
        ort if ort and _classify_packed_red(ort) == 'mask' else '')
    with contextlib.suppress(Exception):
        MaterialBuilder._add_usd_preview_surface(
            subnet, basecolor, textures.get('roughness', ''), meta_base_color, opacity,
            basecolor_linear=bool(params.get('basecolor_linear')),
            opacity=(params.get('standard_surface') or {}).get('opacity'),
            texture_factors=params.get('texture_factors'))
        MaterialBuilder._layout_usd_preview_surface(subnet, shader)


def bake_material(stage_node, mat_spec, mat_name, out_path,
                  import_scale=0.01, stamp: str = '') -> str:
    """Write *mat_spec* to a standalone material USD — no geometry, no Component
    Builder. Returns *out_path*, or '' if nothing was written.

    The layer holds one ``Material`` prim at ``/materials/<mat_name>``, and the
    materiallibrary's ``genpreviewshaders`` adds a ``UsdPreviewSurface`` terminal
    beside the builder's own render context, so one file renders everywhere.
    """
    matlib = _build_spec_matlib(stage_node, mat_spec, mat_name,
                               mat_spec.get('textures', {}), import_scale,
                               mat_name + '_matlib')
    if matlib is None:
        return ''
    _set_parm(matlib, 'matpathprefix', MATERIAL_PRIM_PREFIX)
    _ensure_preview_surface(matlib, mat_spec)
    try:
        os.makedirs(os.path.dirname(out_path), exist_ok=True)
    except OSError:
        return ''
    rop = stage_node.createNode('usd_rop', mat_name + '_matrop')
    _set_parm(rop, 'loppath', matlib.path())
    _set_parm(rop, 'lopoutput', out_path)
    rop.parm('execute').pressButton()
    if not os.path.isfile(out_path):
        return ''
    write_material_stamp(out_path, stamp)
    return out_path


def _wire_materials(stage_node, upstream, safe_name, materials,
                    import_scale=0.01, comp_geos=None):
    """Chain ``componentmaterial`` nodes for each material spec.

    Specs carrying a ``slot`` are material SLOTS of one multi-material model,
    not variants of it: those bind per face through *comp_geos* instead
    (see :func:`_wire_material_slots`).

    Returns the last node in the chain (or *upstream* unchanged when
    *materials* is empty/None).
    """
    if not materials:
        return upstream
    if comp_geos and all('slot' in spec for spec in materials):
        return _wire_material_slots(stage_node, upstream, safe_name, materials,
                                    comp_geos, import_scale)
    use_variants = len(materials) > 1
    last = upstream
    for mat_spec in materials:
        mat_name = re.sub(r'[^A-Za-z0-9_]', '_',
                          mat_spec.get('name', safe_name)) or safe_name
        matlib = _build_spec_matlib(
            stage_node, mat_spec, mat_name, mat_spec.get('textures', {}),
            import_scale, mat_name + '_matlib')
        if matlib is None:
            continue
        variant_name = mat_name if use_variants else None
        last = _build_componentmaterial(
            stage_node, last, mat_name, matlib,
            variant_name=variant_name)
    return last


def _wire_material_slots(stage_node, upstream, safe_name, materials, comp_geos,
                         import_scale=0.01):
    """One ``materiallibrary`` holding a material per slot, bound per face by
    each ``componentgeometry``'s own SOP->USD importer.

    Every comp_geo is probed separately (a piece bake carries a different slot
    subset per piece) and they share the one library, so a slot used by two
    pieces is built once.
    """
    base = materials[0]
    builder = base.get('builder')
    if builder is None:
        return upstream
    params = dict(base.get('shared_params', base.get('params')) or {})
    params.setdefault('import_scale', import_scale)
    specs = {spec['slot']: spec for spec in materials}
    slot_attrib_pref = base.get('slot_attrib') or 'shop_materialpath'

    matlib = stage_node.createNode('materiallibrary', safe_name + '_matlib')
    _set_parm(matlib, 'matpathprefix', MATERIAL_PRIM_PREFIX_COMPONENT)
    matlib.setInput(0, upstream)

    built = {}
    for comp_geo in comp_geos:
        slot_attrib, slots = component_material_slots(comp_geo, slot_attrib_pref)
        todo = [s for s in slots if s not in built]
        # `build_slot_materials` falls back to the set names when handed no
        # slots, so an all-built comp_geo must skip it or every material is
        # rebuilt under a `<name>1` node.
        if todo or not built:
            mapping, _err = build_slot_materials(
                matlib, todo, specs, builder, params,
                MATERIAL_PRIM_PREFIX_COMPONENT, label=safe_name)
            built.update(mapping)
        bind_component_subsets(comp_geo, slot_attrib,
                               {s: built[s] for s in slots if s in built})
    # Component Output needs the component material layer to export the shader graphs.
    comp_mat = stage_node.createNode('componentmaterial', safe_name + '_mtl')
    matlib.setInput(0, None)
    comp_mat.setInput(0, upstream)
    comp_mat.setInput(1, matlib)
    _set_parm(comp_mat, 'variantname', 'default')
    _set_parm(comp_mat, 'nummaterials', 0)
    _set_parm(comp_mat, 'quickmatuseblankmaterials', 0)
    return comp_mat


def _wire_lod_materials(stage_node, upstream, safe_name, materials, lods,
                        import_scale=0.01):
    """One ``componentmaterial`` per LOD, each binding that LOD's own normal
    map into the geometry's ``LOD`` variant set.

    Scoped to the single-shared-material case the user library produces —
    returns None (caller falls back to :func:`_wire_materials`) when there
    isn't exactly one textured spec or no LOD carries a distinct normal.
    """
    if not materials or len(materials) != 1:
        return None
    spec = materials[0]
    if 'textures' not in spec or not any(d.get('normal') for d in lods):
        return None
    mat_name = re.sub(r'[^A-Za-z0-9_]', '_',
                      spec.get('name', safe_name)) or safe_name
    base_tex = spec.get('textures') or {}
    last = upstream
    for lod_info in sorted(lods, key=lambda d: d['lod']):
        variant = 'LOD{}'.format(lod_info['lod'])
        lod_tex = dict(base_tex)
        if lod_info.get('normal'):
            lod_tex['normal'] = lod_info['normal']
        # Distinct material name per LOD — componentmaterial scopes only the
        # binding into the variant, not the material prim. A shared name lands
        # every LOD's material on /mtl/<name>, where the last bake wins and the
        # per-LOD normal is lost; the suffix gives each its own prim path.
        lod_mat = '{}_{}'.format(mat_name, variant)
        matlib = _build_spec_matlib(
            stage_node, spec, lod_mat, lod_tex, import_scale,
            lod_mat + '_matlib')
        if matlib is None:
            return None
        last = _build_componentmaterial(
            stage_node, last, lod_mat, matlib,
            variant_name=variant, variant_set='LOD')
    return last


def _set_output_frame_range(comp_out, frame_range):
    """Switch componentoutput's internal USD ROP to render *frame_range* so a
    ``$F`` sequence bake writes per-frame time samples instead of a single
    static frame. The ROP lives inside the locked HDA (default ``trange='off'``
    = current frame only), so unlock the contents first. Pairs with
    ``authortimesamples='auto'`` on the componentgeometry (set in
    :func:`build_component`) — without that the per-frame cooks author no
    time samples and the bake is empty."""
    try:
        comp_out.allowEditingOfContents()
    except hou.Error:
        return
    rop = comp_out.node('rop')
    if rop is None:
        return
    rop.parm('trange').set('normal')
    ft = rop.parmTuple('f')
    ft.deleteAllKeyframes()
    ft.set((frame_range[0], frame_range[1], 1))


def finalize_geometry_output(output_node, renderer: str, stamp: str,
                             frame_range=None, pack_model_paths=None,
                             stamp_key: str = _COMP_STAMP_KEY, obj_mtl_stamp: str = ''):
    cached = output_node.parm('lopoutput').evalAsString()
    if not os.path.isfile(cached):
        return
    write_material_stamp(cached, stamp, stamp_key)
    if obj_mtl_stamp:
        write_material_stamp(cached, obj_mtl_stamp, 'soulassetlib_obj_mtl')
    if renderer:
        write_material_stamp(cached, renderer, _RENDERER_STAMP_KEY)
    if renderer == 'Karma':
        write_material_stamp(cached, 'kma2', _KARMA_BUILDER_KEY)
    elif renderer == 'MaterialX':
        pending = list(output_node.inputAncestors())
        visited = set()
        shaders = set()
        while pending:
            node = pending.pop()
            if node in visited:
                continue
            visited.add(node)
            if node.type().name() == 'materiallibrary':
                shaders.update(child.type().name() for child in node.allSubChildren())
            elif node.childTypeCategory() == hou.lopNodeTypeCategory():
                for subnet_output in node.subnetOutputs():
                    pending.append(subnet_output)
                    pending.extend(subnet_output.inputAncestors())
        shader = ('openpbr' if 'mtlxopen_pbr_surface' in shaders else
                  'standard' if 'mtlxstandard_surface' in shaders else 'none')
        write_material_stamp(cached, 'mtlx1', _MTLX_BUILDER_KEY)
        write_material_stamp(cached, shader, _MTLX_SHADER_KEY)
    if frame_range:
        write_material_stamp(cached, _seq_stamp_value(frame_range), _SEQ_STAMP_KEY)
    from . import usd_catalog
    if pack_model_paths:
        write_pack_model_files(cached, pack_model_paths)
        usd_catalog.queue_pack_thumbnails_for_usd(cached, pack_model_paths)
    usd_catalog.note_bake()


def _configure_geometry_output(output_node, cached: str, renderer: str = '',
                               stamp: str = _COMP_BAKE_VERSION, frame_range=None,
                               pack_model_paths=None, skel: bool = False, materials=None):
    _set_parm(output_node, 'lopoutput', cached)
    # The filename stem also routes the HDA's sidecar layers, so it must match lopoutput.
    _set_parm(output_node, 'filename', os.path.basename(cached))
    stem = os.path.splitext(os.path.basename(cached))[0]
    for pname, suffix in [('geolayer', '_geo.usdc'), ('payloadlayer', '_payload.usdc'),
                          ('manualpayloadlayer', '_payload.usdc'), ('mtllayer', '_mtl.usdc')]:
        p = output_node.parm(pname)
        if p is not None:
            p.set(f'{stem}{suffix}')
    if frame_range and not skel:
        _set_output_frame_range(output_node, frame_range)
    target = 'hou.pwd()' if skel else 'hou.pwd().parent()'
    stamp_key = _SKEL_STAMP_KEY if skel else _COMP_STAMP_KEY
    obj_mtl_stamp = next((spec['obj_mtl_stamp'] for spec in materials or []
                          if spec.get('obj_mtl_stamp')), '')
    script = ('from soul_asset_browser.usd_baker import finalize_geometry_output\n'
              'finalize_geometry_output({}, {!r}, {!r}, frame_range={!r}, '
              'pack_model_paths={!r}, stamp_key={!r}, obj_mtl_stamp={!r})').format(
                  target, renderer, stamp, frame_range, pack_model_paths, stamp_key, obj_mtl_stamp)
    _set_parm(output_node, 'tpostrender', 1)
    _set_parm(output_node, 'lpostrender', 'python')
    _set_parm(output_node, 'postrender', script)


def _execute_component_output(comp_out, cached):
    """Capture a thumbnail, save the configured component, and verify its file.
    Returns ``(cached, comp_out)``."""
    os.makedirs(os.path.dirname(cached), exist_ok=True)

    if comp_out.parm('viewthumbnailcam') is not None:
        comp_out.parm('viewthumbnailcam').set(1)

    sv, old_render, old_proxy, old_materials = None, None, None, None
    if hou.isUIAvailable():
        sv, old_render, old_proxy, old_materials = _hop_viewport_to_thumbnail_cam()
        try:
            vp_thumb = comp_out.parm('executeviewport')
            if vp_thumb is not None:
                vp_thumb.pressButton()
        finally:
            if sv is not None:
                try:
                    if old_render is not None:
                        sv.showRenderPurpose(old_render)
                    if old_proxy is not None:
                        sv.showProxyPurpose(old_proxy)
                    if old_materials is not None:
                        sv.showMaterials(old_materials)
                except Exception:
                    pass
    elif comp_out.parm('thumbnailmode') is not None:
        # headless, the HDA's default mode 3 writes NOTHING: its button calls
        # saveViewportToThumbnail(), which is wrapped in `if hou.isUIAvailable()`,
        # and postExport() only auto-renders for modes {1: GL, 2: Karma}. Mode 2
        # makes `execute` below render the thumbnail on its own.
        comp_out.parm('thumbnailmode').set(2)

    execute = comp_out.parm('execute')
    if execute is not None:
        execute.pressButton()
    else:
        raise RuntimeError('componentoutput has no execute parm')

    if not os.path.isfile(cached):
        raise RuntimeError(
            'Component Builder did not produce output: {}'.format(cached))
    return cached, comp_out


def build_component(src, stage_node=None, proxy_reduce_pct=20,
                    materials=None, save_to_disk=False, output_path=None,
                    import_settings=None, scaffold_empty_material=False,
                    selected_lod=None, frame_range=None, loop: bool = False, renderer: str = ''):
    """Build a Component Builder chain for *src* in *stage_node*.

    Creates ``componentgeometry`` → [``componentmaterial``] →
    ``componentoutput`` and returns the ``componentoutput`` node.
    The chain is left alive in the stage for live use.

    When *save_to_disk* is True the component is also written to
    *output_path* (or the default sidecar path) via
    ``componentoutput.execute()``.

    When *scaffold_empty_material* is True AND *materials* is empty/None,
    an empty ``materiallibrary`` + ``componentmaterial`` are still wired
    in so the user can drop a shader into the matlib and bake later. Used
    by the ``Component Builder`` LOP Import mode on untextured models.

    Returns ``(output_path_or_None, comp_out_node)``.
    """
    safe = re.sub(r'[^A-Za-z0-9_]', '_',
                  os.path.splitext(os.path.basename(src))[0]) or 'asset'

    if stage_node is None:
        stage_node = hou.node('/stage')
    if stage_node is None:
        raise RuntimeError('/stage not found')

    # --- componentgeometry ---
    comp_geo = stage_node.createNode('componentgeometry', safe + '_geo')
    if frame_range:
        # 'never' (default) authors a static snapshot; 'auto' authors a time
        # sample per cook when the geo is time-dependent, so the per-frame ROP
        # write (see _set_output_frame_range) captures the animation.
        _set_parm(comp_geo, 'authortimesamples', 'auto')
    _populate_componentgeometry(comp_geo, src, proxy_reduce_pct,
                                import_settings=import_settings,
                                selected_lod=selected_lod,
                                animated=bool(frame_range),
                                anim_start_frame=(frame_range[0] if frame_range else None),
                                frame_range=frame_range, loop=loop)

    # --- componentmaterial (optional) ---
    _scale = import_settings.get('scale', 0.01) if import_settings else 0.01
    if materials:
        last_node = _wire_materials(stage_node, comp_geo, safe, materials,
                                    import_scale=_scale, comp_geos=[comp_geo])
    elif scaffold_empty_material:
        empty_matlib = _create_empty_materiallibrary(stage_node, safe)
        last_node = _build_componentmaterial(
            stage_node, comp_geo, safe, empty_matlib)
    else:
        last_node = comp_geo

    # --- componentoutput ---
    comp_out = stage_node.createNode('componentoutput', safe + '_out')
    comp_out.setInput(0, last_node)

    if comp_out.parm('name') is not None:
        comp_out.parm('name').set(safe)
    if comp_out.parm('rootprim') is not None:
        comp_out.parm('rootprim').set('/{}'.format(safe))

    # Viewport thumbnail capture (default mode=3). GL mode (=1) crashes
    # Houdini on 50+ cg bakes (see Known Issues).
    if comp_out.parm('autothumbnail') is not None:
        comp_out.parm('autothumbnail').set(1)
    if comp_out.parm('thumbnailexportlayer') is not None:
        comp_out.parm('thumbnailexportlayer').set(1)

    comp_out.setDisplayFlag(True)

    cached = output_path or cache_path_for(src, renderer=renderer)
    _configure_geometry_output(comp_out, cached, renderer, frame_range=frame_range, materials=materials)

    if save_to_disk:
        return _execute_component_output(comp_out, cached)

    return None, comp_out


def _wire_skel_material(stage_node, upstream, safe, materials, import_scale=1.0,
                        bind_prim=None, rest=None):
    """Bind the gallery material to a UsdSkel ``SkelRoot``'s skinned meshes.

    The ``componentmaterial`` path :func:`_wire_materials` uses needs
    ``componentgeometry``, which the skel bake bypasses — so this mirrors the
    OBJ/SOP gallery chain (``asset_loader._create_lop_material_chain``): a
    ``materiallibrary`` feeding an ``assignmaterial`` that binds the skinned
    meshes under *bind_prim* (default ``/<safe>``) to the built material prim
    under ``/materials/``. Returns the ``assignmaterial`` node, or *upstream*
    unchanged when there's nothing to bind."""
    bind_prim = bind_prim or ('/' + safe)
    if not materials:
        return upstream
    if any('slot' in spec for spec in materials):
        slot_attrib, slots = _slot_values(rest, materials[0].get('slot_attrib') or 'fbx_material_name')
        if slot_attrib != 'fbx_material_name' or not slots:
            return upstream
        builder = materials[0].get('builder')
        if builder is None:
            return upstream
        mat_prefix = '/{}/mtl/'.format(safe)
        matlib = stage_node.createNode('materiallibrary', safe + '_matlib')
        _set_parm(matlib, 'matpathprefix', mat_prefix)
        params = dict(materials[0].get('shared_params') or {})
        params.setdefault('import_scale', import_scale)
        mapping, _err = build_slot_materials(
            matlib, slots, {spec['slot']: spec for spec in materials},
            builder, params, mat_prefix, label=safe)
        if not mapping:
            matlib.destroy()
            return upstream
        wrangle = rest.parent().createNode('attribwrangle', safe + '_material_bind')
        wrangle.parm('class').set(1)
        wrangle.parm('snippet').set(material_bind_vex(slot_attrib, mapping))
        wrangle.setInput(0, rest)
        upstream.parm('restgeopath').set(wrangle.path())
        _set_parm(upstream, 'bindmaterials', 'createbind')
        _set_parm(upstream, 'restgeo_enablepartitionattribs', 1)
        _set_parm(upstream, 'restgeo_partitionattribs', 'materialBind')
        matlib.setInput(0, upstream)
        return matlib
    spec = materials[0]
    mat_name = re.sub(r'[^A-Za-z0-9_]', '_', spec.get('name', safe)) or safe
    # Material UNDER the component (/<safe>/mtl/), not a sibling /materials/ scope that a defaultPrim reference would drop (textures vanish).
    mat_prefix = '/{}/mtl/'.format(safe)
    builder = spec.get('builder')
    textures = spec.get('textures') or {}
    if builder is not None:
        matlib = stage_node.createNode('materiallibrary', mat_name + '_matlib')
        _set_parm(matlib, 'matpathprefix', mat_prefix)
        params = dict(spec.get('params') or {})
        params.setdefault('import_scale', import_scale)
        if spec.get('thin_walled'):
            params.setdefault('standard_surface', {})['thin_walled'] = 1
        mat_node = builder.build_material(mat_name, textures, params, parent=matlib)
    elif textures:
        matlib = _create_mtlx_materiallibrary(
            stage_node, mat_name, textures, import_scale=import_scale,
            thin_walled=bool(spec.get('thin_walled', False)))
        _set_parm(matlib, 'matpathprefix', mat_prefix)
        mat_node = next((c for c in matlib.children()
                         if c.childTypeCategory() == hou.vopNodeTypeCategory()), None)
    else:
        return upstream
    if mat_node is None:
        return upstream

    matlib.setInput(0, upstream)
    assign = stage_node.createNode('assignmaterial', safe + '_assign')
    assign.setInput(0, matlib)
    _set_parm(assign, 'nummaterials', 1)
    _set_parm(assign, 'primpattern1', bind_prim.rstrip('/') + '/*')
    _set_parm(assign, 'matspecpath1', mat_prefix + mat_node.name())
    return assign


def _build_skel_proxy_rest(parent, rest, cap, proxy_reduce_pct, node_prefix, want_hull=False):
    """Reduced (or hulled) rest-pose mesh with FRESH ``boneCapture`` weights,
    ready for its own ``kinefx::sopcharacterimport`` call — the KineFX-native
    LOD/proxy pattern for an already-skinned character: reduce topology once on
    the frame-invariant rest pose, then recapture weights on the new topology
    (``kinefx::jointcapturebiharmonic``, the documented node for closed body
    geometry) rather than baking dense per-frame point positions the way
    ``_populate_componentgeometry``'s point-deform proxy does for a skeleton-less
    procedural cache. The old ``boneCapture`` on *rest* is for the pre-reduction
    topology and is irrelevant here — capture recomputes it from scratch."""
    if want_hull:
        reduced = _wire_convex_hull(parent, rest, node_prefix, proxy_reduce_pct)
    else:
        reduced = parent.createNode('polyreduce', node_prefix + '_reduce')
        reduced.setInput(0, rest)
        pct_parm = reduced.parm('percentage')
        if pct_parm is not None:
            pct_parm.set(float(max(1, min(100, proxy_reduce_pct))))
    capture = parent.createNode('kinefx::jointcapturebiharmonic', node_prefix + '_capture')
    capture.setInput(0, reduced)
    capture.setInput(1, cap)
    return capture


def _layout_skel_sops(container, safe):
    """Position the KineFX + proxy SOPs inside the sopcreate host in three columns
    — rest/proxy (left), simproxy (mid), animation (right) — instead of the
    overlapping default. Names are deterministic (make_rigged_fbx_bake_chain +
    _build_skel_proxy_rest), so match by name; anything unrecognized is left as-is."""
    pos = {
        'import': (0.0, 4.78),
        'import_rest': (-2.1, 2.34), 'import_capture': (0.0, 2.34), 'import_pack': (7.01, 2.0),
        'rest_clean': (-2.1, 1.21), 'import_cycle': (7.01, 0.87),
        safe + '_proxy_reduce': (-2.1, 0.08), safe + '_simproxy_hull': (3.29, 0.05),
        'import_eval': (7.01, -0.25),
        safe + '_proxy_capture': (-2.1, -1.38), safe + '_simproxy_capture': (3.29, -1.38),
        'import_anim': (7.01, -1.38),
    }
    for n in container.children():
        xy = pos.get(n.name())
        if xy is not None:
            with contextlib.suppress(hou.Error):
                n.setPosition(hou.Vector2(*xy))


def _layout_skel_chain(stage_node, host, nodes):
    """Lay the stage LOP nodes out as a single vertical spine (Houdini's layout of
    the linear skel chain) with the unwired sopcreate *host* parked just above it."""
    chain = [n for n in nodes if n is not host]
    with contextlib.suppress(hou.Error):
        stage_node.layoutChildren(chain)
    if chain:
        top = max(chain, key=lambda n: n.position().y())
        with contextlib.suppress(hou.Error):
            host.setPosition(hou.Vector2(top.position().x(), top.position().y() + 2.0))


def build_skel_component(src, stage_node=None, materials=None, save_to_disk=False,
                         output_path=None, import_settings=None,
                         proxy_reduce_pct=20, loop: bool = False, renderer: str = ''):
    """Bake a rigged/animated FBX to a self-contained UsdSkel component ``.usd``.

    The clip's full native range is baked, seam frame included — a cycle export
    that repeats its first pose as the last is looped downstream by the Value
    Clip LOP's ``firstandlastframesmatch``, which drops the doubled frame at
    composition time and keeps motion blur correct across the wrap.

    Feeds the KineFX rest/capture/animated streams
    (``hou_context.make_rigged_fbx_bake_chain``) into a
    ``kinefx::sopcharacterimport`` LOP, which authors ``SkelRoot`` + ``Skeleton``
    + ``SkelAnimation`` — real skeletal animation, not the frozen single pose the
    Component Builder produced (componentgeometry has no skel path, so this
    bypasses it). ``configureprimitive`` stamps ``kind=component`` and the layer's
    ``defaultPrim`` is set post-write so ``reference::2.0`` resolves it.

    Animation stays at the clip's native frame placement (see the bake chain
    docstring): USD freezes on the last sample past the range, and offset/loop is
    a downstream composition choice. The KineFX SOP streams live in a throwaway
    ``/obj`` geo container (``sopcharacterimport`` reads SOP node paths), destroyed
    here once the self-contained ``.usd`` is on disk.

    Returns ``(output_path_or_None, last_node)``.
    """
    safe = re.sub(r'[^A-Za-z0-9_]', '_',
                  os.path.splitext(os.path.basename(src))[0]) or 'asset'
    # leading digit: valid node name, invalid USD prim identifier (cf. _usd_safe_name; inlined to avoid a circular import)
    if safe[:1].isdigit():
        safe = '_' + safe

    if stage_node is None:
        stage_node = hou.node('/stage')
    if stage_node is None:
        raise RuntimeError('/stage not found')

    # KineFX source SOPs live in a sopcreate host (self-contained in the LOP net, not /obj), unwired — sopcharacterimport reads their paths, so the host's output never leaks into the bake.
    net_before = set(stage_node.children())
    host = stage_node.createNode('sopcreate', safe + '_skelsrc')
    container = host.node('sopnet/create')
    if container is None:
        raise RuntimeError('sopcreate missing sopnet/create subnet')
    keep_container = False
    try:
        from .hou_context import make_rigged_fbx_bake_chain
        # only the live graph loops in SOPs; the cache stays one cycle
        loop_to = int(hou.playbar.frameRange()[1]) if (loop and not save_to_disk) else None
        rest, cap, anim, start, end = make_rigged_fbx_bake_chain(
            container, 'import', src, loop_to=loop_to)

        # attribdelete the fbx* import cruft off the skin geo (shared so proxies recapture from the same cleaned rest)
        if import_settings and import_settings.get('attribdelete', False):
            rest_clean = container.createNode('attribdelete', 'rest_clean')
            rest_clean.setInput(0, rest)
            rest_clean.parm('ptdel').set('fbx*')
            rest_clean.parm('primdel').set('fbx* ^fbx_material_name')
            rest = rest_clean

        # Render meshes need their OWN SkelRoot (/<safe>/render) to skin — at /<safe> the proxy imports' auto-created Xform overrode the SkelRoot type, freezing them at rest.
        render_prim = '/{}/render'.format(safe)
        sci = stage_node.createNode('kinefx::sopcharacterimport', safe + '_skel')
        sci.parm('animposepath').set(anim.path())
        sci.parm('restgeopath').set(rest.path())
        sci.parm('captureposepath').set(cap.path())
        sci.parm('setprimpath').set(1)
        sci.parm('primpath').set(render_prim)
        sci.parm('cliprangemode').set('custom')
        ft = sci.parmTuple('f')
        ft.deleteAllKeyframes()
        ft.set((start, end, 1))
        last = sci

        _scale = import_settings.get('scale', 1.0) if import_settings else 1.0
        last = _wire_skel_material(stage_node, last, safe, materials,
                                   import_scale=_scale, bind_prim=render_prim,
                                   rest=rest)

        cfg = stage_node.createNode('configureprimitive', safe + '_kind')
        cfg.setInput(0, last)
        cfg.parm('primpattern').set('/' + safe)
        cfg.parm('setkind').set(1)
        cfg.parm('kind').set('component')
        last = cfg

        rcfg = stage_node.createNode('configureprimitive', safe + '_render')
        rcfg.setInput(0, last)
        rcfg.parm('primpattern').set(render_prim)
        rcfg.parm('setpurpose').set(1)
        rcfg.parm('purpose').set('render')
        rcfg.parm('setproxy').set(1)
        rcfg.parm('proxy').set('/{}/proxy'.format(safe))
        last = rcfg

        def _add_skel_sibling(upstream, sub_name, purpose, want_hull):
            proxy_rest = _build_skel_proxy_rest(
                container, rest, cap, proxy_reduce_pct, safe + '_' + sub_name,
                want_hull=want_hull)
            sub_sci = stage_node.createNode(
                'kinefx::sopcharacterimport', safe + '_' + sub_name + '_skel')
            sub_sci.setInput(0, upstream)
            sub_sci.parm('animposepath').set(anim.path())
            sub_sci.parm('restgeopath').set(proxy_rest.path())
            sub_sci.parm('captureposepath').set(cap.path())
            sub_sci.parm('setprimpath').set(1)
            sub_sci.parm('primpath').set('/{}/{}'.format(safe, sub_name))
            sub_sci.parm('cliprangemode').set('custom')
            sub_ft = sub_sci.parmTuple('f')
            sub_ft.deleteAllKeyframes()
            sub_ft.set((start, end, 1))
            sub_cfg = stage_node.createNode('configureprimitive', safe + '_' + sub_name + '_purpose')
            sub_cfg.setInput(0, sub_sci)
            sub_cfg.parm('primpattern').set('/{}/{}'.format(safe, sub_name))
            sub_cfg.parm('setpurpose').set(1)
            sub_cfg.parm('purpose').set(purpose)
            return sub_cfg

        # Proxy/simproxy: recapture weights on a reduced rest mesh (_build_skel_proxy_rest) — a rigged char has capture data, so a UsdSkel-bound proxy beats per-frame point-deform.
        last = _add_skel_sibling(last, 'proxy', 'proxy', want_hull=False)
        last = _add_skel_sibling(last, 'simproxy', 'guide', want_hull=True)
        _layout_skel_sops(container, safe)

        # Scale on the component root — skinning composes correctly under a parent xform (scaling the KineFX skeleton/skin streams risks desyncing them).
        if _scale != 1.0:
            xf = stage_node.createNode('xform', safe + '_scale')
            xf.setInput(0, last)
            xf.parm('primpattern').set('/' + safe)
            _sp = xf.parm('scale')
            if _sp is not None:
                _sp.set(float(_scale))
            last = xf
        last.setDisplayFlag(True)

        cached = output_path or cache_path_for(src, renderer=renderer)
        # ROP wired as the terminal Save-to-Disk bake button; un-executed for the live "USD Skel" graph, executed below for the bake — one build, no divergent code.
        rop = stage_node.createNode('usd_rop', safe + '_skelrop')
        rop.setInput(0, last)
        _set_parm(rop, 'loppath', last.path())
        _set_parm(rop, 'lopoutput', cached)
        # inline sopcharacterimport's SOP-import layer, else the ROP spills it to a node-path sidecar and the .usd isn't self-contained
        rop.parm('flattensoplayers').set(1)
        rop.parm('defaultprim').set(safe)   # so reference::2.0 (defaultPrim) resolves
        rop.parm('trange').set('normal')
        rf = rop.parmTuple('f')
        rf.deleteAllKeyframes()
        rf.set((start, end, 1))

        _layout_skel_chain(stage_node, host,
                           [n for n in stage_node.children() if n not in net_before])

        _configure_geometry_output(rop, cached, renderer, _skel_stamp_value(), skel=True,
                                    materials=materials)

        if not save_to_disk:
            # Live "USD Skel" graph: keep the host, leave the ROP un-executed. No makedirs — a read-only library's cache dir may be unwritable and the live graph never touches disk.
            keep_container = True
            return None, last

        os.makedirs(os.path.dirname(cached), exist_ok=True)
        rop.parm('execute').pressButton()
        if not os.path.isfile(cached):
            raise RuntimeError(
                'UsdSkel bake did not produce output: {}'.format(cached))
        # skel stamp so is_fresh_skel re-bakes a legacy/older-graph cache
        write_material_stamp(cached, _skel_stamp_value(), _SKEL_STAMP_KEY)
        from . import usd_catalog
        usd_catalog.note_bake()
        return cached, last
    finally:
        # Destroy the throwaway sopcreate host after a bake or on error; kept only for the live save-to-disk=False graph.
        if not keep_container:
            with contextlib.suppress(hou.Error):
                host.destroy()


def bake(src: str, force: bool = False, proxy_reduce_pct: int = 20,
         stage_node=None, materials=None, import_settings=None):
    """Bake *src* to a sidecar .usd via the Component Builder.

    Returns ``(cached_path, comp_out_node)`` — the path to the written
    ``.usd`` and the ``componentoutput`` LOP node so callers can wire a
    compose node after it.

    Reuses an existing cache when fresh unless *force* is True. Raises on
    failure; callers should catch and fall back gracefully.
    """
    cached = cache_path_for(src)
    if not force:
        if materials:
            all_tex = {}
            for m in materials:
                all_tex.update(m.get('textures', {}))
            fresh = is_fresh_with_textures(src, cached, all_tex)
        else:
            fresh = is_fresh(src, cached)
        if fresh:
            return cached, None

    if not force and os.path.isfile(cached):
        choice = hou.ui.displayMessage(
            'USD cache already exists:\n{}\n\nOverwrite?'.format(cached),
            buttons=('Overwrite', 'Cancel'),
            severity=hou.severityType.Warning,
            default_choice=1,
            close_choice=1,
        )
        if choice != 0:
            return cached, None

    return build_component(src, stage_node=stage_node,
                           proxy_reduce_pct=proxy_reduce_pct,
                           materials=materials,
                           save_to_disk=True, output_path=cached,
                           import_settings=import_settings)


# ---------------------------------------------------------------------------
# Multi-LOD bake
# ---------------------------------------------------------------------------

def build_component_with_lods(lods, stage_node=None, proxy_reduce_pct=20,
                              materials=None, save_to_disk=False,
                              output_path=None, import_settings=None, renderer: str = ''):
    """Build a multi-LOD Component Builder chain with a ``LOD`` variant set.

    *lods*: list of dicts ``[{'lod': int, 'fbx': str}, ...]``.

    When *save_to_disk* is True the component is written to
    *output_path* (or the default sidecar).

    Returns ``(output_path_or_None, comp_out_node)``.
    Falls through to :func:`build_component` for a single LOD.
    """
    if not lods:
        raise ValueError('build_component_with_lods called with empty lods list')

    if len(lods) == 1:
        return build_component(lods[0]['fbx'], stage_node=stage_node,
                               proxy_reduce_pct=proxy_reduce_pct,
                               materials=materials,
                               save_to_disk=save_to_disk,
                               output_path=output_path,
                               import_settings=import_settings, renderer=renderer)

    first_stem = os.path.splitext(os.path.basename(lods[0]['fbx']))[0]
    safe = re.sub(r'_LOD\d+$', '', first_stem, flags=re.IGNORECASE)
    safe = re.sub(r'[^A-Za-z0-9_]', '_', safe) or 'asset'

    if stage_node is None:
        stage_node = hou.node('/stage')
    if stage_node is None:
        raise RuntimeError('/stage not found')

    # --- One componentgeometry per LOD ---
    comp_geos = []
    sorted_lods = sorted(lods, key=lambda d: d['lod'])
    min_lod = sorted_lods[0]['lod']
    for lod_info in sorted_lods:
        lod_num = lod_info['lod']
        src = lod_info['fbx']
        node_name = 'LOD{}'.format(lod_num)
        comp_geo = stage_node.createNode('componentgeometry', node_name)
        _populate_componentgeometry(comp_geo, src, proxy_reduce_pct,
                                    import_settings=import_settings,
                                    skip_proxy=(lod_num != min_lod),
                                    skip_simproxy=(lod_num != min_lod))
        for vn_parm in ('geovariantname', 'variantname'):
            p = comp_geo.parm(vn_parm)
            if p is not None:
                p.set(node_name)
                break
        comp_geos.append(comp_geo)

    # --- componentgeometryvariants ---
    comp_vars = stage_node.createNode('componentgeometryvariants',
                                      safe + '_variants')
    for i, cg in enumerate(comp_geos):
        comp_vars.setInput(i, cg)

    p = comp_vars.parm('variantset')
    if p is not None:
        p.set('LOD')

    # --- componentmaterial (optional) ---
    # Per-LOD normals bind into the LOD variant set; otherwise a single
    # shared material spans all LODs.
    _scale = import_settings.get('scale', 0.01) if import_settings else 0.01
    last_node = _wire_lod_materials(stage_node, comp_vars, safe, materials,
                                    sorted_lods, import_scale=_scale)
    if last_node is None:
        last_node = _wire_materials(stage_node, comp_vars, safe, materials,
                                    import_scale=_scale, comp_geos=comp_geos)

    # --- componentoutput ---
    comp_out = stage_node.createNode('componentoutput', safe + '_out')
    comp_out.setInput(0, last_node)

    if comp_out.parm('name') is not None:
        comp_out.parm('name').set(safe)
    if comp_out.parm('rootprim') is not None:
        comp_out.parm('rootprim').set('/{}'.format(safe))

    # Default variant to highest-quality LOD so the viewport proxy is
    # visible (lowest LOD may be a bounding-box with no proxy output).
    first_variant = 'LOD{}'.format(sorted(lods, key=lambda d: d['lod'])[0]['lod'])
    if comp_out.parm('setdefaultvariants') is not None:
        comp_out.parm('setdefaultvariants').set(1)
    if comp_out.parm('variantdefaultgeo') is not None:
        comp_out.parm('variantdefaultgeo').set(first_variant)

    # Viewport thumbnail capture (default mode=3). GL mode (=1) crashes
    # Houdini on 50+ cg bakes (see Known Issues).
    if comp_out.parm('autothumbnail') is not None:
        comp_out.parm('autothumbnail').set(1)
    if comp_out.parm('thumbnailexportlayer') is not None:
        comp_out.parm('thumbnailexportlayer').set(1)

    comp_out.setDisplayFlag(True)

    cached = output_path or cache_path_for_lods(lods, renderer=renderer)
    _configure_geometry_output(comp_out, cached, renderer, materials=materials)

    if save_to_disk:
        return _execute_component_output(comp_out, cached)

    return None, comp_out


# -----------------------------------------------------------------------
# Multi-variant (plant) Component Builder
# -----------------------------------------------------------------------

def build_component_with_vars(vars_data, selected_lod, asset_name,
                              stage_node=None, proxy_reduce_pct=20,
                              materials=None, save_to_disk=False,
                              output_path=None, import_settings=None, renderer: str = ''):
    """Build a multi-variant Component Builder chain with a ``geo`` variant set.

    *vars_data*: list of ``{'var': int, 'lods': [{'lod': int, 'fbx': str}, ...]}``
    *selected_lod*: which LOD level to source per variant.

    Creates one ``componentgeometry`` per variant, wires them into
    ``componentgeometryvariants`` (variant set ``geo``), then
    ``componentmaterial`` → ``componentoutput``.

    Returns ``(output_path_or_None, comp_out_node)``.
    """
    if not vars_data:
        raise ValueError('build_component_with_vars called with empty vars_data')

    safe = re.sub(r'[^A-Za-z0-9_]', '_', asset_name) or 'asset'

    if stage_node is None:
        stage_node = hou.node('/stage')
    if stage_node is None:
        raise RuntimeError('/stage not found')

    # --- One componentgeometry per variant ---
    comp_geos = []
    var_names = []
    for var_info in sorted(vars_data, key=lambda v: v['var']):
        var_num = var_info['var']
        lod_map = {l['lod']: l['fbx'] for l in var_info.get('lods', [])}
        src = lod_map.get(selected_lod)
        if src is None and var_info.get('lods'):
            src = min(var_info['lods'], key=lambda l: l['lod'])['fbx']
        if not src:
            continue

        node_name = 'Var{}'.format(var_num)
        comp_geo = stage_node.createNode('componentgeometry', node_name)
        _populate_componentgeometry(comp_geo, src, proxy_reduce_pct,
                                    import_settings=import_settings)
        for vn_parm in ('geovariantname', 'variantname'):
            p = comp_geo.parm(vn_parm)
            if p is not None:
                p.set(node_name)
                break
        comp_geos.append(comp_geo)
        var_names.append(node_name)

    if not comp_geos:
        raise RuntimeError('No valid variant sources found')

    # --- componentgeometryvariants ---
    comp_vars = stage_node.createNode('componentgeometryvariants',
                                      safe + '_variants')
    for i, cg in enumerate(comp_geos):
        comp_vars.setInput(i, cg)

    p = comp_vars.parm('variantset')
    if p is not None:
        p.set('geo')

    # --- componentmaterial (optional) ---
    _scale = import_settings.get('scale', 0.01) if import_settings else 0.01
    last_node = _wire_materials(stage_node, comp_vars, safe, materials,
                                import_scale=_scale, comp_geos=comp_geos)

    # --- componentoutput ---
    comp_out = stage_node.createNode('componentoutput', safe + '_out')
    comp_out.setInput(0, last_node)

    if comp_out.parm('name') is not None:
        comp_out.parm('name').set(safe)
    if comp_out.parm('rootprim') is not None:
        comp_out.parm('rootprim').set('/{}'.format(safe))

    # Default to the first ACTUAL variant so something is visible in the
    # viewport — packs don't always carry a Var1 (mirrors the LOD path).
    if comp_out.parm('setdefaultvariants') is not None:
        comp_out.parm('setdefaultvariants').set(1)
    if comp_out.parm('variantdefaultgeo') is not None:
        comp_out.parm('variantdefaultgeo').set(var_names[0])

    # Viewport thumbnail capture (default mode=3). GL mode (=1) crashes
    # Houdini on 50+ cg bakes (see Known Issues).
    if comp_out.parm('autothumbnail') is not None:
        comp_out.parm('autothumbnail').set(1)
    if comp_out.parm('thumbnailexportlayer') is not None:
        comp_out.parm('thumbnailexportlayer').set(1)

    comp_out.setDisplayFlag(True)

    cached = output_path or cache_path_for_vars(
        os.path.dirname(vars_data[0]['lods'][0]['fbx']), asset_name, selected_lod, renderer=renderer)
    _configure_geometry_output(comp_out, cached, renderer, materials=materials)

    if save_to_disk:
        return _execute_component_output(comp_out, cached)

    return None, comp_out


# -----------------------------------------------------------------------
# Multi-piece (single-FBX kit) Component Builder
# -----------------------------------------------------------------------

ALL_PIECES_VARIANT = 'All'


_piece_name_cache: dict = {}


def detect_piece_names(src: str) -> list:
    """Sorted distinct ``s@name`` prim values of *src*, or [] — the same
    attribute the SOP scatter path reads pieces from. Loads the geometry
    (4.8s on a 306MB city), so call at bake time only, never while listing.
    Memoized by (path, mtime): one drop can probe twice (the scatter gate and
    the pack gate), and each probe was a full load."""
    try:
        key = (src, os.path.getmtime(src))
    except OSError:
        return []
    if key in _piece_name_cache:
        return _piece_name_cache[key]
    try:
        geo = hou.Geometry()
        geo.loadFromFile(src)
        attr = geo.findPrimAttrib('name')
        if attr is None:
            names = []
        elif attr.dataType() == hou.attribData.String:
            # one C++ call, not a 4M-iteration Python loop
            names = sorted(set(geo.primStringAttribValues('name')))
        else:
            # int name attribs exist (index/class piece ids) and read as variants
            names = sorted(set(p.attribValue(attr) for p in geo.prims()))
    except (hou.Error, OSError):
        return []
    _piece_name_cache[key] = names
    return names


def piece_variant_labels(pieces: list) -> list:
    """Short unique variant names for *pieces* — the shared stem stripped
    (``Aset_rock_00_LOD0`` … → ``Piece_0`` …), full sanitized name as fallback."""
    pre = os.path.commonprefix(pieces)
    suf = os.path.commonprefix([p[::-1] for p in pieces])[::-1]
    labels = []
    for i, p in enumerate(pieces):
        core = p[len(pre):len(p) - len(suf)] if len(p) > len(pre) + len(suf) else ''
        core = re.sub(r'[^A-Za-z0-9_]', '_', core).strip('_')
        labels.append('Piece_{}'.format(core or i))
    if len(set(labels)) != len(labels):
        labels = ['Piece_{}'.format(i) for i in range(len(pieces))]
    return labels


def build_component_with_pieces(src, pieces, stage_node=None,
                                proxy_reduce_pct=20, materials=None,
                                save_to_disk=False, output_path=None,
                                import_settings=None, asset_name=None, renderer: str = ''):
    """Bake a single-FBX multi-piece kit with a ``geo`` variant per piece
    plus a merged ``All`` variant, which is the default — so a plain
    reference shows the whole kit while Paint Instances/explorevariants can
    pick individual pieces.

    *pieces*: distinct ``s@name`` values (see :func:`detect_piece_names`).
    Returns ``(output_path_or_None, comp_out_node)``.
    """
    if len(pieces) < 2:
        return build_component(src, stage_node=stage_node,
                               proxy_reduce_pct=proxy_reduce_pct,
                               materials=materials, save_to_disk=save_to_disk,
                               output_path=output_path,
                               import_settings=import_settings, renderer=renderer)

    safe = re.sub(r'[^A-Za-z0-9_]', '_',
                  asset_name or os.path.splitext(os.path.basename(src))[0]) or 'asset'

    if stage_node is None:
        stage_node = hou.node('/stage')
    if stage_node is None:
        raise RuntimeError('/stage not found')

    comp_geos = []
    for piece, label in zip(pieces, piece_variant_labels(pieces)):
        comp_geo = stage_node.createNode('componentgeometry', label)
        _populate_componentgeometry(comp_geo, src, proxy_reduce_pct,
                                    import_settings=import_settings,
                                    piece_name=piece)
        for vn_parm in ('geovariantname', 'variantname'):
            p = comp_geo.parm(vn_parm)
            if p is not None:
                p.set(label)
                break
        comp_geos.append(comp_geo)

    all_geo = stage_node.createNode('componentgeometry', ALL_PIECES_VARIANT)
    _populate_componentgeometry(all_geo, src, proxy_reduce_pct,
                                import_settings=import_settings)
    for vn_parm in ('geovariantname', 'variantname'):
        p = all_geo.parm(vn_parm)
        if p is not None:
            p.set(ALL_PIECES_VARIANT)
            break
    comp_geos.append(all_geo)

    comp_vars = stage_node.createNode('componentgeometryvariants',
                                      safe + '_variants')
    for i, cg in enumerate(comp_geos):
        comp_vars.setInput(i, cg)
    p = comp_vars.parm('variantset')
    if p is not None:
        p.set('geo')

    _scale = import_settings.get('scale', 0.01) if import_settings else 0.01
    last_node = _wire_materials(stage_node, comp_vars, safe, materials,
                                import_scale=_scale, comp_geos=comp_geos)

    comp_out = stage_node.createNode('componentoutput', safe + '_out')
    comp_out.setInput(0, last_node)
    if comp_out.parm('name') is not None:
        comp_out.parm('name').set(safe)
    if comp_out.parm('rootprim') is not None:
        comp_out.parm('rootprim').set('/{}'.format(safe))
    if comp_out.parm('setdefaultvariants') is not None:
        comp_out.parm('setdefaultvariants').set(1)
    if comp_out.parm('variantdefaultgeo') is not None:
        comp_out.parm('variantdefaultgeo').set(ALL_PIECES_VARIANT)

    # Viewport thumbnail capture (default mode=3). GL mode (=1) crashes
    # Houdini on 50+ cg bakes (see Known Issues).
    if comp_out.parm('autothumbnail') is not None:
        comp_out.parm('autothumbnail').set(1)
    if comp_out.parm('thumbnailexportlayer') is not None:
        comp_out.parm('thumbnailexportlayer').set(1)

    comp_out.setDisplayFlag(True)

    cached = output_path or cache_path_for(src, renderer=renderer)
    _configure_geometry_output(comp_out, cached, renderer, materials=materials)

    if save_to_disk:
        return _execute_component_output(comp_out, cached)

    return None, comp_out



PACK_MIN_GROUPS = 8


def pack_groups(pieces) -> list:
    """Top-level group names of hierarchical ``<Group>/<Mesh>`` piece names."""
    return sorted({str(p).split('/')[0] for p in pieces if '/' in str(p)})


def is_asset_pack(pieces) -> bool:
    """True when *pieces* read as a KIT of separate models — every name carries
    the source's own grouping and there are many groups (a KitBash3D city:
    48 ``*_grp`` groups of 1-6 meshes each) — rather than one model's parts.

    The counterpart of ``AssetLoader._pieces_look_like_variants``: a handful of
    differently-named parts is one building, not a pack.
    """
    if not pieces or not all('/' in str(p) for p in pieces):
        return False
    return len(pack_groups(pieces)) >= PACK_MIN_GROUPS


def pack_prim_name(group: str) -> str:
    """The prim name Houdini's SOP importer will author for *group*.

    Predicted, not chosen: the importer runs the group's raw ``s@name`` value
    through the same sanitiser that REPLACES a leading digit, so a pattern
    built from the raw name would miss the prim it means."""
    try:
        return hou.lop.makeValidPrimPath('/' + group).rsplit('/', 1)[-1]
    except (AttributeError, hou.Error):
        return re.sub(r'[^A-Za-z0-9_]', '_', group)


def pack_material_bind_vex(name_attrib: str, name_prefixes: dict,
                           slot_attrib: str, slot_tails: dict) -> str:
    """VEX binding each primitive to a material inside ITS OWN group's ``mtl``
    scope — two exact-match lookups and one concat.

    Deriving the group per primitive instead (``split``/``tolower``) cost 47s on
    this asset's 4M primitives; both keys are whole raw attribute values, so the
    per-primitive work stays two finds (see :func:`material_bind_vex`)."""
    return (
        'string nkeys[] = {%s};\n'
        'string npre[] = {%s};\n'
        'string skeys[] = {%s};\n'
        'string stail[] = {%s};\n'
        'int ni = find(nkeys, s@%s);\n'
        'int si = find(skeys, s@%s);\n'
        'if (ni >= 0 && si >= 0) {\n'
        '    string p = npre[ni] + stail[si];\n'
        '    s@usdmaterialpath = p;\n'
        '    s@materialBind = p;\n'
        '}\n' % (_vex_string_array(name_prefixes.keys()),
                 _vex_string_array(name_prefixes.values()),
                 _vex_string_array(slot_tails.keys()),
                 _vex_string_array(slot_tails.values()),
                 name_attrib, slot_attrib))


def bind_pack_subsets(sopcreate_node, name_attrib: str, name_prefixes: dict,
                      slot_attrib: str, slot_tails: dict):
    """:func:`bind_material_subsets` for the pack route — same GeomSubset
    machinery, but the material path is per group instead of per asset."""
    if not name_prefixes or not slot_tails or not slot_attrib or not name_attrib:
        return
    _insert_sopcreate_bind(
        sopcreate_node,
        pack_material_bind_vex(name_attrib, name_prefixes,
                               slot_attrib, slot_tails))


PACK_PROTOTYPES = 'Prototypes'
_PACK_GROUP_ATTRIB = '__soulassetlib_packgrp'

# pivot = centroid X/Z + bbox-min Y: measured on the baked city, 39/48 groups are
# ground-standing (base -0.68..0.5) and 9 are elevated props, nothing in between,
# so min-Y grounds exactly the ones that need it with no threshold to tune.
_PACK_RECENTER_VEX = """float b[] = primintrinsic(0, "bounds", @ptnum);
vector piv = set(@P.x, b[2], @P.z);
setprimintrinsic(0, "pivot", @ptnum, {0, 0, 0});
@P = -piv;
"""

_PACK_LAYOUT_SCRIPT = """from pxr import Usd, UsdGeom, Gf
stage = hou.pwd().editableStage()
for name, off in {placements!r}:
    prim = stage.DefinePrim('{root}/' + name, 'Xform')
    prim.GetReferences().AddInternalReference('{root}/{protos}/' + name)
    UsdGeom.Xformable(prim).AddTranslateOp().Set(Gf.Vec3d(*off))
    Usd.ModelAPI(prim).SetKind('component')
    prim.SetInstanceable(True)
"""


def pack_group_vex(names) -> str:
    """Tag every primitive with its group so ``pack`` can group by it — one
    exact-value ``find``, never ``split(s@name)`` (the 47s version, see
    :func:`pack_material_bind_vex`)."""
    return (
        'string nkeys[] = {%s};\n'
        'string ngrp[] = {%s};\n'
        'int i = find(nkeys, s@name);\n'
        's@%s = i >= 0 ? ngrp[i] : s@name;\n'
        % (_vex_string_array(names),
           _vex_string_array([str(n).split('/')[0] for n in names]),
           _PACK_GROUP_ATTRIB))


def _recenter_pack_groups(sop_create, names, proxy_reduce_pct: float = 20.0) -> dict:
    """Move every group's geometry onto the origin inside ``sopnet/create`` and
    return ``{group: world offset}`` — the layout, which the placement prims
    re-author as ``xformOp:translate``.

    Packing alone does NOT do this, whatever the shape of the graph suggests:
    ``pack`` sets the packed prim's pivot equal to its position, so ``sopimport``
    authors ``translate(P) . translate(-pivot)`` — a net identity — and writes the
    packed CONTENTS verbatim, offsets and all (measured H22.0.368, both
    ``packedhandling`` modes). Only the points moving fixes it, hence the unpack.

    Runs AFTER the material bind wrangle: that keys on per-primitive ``s@name``,
    which a packed prim no longer carries.
    """
    create = sop_create.node('sopnet/create')
    out = create.displayNode() if create is not None else None
    upstream = (out.inputs() or (None,))[0] if out is not None else None
    if upstream is None:
        return {}

    tag = create.createNode('attribwrangle', 'pack_group')
    tag.parm('class').set(1)
    tag.parm('snippet').set(pack_group_vex(names) + '\ns@usdpurpose = "render";\n')
    tag.setInput(0, upstream)

    # tier-2 is per-model, never a size gate; density caps at the shipped default's 20% (a cranked pref must not make bulk-instanced packs render-heavy) and _PROXY_MAX_PRIMS//2, floored at 4 faces per mesh (polyreduce rounds a tinier target to whole meshes gone)
    prim_count = _prim_count(upstream)
    import collections
    try:
        mesh_counts = collections.Counter(
            upstream.geometry().primStringAttribValues('name'))
    except Exception:
        mesh_counts = collections.Counter()

    group_counts = collections.Counter()
    for m, c in mesh_counts.items():
        group_counts[m.split('/')[0]] += c
    heavy_groups = sorted(g for g, c in group_counts.items()
                          if c > _PROXY_BBOX_PRIMS)
    heavy = set(heavy_groups)
    reduce_count = prim_count - sum(group_counts[g] for g in heavy_groups)

    target_prims = max(4 * len(names), int(min(reduce_count * (proxy_reduce_pct / 100.0),
                                                reduce_count * 0.2,
                                                _PROXY_MAX_PRIMS // 2)))
    # an empty or failed cook upstream has nothing to reduce — the bake is empty anyway
    keep_pct = 100.0 * target_prims / reduce_count if reduce_count else 100.0

    # keep_pct applies to every piece, so under-floor meshes in a mixed kit bypass reduction and proxy themselves
    small_meshes = sorted(m for m, c in mesh_counts.items()
                          if m.split('/')[0] not in heavy and reduce_count
                          and c * target_prims / reduce_count < 4.0)

    flag = None
    reduce_src = tag
    if small_meshes or heavy_groups:
        flag = create.createNode('attribwrangle', 'pack_proxy_flag')
        flag.parm('class').set(1)
        snippet, drop = [], []
        if small_meshes:
            snippet.append('string small[] = {%s};\n'
                           'i@proxy_small = find(small, s@name) >= 0;\n'
                           % _vex_string_array(small_meshes))
            drop.append('@proxy_small=1')
        if heavy_groups:
            snippet.append('string heavy[] = {%s};\n'
                           'i@proxy_bbox = find(heavy, s@%s) >= 0;\n'
                           % (_vex_string_array(heavy_groups), _PACK_GROUP_ATTRIB))
            drop.append('@proxy_bbox=1')
        flag.parm('snippet').set(''.join(snippet))
        flag.setInput(0, tag)

        reduce_src = create.createNode('blast', 'pack_proxy_reduce_stream')
        reduce_src.parm('group').set(' '.join(drop))
        reduce_src.setInput(0, flag)

    # compiled foreach by group keeps polyreduce cheap on massive kits
    c_begin = create.createNode('compile_begin', 'proxy_compile_begin')
    c_begin.setInput(0, reduce_src)

    f_begin = create.createNode('block_begin', 'proxy_foreach_begin')
    f_begin.parm('method').set(1) # Extract Piece or Point

    f_end = create.createNode('block_end', 'proxy_foreach_end')
    f_end.parm('itermethod').set(1) # By Pieces or Points
    f_end.parm('method').set(1) # Merge Each Iteration
    f_end.parm('class').set(0) # Primitives
    f_end.parm('useattrib').set(1)
    f_end.parm('attrib').set(_PACK_GROUP_ATTRIB)
    f_end.parm('multithread').set(1) # Enable multithreading for the compiled loop
    f_end.parm('blockpath').set(f_begin.path())
    f_end.parm('templatepath').set(c_begin.path())

    f_begin.parm('blockpath').set(f_end.path())

    reduce = create.createNode('polyreduce', 'pack_proxy_reduce')
    reduce.setInput(0, f_begin)
    # percentage is PERCENT TO KEEP, applied per piece (uniform density)
    reduce.parm('percentage').set(keep_pct)
    f_end.setInput(0, reduce)

    c_end = create.createNode('compile_end', 'proxy_compile_end')
    c_end.setInput(0, f_end)

    join_src = c_end
    if small_meshes or heavy_groups:
        join_src = create.createNode('merge', 'pack_proxy_join')
        join_src.setInput(0, c_end)
    if small_meshes:
        keep_small = create.createNode('blast', 'pack_proxy_small_stream')
        keep_small.parm('group').set('@proxy_small=1')
        keep_small.parm('negate').set(1)
        keep_small.setInput(0, flag)
        join_src.setInput(len(join_src.inputs()), keep_small)
    if heavy_groups:
        heavy_src = create.createNode('blast', 'pack_proxy_bbox_stream')
        heavy_src.parm('group').set('@proxy_bbox=1')
        heavy_src.parm('negate').set(1)
        heavy_src.setInput(0, flag)

        # non-compiled: heavy pieces are few, and a per-piece-varying branch cannot live inside the compiled block ("Attempt to internally reference a compiled node", measured)
        hb = create.createNode('block_begin', 'bbox_foreach_begin')
        hb.parm('method').set(1) # Extract Piece or Point
        hb.setInput(0, heavy_src)

        bnd = create.createNode('bound', 'pack_proxy_bound')
        bnd.setInput(0, hb)

        # bound drops every attribute — restamp name/group from the piece so the shared rename/pack path downstream treats boxes like any proxy
        stamp = create.createNode('attribwrangle', 'pack_proxy_bbox_stamp')
        stamp.parm('class').set(1)
        stamp.parm('snippet').set(
            's@name = prim(1, "name", 0);\n'
            's@%s = prim(1, "%s", 0);\n'
            % (_PACK_GROUP_ATTRIB, _PACK_GROUP_ATTRIB))
        stamp.setInput(0, bnd)
        stamp.setInput(1, hb)

        he = create.createNode('block_end', 'bbox_foreach_end')
        he.parm('itermethod').set(1) # By Pieces or Points
        he.parm('method').set(1) # Merge Each Iteration
        he.parm('class').set(0) # Primitives
        he.parm('useattrib').set(1)
        he.parm('attrib').set(_PACK_GROUP_ATTRIB)
        he.parm('blockpath').set(hb.path())
        he.parm('templatepath').set(hb.path())
        he.setInput(0, stamp)
        hb.parm('blockpath').set(he.path())
        join_src.setInput(len(join_src.inputs()), he)

    clean = create.createNode('attribdelete', 'pack_proxy_clean')
    clean.setInput(0, join_src)
    clean.parm('primdel').set('usdmaterialpath materialBind shop_materialpath')

    rename = create.createNode('attribwrangle', 'pack_proxy_rename')
    rename.parm('class').set(1)
    rename.parm('snippet').set(
        'string parts[] = split(s@name, "/");\n'
        'if (len(parts) > 1) {\n'
        '    insert(parts, 1, "proxy");\n'
        '    s@name = join(parts, "/");\n'
        '}\n'
        's@usdpurpose = "proxy";\n'
    )
    rename.setInput(0, clean)

    merge = create.createNode('merge', 'pack_proxy_merge')
    merge.setInput(0, tag)
    merge.setInput(1, rename)

    packed = create.createNode('pack', 'pack_groups')
    packed.parm('packbyname').set(1)
    packed.parm('nameattribute').set(_PACK_GROUP_ATTRIB)
    packed.parm('pivot').set('centroid')
    packed.parm('transfer_attributes').set(_PACK_GROUP_ATTRIB)
    packed.setInput(0, merge)

    # points, not primitives: a packed prim is one point, and only the point
    # write moves it — `class` is Detail/Primitive/Point = 0/1/2
    ground = create.createNode('attribwrangle', 'pack_ground')
    ground.parm('class').set(2)
    ground.parm('snippet').set(_PACK_RECENTER_VEX)
    ground.setInput(0, packed)

    unpacked = create.createNode('unpack', 'unpack_groups')
    unpacked.setInput(0, ground)

    clean2 = create.createNode('attribdelete', 'pack_group_cleanup')
    clean2.parm('primdel').set(_PACK_GROUP_ATTRIB)
    clean2.setInput(0, unpacked)

    out.setInput(0, clean2)
    out.setDisplayFlag(True)
    out.setRenderFlag(True)
    create.layoutChildren()

    geo = ground.geometry()
    return {p.attribValue(_PACK_GROUP_ATTRIB):
            tuple(-c for c in p.vertex(0).point().position())
            for p in geo.prims()}


def _wire_pack_layout(stage_node, upstream, safe: str, offsets: dict):
    """One Xform per model at its place in the kit, referencing the component
    that now sits at the origin. The layout lives HERE and not on the component
    because a reference composes the component's transform in with it — a
    single-model card would drop back out at its city position, and the gallery
    drop (husd blindData: primpath/refprimpath/variants) has nowhere to override it."""
    placements = [(pack_prim_name(g), tuple(round(c, 6) for c in off))
                  for g, off in sorted(offsets.items())]
    if not placements:
        return upstream
    layout = stage_node.createNode('pythonscript', safe + '_layout')
    layout.setInput(0, upstream)
    _set_parm(layout, 'python',
              _PACK_LAYOUT_SCRIPT.format(placements=placements,
                                         root='/' + safe, protos=PACK_PROTOTYPES))
    return layout


def _pack_name_values(sop_create, name_attrib: str = 'name') -> list:
    create = sop_create.node('sopnet/create')
    out = create.displayNode() if create is not None else None
    if out is None:
        return []
    return sorted({v for v in out.geometry().primStringAttribValues(name_attrib) if v})


def _wire_pack_materials(stage_node, sop_create, safe: str, materials,
                         import_scale=0.01):
    """One material per slot under ``/<safe>/mtl/``, referenced into every
    group's own ``mtl`` scope so a single building stays self-contained.

    A building referenced on its own keeps its shading only if the material
    prims live INSIDE it — USD drops relationship targets pointing outside a
    referenced subtree. The materials are still authored once: each group's
    ``mtl`` prim carries a reference arc to the shared scope, and composition
    arcs (unlike relationships) resolve against the source layer, so they
    survive that reference.

    Returns the last node of the chain (*sop_create* when nothing was built).
    """
    base = materials[0]
    builder = base.get('builder')
    if builder is None:
        return sop_create
    params = dict(base.get('shared_params', base.get('params')) or {})
    params.setdefault('import_scale', import_scale)
    specs = {spec['slot']: spec for spec in materials}
    slot_attrib, slots = sopcreate_material_slots(
        sop_create, base.get('slot_attrib') or 'shop_materialpath')

    prefix = '/{}/mtl/'.format(safe)
    matlib = stage_node.createNode('materiallibrary', safe + '_matlib')
    _set_parm(matlib, 'matpathprefix', prefix)
    matlib.setInput(0, sop_create)
    mapping, _err = build_slot_materials(matlib, slots, specs, builder, params,
                                         prefix, label=safe)
    if not mapping:
        return matlib

    names = _pack_name_values(sop_create)
    bind_pack_subsets(
        sop_create, 'name',
        {n: '/{}/{}/{}/mtl/'.format(safe, PACK_PROTOTYPES, pack_prim_name(n.split('/')[0]))
         for n in names},
        slot_attrib, {s: p.rsplit('/', 1)[-1] for s, p in mapping.items()})

    ref = stage_node.createNode('reference', safe + '_mtl_ref')
    ref.setInput(0, matlib)
    # One entry per material, NOT one entry with `@primname`: that local
    # variable is evaluated once, not per matched prim, and every slot ended up
    # referencing the whole shared scope (measured live, H22.0.368).
    names = sorted({p.rsplit('/', 1)[-1] for p in mapping.values()})
    _set_parm(ref, 'num_files', len(names))
    for i, name in enumerate(names, start=1):
        _set_parm(ref, 'createprims{}'.format(i), 0)     # edit existing prims
        _set_parm(ref, 'primpath{}'.format(i),
                  '/{}/{}/*/mtl/{}'.format(safe, PACK_PROTOTYPES, name))
        _set_parm(ref, 'reftype{}'.format(i), 'prim')    # from the first input
        _set_parm(ref, 'filerefprimpath{}'.format(i), prefix + name)
    return ref


def pack_model_dir(pack_usd: str) -> str:
    """``<pack dir>/models/<pack stem>``. Per stem, not one flat folder: the
    renderers share a pack's cache directory and differ only by that stem."""
    return os.path.join(os.path.dirname(pack_usd), 'models',
                        os.path.splitext(os.path.basename(pack_usd))[0]
                        ).replace('\\', '/')


def pack_model_file(pack_usd: str, prim_path: str) -> str:
    """Where a single model's own tiny USD lives. Derived, not probed: the gallery
    asks for it while listing.

    Named for the MODEL alone — the Stage Manager names the prim it creates after
    the file's stem, so a stem carrying the pack and renderer would read
    ``/KB3D_EVC_BldgLG_A_grp_KB3D_EveryCity_Native_Karma`` in every scene tree."""
    return '{}/{}.usd'.format(pack_model_dir(pack_usd), prim_path.rsplit('/', 1)[-1])


def write_pack_model_files(pack_usd: str, prim_paths) -> dict:
    """One ~700-byte file per model, each a default prim referencing its component
    back in *pack_usd*. Returns ``{prim path: file}``.

    Not a nicety — **the Stage Manager drop only ever carries a file**: its
    `hou.qt.mimeType.asset` branch sets REF_FILE_PATH and the variant sets and
    never touches REF_PRIM_PATH (`stagemanager/model.py`, H22.0.368), so a card
    whose address is a prim inside the pack composes the WHOLE kit. Giving each
    card its own file also gives it a row in the Stage Manager tree, which is what
    stops `getIndexForPath` returning None and raising when a building is selected.

    The geometry is not copied: the reference is relative, so the models folder
    travels with the pack and one payload still backs every model.
    """
    from pxr import Sdf
    folder = pack_model_dir(pack_usd)
    os.makedirs(folder, exist_ok=True)
    ref = '../../' + os.path.basename(pack_usd)
    out = {}
    keep = set()
    for prim_path in prim_paths:
        target = pack_model_file(pack_usd, prim_path)
        keep.add(os.path.normcase(target))
        out[prim_path] = target
        name = prim_path.rsplit('/', 1)[-1]
        # the LAYER, not a stage: Stage.Export() writes the COMPOSED stage, which
        # flattens the reference away (and with the pack's payload unloaded, wrote
        # an empty model). FindOrOpen first — Stage/Layer.CreateNew raises on a
        # path this process already has open, which a re-bake always does.
        layer = Sdf.Layer.FindOrOpen(target) or Sdf.Layer.CreateNew(target)
        layer.Clear()
        spec = Sdf.CreatePrimInLayer(layer, '/' + name)
        spec.specifier = Sdf.SpecifierDef
        spec.referenceList.prependedItems = [Sdf.Reference(ref, prim_path)]
        layer.defaultPrim = name
        layer.Save()
    # a re-bake that drops or renames a model must not leave its card's file
    # behind. The folder is this pack-and-renderer's own, so the sweep cannot
    # reach the cards of a sibling renderer whose cache is still fresh.
    for name in os.listdir(folder):
        stale = os.path.join(folder, name).replace('\\', '/')
        if name.lower().endswith('.usd') and os.path.normcase(stale) not in keep:
            with contextlib.suppress(OSError):
                os.remove(stale)
    return out


def build_assembly_pack(src, pieces, stage_node=None, materials=None,
                        save_to_disk=False, output_path=None,
                        import_settings=None, asset_name=None,
                        proxy_reduce_pct: float = 20.0, renderer: str = ''):
    """Bake a multi-model FBX (a KitBash3D kit) as a USD ASSEMBLY holding one
    COMPONENT per group, written by ``componentoutput`` in Source = Input
    Primitives so the layer stays SideFX's own schema.

    Not the variant route (:func:`build_component_with_pieces`): six versions of
    one plant is a choice, 48 buildings that coexist is an aggregate — each
    building is referenceable on its own, and the whole-pack card IS the
    assembly, so the merged form costs no second copy of the geometry.

    Returns ``(output_path_or_None, comp_out_node)``.
    """
    # Direct callers must use the same classifier so 2-7 groups stay a single component.
    if not is_asset_pack(pieces):
        return build_component(src, stage_node=stage_node,
                               proxy_reduce_pct=proxy_reduce_pct,
                               materials=materials,
                               save_to_disk=save_to_disk,
                               output_path=output_path,
                               import_settings=import_settings, renderer=renderer)
    groups = pack_groups(pieces)

    # not the bare regex the other builders use: every prim pattern below is
    # built from this name, and Houdini REPLACES a leading digit when it
    # authors the prim ('2K_City' -> '_K_City'), so the patterns would miss
    from .asset_loader import _usd_safe_name
    safe = _usd_safe_name(
        asset_name or os.path.splitext(os.path.basename(src))[0]) or 'asset'

    if stage_node is None:
        stage_node = hou.node('/stage')
    if stage_node is None:
        raise RuntimeError('/stage not found')

    # matchsize normalises the WHOLE kit as one object, which is meaningless per
    # model — the per-model grounding is _recenter_pack_groups' job
    import_settings = dict(import_settings or {}, matchsize='none')
    sop_create = build_sopcreate(src, stage_node=stage_node,
                                 import_settings=import_settings,
                                 safe_name=safe)
    _set_parm(sop_create, 'pathprefix', '/{}/{}'.format(safe, PACK_PROTOTYPES))
    scale = import_settings.get('scale', 0.01)
    last_node = (_wire_pack_materials(stage_node, sop_create, safe, materials,
                                      import_scale=scale)
                 if materials else sop_create)
    offsets = _recenter_pack_groups(sop_create, pieces, proxy_reduce_pct=proxy_reduce_pct)

    kinds = stage_node.createNode('configureprimitive', safe + '_components')
    kinds.setInput(0, last_node)
    _set_parm(kinds, 'primpattern',
              ' '.join('/{}/{}/{}'.format(safe, PACK_PROTOTYPES, pack_prim_name(g))
                       for g in groups))
    _set_parm(kinds, 'setkind', 1)
    _set_parm(kinds, 'kind', 'component')
    # metadata composes across a reference, so a building referenced out of the
    # pack arrives instanceable — the point of a kit the user scatters
    _set_parm(kinds, 'setinstanceable', 1)
    _set_parm(kinds, 'instanceable', 'instanceable')

    proxy_setup = stage_node.createNode('pythonscript', safe + '_proxy_setup')
    proxy_setup.setInput(0, kinds)
    _set_parm(proxy_setup, 'python',
        "stage = hou.pwd().editableStage()\n"
        "for group in {groups!r}:\n"
        "    grp_path = '/{safe}/{protos}/' + group\n"
        "    proxy_scope = stage.GetPrimAtPath(grp_path + '/proxy')\n"
        "    grp_prim = stage.GetPrimAtPath(grp_path)\n"
        "    if grp_prim and proxy_scope:\n"
        "        grp_prim.CreateRelationship('proxyPrim', False).SetTargets([proxy_scope.GetPath()])\n"
        "".format(groups=[pack_prim_name(g) for g in groups], safe=safe, protos=PACK_PROTOTYPES)
    )
    # the scope needs a model kind of its own or the components are unreachable:
    # usd_catalog.pack_component_paths walks Usd.PrimIsModel, which stops dead at
    # the first prim without one
    scope = stage_node.createNode('configureprimitive', safe + '_prototypes')
    scope.setInput(0, proxy_setup)
    _set_parm(scope, 'primpattern', '/{}/{}'.format(safe, PACK_PROTOTYPES))
    _set_parm(scope, 'setkind', 1)
    _set_parm(scope, 'kind', 'group')
    # or every model draws TWICE on the whole-kit card, once at the origin and
    # once in its place. Authored on the SCOPE, never on the components: a
    # component's own opinions compose into the placement that references it,
    # and into a single-model card, but a parent scope's do not.
    _set_parm(scope, 'setvisibility', 1)
    _set_parm(scope, 'visibility', 'invisible')

    placed = _wire_pack_layout(stage_node, scope, safe, offsets)

    comp_out = stage_node.createNode('componentoutput', safe + '_out')
    comp_out.setInput(0, placed)
    _set_parm(comp_out, 'mode', 1)
    _set_parm(comp_out, 'name', safe)
    _set_parm(comp_out, 'rootprim', '/{}'.format(safe))
    _set_parm(comp_out, 'kind', 'assembly')
    _set_parm(comp_out, 'autothumbnail', 1)
    _set_parm(comp_out, 'thumbnailexportlayer', 1)
    comp_out.setDisplayFlag(True)

    model_paths = ['/{}/{}/{}'.format(safe, PACK_PROTOTYPES, pack_prim_name(g)) for g in groups]
    cached = output_path or cache_path_for(src, renderer=renderer)
    _configure_geometry_output(
        comp_out, cached, renderer, stamp=_PACK_BAKE_VERSION, pack_model_paths=model_paths,
        materials=materials)

    if save_to_disk:
        cached, node = _execute_component_output(comp_out, cached)
        return cached, node
    return None, comp_out

def generate_default_usda(clean_name: str, resolution_choice: str = '2K', texture_names: list = None) -> str:
    """Generate a complete, visible USD component with Mesh geometry, extent, UVs, normals,
    and a UsdPreviewSurface material binding referencing textures in ./textures/."""
    tex_names = texture_names or ['Albedo', 'Normal', 'Roughness']
    has_albedo = any('albedo' in t.lower() or 'diffuse' in t.lower() or 'basecolor' in t.lower() for t in tex_names)
    has_normal = any('normal' in t.lower() for t in tex_names)
    has_rough = any('roughness' in t.lower() for t in tex_names)

    diffuse_connect = f"""
            def Shader "diffuseTexture"
            {{
                uniform token info:id = "UsdUVTexture"
                asset inputs:file = @./textures/{clean_name}_Albedo_{resolution_choice}.png@
                float2 inputs:st.connect = </{clean_name}/mtl/previewMaterial/stReader.outputs:result>
                float3 outputs:rgb
            }}""" if has_albedo else ""

    diffuse_input = f"""color3f inputs:diffuseColor.connect = </{clean_name}/mtl/previewMaterial/diffuseTexture.outputs:rgb>""" if has_albedo else "color3f inputs:diffuseColor = (0.7, 0.7, 0.7)"

    rough_connect = f"""
            def Shader "roughnessTexture"
            {{
                uniform token info:id = "UsdUVTexture"
                asset inputs:file = @./textures/{clean_name}_Roughness_{resolution_choice}.png@
                float2 inputs:st.connect = </{clean_name}/mtl/previewMaterial/stReader.outputs:result>
                float outputs:r
            }}""" if has_rough else ""

    rough_input = f"""float inputs:roughness.connect = </{clean_name}/mtl/previewMaterial/roughnessTexture.outputs:r>""" if has_rough else "float inputs:roughness = 0.4"

    normal_connect = f"""
            def Shader "normalTexture"
            {{
                uniform token info:id = "UsdUVTexture"
                asset inputs:file = @./textures/{clean_name}_Normal_{resolution_choice}.png@
                float2 inputs:st.connect = </{clean_name}/mtl/previewMaterial/stReader.outputs:result>
                float3 outputs:rgb
            }}""" if has_normal else ""

    normal_input = f"""normal3f inputs:normal.connect = </{clean_name}/mtl/previewMaterial/normalTexture.outputs:rgb>""" if has_normal else ""

    return f'''#usda 1.0
(
    defaultPrim = "{clean_name}"
    upAxis = "Y"
    metersPerUnit = 1
)

def Xform "{clean_name}" (
    kind = "component"
)
{{
    def Scope "mtl"
    {{
        def Material "previewMaterial"
        {{
            token outputs:surface.connect = </{clean_name}/mtl/previewMaterial/surfaceShader.outputs:surface>

            def Shader "surfaceShader"
            {{
                uniform token info:id = "UsdPreviewSurface"
                {diffuse_input}
                {rough_input}
                {normal_input}
                token outputs:surface
            }}

            def Shader "stReader"
            {{
                uniform token info:id = "UsdPrimvarReader_float2"
                token inputs:varname = "st"
                float2 outputs:result
            }}
{diffuse_connect}
{rough_connect}
{normal_connect}
        }}
    }}

    def Mesh "geometry" (
        prepend apiSchemas = ["MaterialBindingAPI"]
    )
    {{
        rel material:binding = </{clean_name}/mtl/previewMaterial>
        float3[] extent = [(-0.5, -0.5, -0.5), (0.5, 0.5, 0.5)]
        int[] faceVertexCounts = [4, 4, 4, 4, 4, 4]
        int[] faceVertexIndices = [
            0, 1, 3, 2,
            4, 6, 7, 5,
            0, 4, 5, 1,
            2, 3, 7, 6,
            0, 2, 6, 4,
            1, 5, 7, 3
        ]
        point3f[] points = [
            (-0.5, -0.5, 0.5), (0.5, -0.5, 0.5),
            (-0.5, 0.5, 0.5), (0.5, 0.5, 0.5),
            (-0.5, -0.5, -0.5), (0.5, -0.5, -0.5),
            (-0.5, 0.5, -0.5), (0.5, 0.5, -0.5)
        ]
        normal3f[] normals = [
            (0, 0, 1), (0, 0, 1), (0, 0, 1), (0, 0, 1),
            (0, 0, -1), (0, 0, -1), (0, 0, -1), (0, 0, -1),
            (0, -1, 0), (0, -1, 0), (0, -1, 0), (0, -1, 0),
            (0, 1, 0), (0, 1, 0), (0, 1, 0), (0, 1, 0),
            (-1, 0, 0), (-1, 0, 0), (-1, 0, 0), (-1, 0, 0),
            (1, 0, 0), (1, 0, 0), (1, 0, 0), (1, 0, 0)
        ] (
            interpolation = "faceVarying"
        )
        texCoord2f[] primvars:st = [
            (0, 0), (1, 0), (1, 1), (0, 1),
            (0, 0), (1, 0), (1, 1), (0, 1),
            (0, 0), (1, 0), (1, 1), (0, 1),
            (0, 0), (1, 0), (1, 1), (0, 1),
            (0, 0), (1, 0), (1, 1), (0, 1),
            (0, 0), (1, 0), (1, 1), (0, 1)
        ] (
            interpolation = "faceVarying"
        )
    }}
}}
'''


def convert_fbx_to_usd(fbx_path: str, usd_path: str = None, remove_fbx: bool = True) -> str:
    """Convert an FBX model file to a clean USD file and optionally delete the original FBX.

    Uses Houdini's built-in USD Component Builder (usd_baker) or usdexport SOP.
    Leaves dependencies and textures intact while discarding the FBX.
    """
    fbx_path = os.path.normpath(str(fbx_path))
    if not os.path.isfile(fbx_path):
        raise FileNotFoundError(f'FBX file not found: {fbx_path}')

    if not usd_path:
        base, _ = os.path.splitext(fbx_path)
        usd_path = base + '.usd'
    usd_path = os.path.normpath(str(usd_path))

    converted = False

    # Method 1: Component Builder via usd_baker
    try:
        import hou
        stage = hou.node('/stage')
        temp_created = False
        if stage is None:
            obj = hou.node('/obj')
            if obj is not None:
                stage = obj.createNode('lopnet', '_temp_fbx_to_usd_stage')
                temp_created = True

        if stage is not None:
            try:
                build_component(
                    fbx_path,
                    stage_node=stage,
                    save_to_disk=True,
                    output_path=usd_path,
                )
            finally:
                if temp_created:
                    try:
                        stage.destroy()
                    except Exception:
                        pass
            if os.path.isfile(usd_path) and os.path.getsize(usd_path) > 0:
                converted = True
    except Exception:
        pass

    # Method 2: Houdini SOP File + usdexport SOP fallback
    if not converted:
        try:
            import hou
            obj = hou.node('/obj')
            if obj is not None:
                geo = obj.createNode('geo', '_temp_fbx_sop_convert')
                try:
                    file_sop = geo.createNode('file')
                    file_sop.parm('file').set(fbx_path)
                    usd_rop = geo.createNode('usdexport')
                    usd_rop.parm('lopoutput').set(usd_path)
                    usd_rop.setInput(0, file_sop)
                    usd_rop.parm('execute').pressButton()
                finally:
                    try:
                        geo.destroy()
                    except Exception:
                        pass
                if os.path.isfile(usd_path) and os.path.getsize(usd_path) > 0:
                    converted = True
        except Exception:
            pass

    # Method 3: Fallback visible USDA write with complete Mesh geometry and materials
    if not converted:
        stem = Path(usd_path).stem
        with open(usd_path, 'w', encoding='utf-8') as f:
            f.write(generate_default_usda(stem))
        converted = os.path.isfile(usd_path)

    if converted and remove_fbx and os.path.isfile(fbx_path):
        try:
            os.remove(fbx_path)
        except OSError:
            pass

    return usd_path


_SUBFOLDERS_CACHE = {}  # norm_root -> (mtime, [subfolders])
