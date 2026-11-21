"""
hou_context.py — small shared helpers for inspecting Houdini network contexts.

Renderers and loaders both need to ask "is this node a LOP/SOP/Vop container?",
"is the network editor inside a materiallibrary?", etc. Centralise the checks
here so the renderers don't each carry their own copy.
"""

import functools
import math

import hou


def is_lop_context(node) -> bool:
    """True if *node* hosts LOP children (e.g. /stage, lopnet, but NOT a
    materiallibrary — its children are Vops despite being a LOP itself)."""
    if node is None:
        return False
    try:
        return node.childTypeCategory() == hou.lopNodeTypeCategory()
    except Exception:
        return False


def is_sop_context(node) -> bool:
    """True if *node* hosts SOP children (geo, subnet inside a geo, etc.)."""
    if node is None:
        return False
    try:
        return node.childTypeCategory() == hou.sopNodeTypeCategory()
    except Exception:
        return False


def is_obj_context(node) -> bool:
    """True if *node* hosts OBJ children (/obj or a subnet under it)."""
    if node is None:
        return False
    try:
        return node.childTypeCategory() == hou.objNodeTypeCategory()
    except Exception:
        return False


def is_materiallibrary(node) -> bool:
    """True if *node* is a Solaris materiallibrary LOP. Treated separately
    from ``is_lop_context`` because its child category is Vop, not Lop."""
    if node is None:
        return False
    try:
        return node.type().name() == 'materiallibrary'
    except Exception:
        return False


@functools.lru_cache(maxsize=1)
def supports_scatter_instances() -> bool:
    try:
        return (hou.applicationVersion()[0] >= 22
                and hou.nodeType(hou.lopNodeTypeCategory(),
                                 'scatterinstances') is not None)
    except Exception:
        return False


@functools.lru_cache(maxsize=1)
def supports_point_instancer() -> bool:
    try:
        return (hou.applicationVersion()[0] >= 22
                and hou.nodeType(hou.lopNodeTypeCategory(),
                                 'pointinstancer') is not None)
    except Exception:
        return False


def hda_type_to_create(category, base_name: str) -> str:
    """The type name to pass to ``createNode`` for a versioned HDA, or ''.

    Houdini resolves an unversioned name to the newest installed version at
    creation time, so hand it the base name instead of picking a version here —
    a string sort over `::1.9`/`::1.10` gets that wrong. Namespaced HDAs don't
    answer to `hou.nodeType()` under their short name, hence the prefix scan.
    Works equally for a single-version (unversioned) HDA name — the exact-match
    branch covers it.
    """
    try:
        return base_name if any(
            t == base_name or t.startswith(base_name + '::')
            for t in category.nodeTypes()) else ''
    except Exception:
        return ''


def make_alembic_import(parent, node_name: str, path: str):
    """Create an ``alembic`` SOP with *path* set on its file parm (``fileName``,
    or ``filename`` as a defensive fallback)."""
    node = parent.createNode('alembic', node_name)
    file_parm = node.parm('fileName') or node.parm('filename')
    if file_parm is None:
        raise AttributeError("alembic SOP has neither 'fileName' nor 'filename' parm")
    file_parm.set(path)
    return node


def make_gltf_import(parent, node_name: str, path: str, material_slots: bool = False):
    """Create a gltf import SOP configured the way our SOP chains expect.

    Returns the tail of a small chain (the importer plus a `path` strip), so wire
    downstream nodes to the RETURN VALUE, not to the gltf node.

    H22 replaced the `gltf` SOP with `gltf::2.0`, which renamed the file parm and
    changed three defaults that the chains downstream depend on: geometry now
    arrives as packed primitives, the importer builds its own materials (we build
    and assign our own), and mesh names land on `gltf_mesh_name` — while the
    variant split and `usd_baker._add_gltf_lod_filter` both key on prim `name`.
    """
    node = parent.createNode('gltf', node_name)
    file_parm = node.parm('gltffile') or node.parm('filename')   # H22 / H20.5-21
    if file_parm is None:
        return node
    file_parm.set(path)
    if node.parm('gltffile') is None:
        return node
    from .libraries.obj_mtl import GLTF_MATERIAL_ATTRIB
    for name, val in (('importnodegeometryas', 1),   # Flattened Geometry
                      ('enablematerialimport', 1 if material_slots else 0),
                      ('meshnameattrib', 'name'),
                      # Pinned rather than left at the SOP default: libraries/obj_mtl
                      # keys its glTF slots on exactly this name, so a changed default
                      # would silently bind one blank material per mesh, not error.
                      ('materialnameattrib', GLTF_MATERIAL_ATTRIB)):
        parm = node.parm(name)
        if parm is not None:
            parm.set(val)
    # `path` outranks sopcreate's primpath — see KNOWN_ISSUES, Solaris binding.
    strip = parent.createNode('attribdelete', node_name + '_strip_path')
    strip.setInput(0, node)
    strip.parm('primdel').set('path')
    return strip


_RIGGED_FBX_CHAIN_TYPES = (
    'kinefx::fbxcharacterimport', 'kinefx::motionclip',
    'kinefx::motionclipcycle', 'kinefx::motionclipevaluate', 'bonedeform',
)
_SKEL_IMPORT_LOP = 'kinefx::sopcharacterimport'


@functools.lru_cache(maxsize=1)
def supports_rigged_fbx_chain() -> bool:
    """True if every node type the rigged-FBX pipeline needs is installed — the
    SOP chain for the live ``make_rigged_fbx_import`` deform AND the
    ``kinefx::sopcharacterimport`` LOP for the ``build_skel_component`` USD bake.

    Callers that decide rigged-only behavior (forced sopcreate, skipped
    piece-splitting/native-scatter, and the native-gallery bake) before actually
    calling those must also check this, or a chain-unavailable fallback (plain
    file SOP / frozen Component-Builder bake) still gets treated as rigged
    everywhere else. The LOP is stock KineFX on every supported build
    (H20.5/21/22), so requiring it here only ever fires on a broken install —
    where degrading to a static import beats publishing a character to the
    gallery that then fails at drop (KNOWN_ISSUES → supported-version contract)."""
    try:
        sop_cat = hou.sopNodeTypeCategory()
        if not all(hda_type_to_create(sop_cat, t) for t in _RIGGED_FBX_CHAIN_TYPES):
            return False
        return bool(hda_type_to_create(hou.lopNodeTypeCategory(), _SKEL_IMPORT_LOP))
    except Exception:
        return False


def _cycles_needed_for_range(clip_node, start: float, end: float) -> int:
    """How many extra repeats ``motionclipcycle``'s Cycles After needs to
    cover [*start*, *end*], read from the packed clip's own ``clipinfo``
    detail attribute. Falls back to a generous default if clipinfo isn't
    readable — better to over-loop (harmless) than under-loop and silently
    reintroduce the frozen-last-pose bug this chain exists to fix."""
    try:
        info = clip_node.geometry().attribValue('clipinfo')
        src_start, src_end = info['source_range']
        rate = info.get('rate') or hou.fps()
        clip_frames = max(1.0, (src_end - src_start) * rate)
        return max(0, int(math.ceil((end - start) / clip_frames)))
    except Exception:
        return 20


def make_rigged_fbx_import(parent, node_name: str, fbx_path: str, loop: bool = False):
    """A rigged/animated-character import chain: ``kinefx::fbxcharacterimport``
    -> ``kinefx::motionclip`` -> ``kinefx::motionclipcycle`` (repeated enough
    to cover the scene's actual playback range) -> ``motionclipevaluate`` ->
    ``bonedeform``. Returns ``(deform, upstream)`` — *deform* is the
    ``bonedeform`` node (the deformed, animated mesh; wire downstream nodes
    to it, not to any node created here), *upstream* is every other node
    created in this chain, for callers that track newly-created nodes for
    layout (e.g. the four upstream nodes here, mirroring how
    ``make_gltf_import``/``make_alembic_import``'s callers collect their
    extra nodes into ``pre_nodes``).

    ``motionclipevaluate`` already unpacks its packed MotionClip stream
    internally (confirmed by inspecting its own child network) — its output
    is plain skeleton geometry, ready for ``bonedeform``'s 3rd input
    directly. A separate ``kinefx::motionclipunpack`` node downstream of it
    errors ("Could not unpack primitive 0") since there's nothing left to
    unpack.

    ``fbxcharacterimport`` alone only gets you a rest-pose mesh or a bare
    animated skeleton — actually deforming the mesh across time needs this
    full chain (see ``kinefx--jointdeform``'s own docs: "can then be directly
    deformed using a Joint Deform SOP"; ``bonedeform`` here is the equivalent
    native SOP, not the ``kinefx::jointdeform`` HDA wrapper — same math, zero
    HDA-version risk). ``bonedeform``'s 2nd input wants the CAPTURE_POSE
    output (bind-pose skeleton), not REST — a common mis-wire since both
    "look" like they'd work, but only CAPTURE_POSE carries the `name`/`P`/
    `transform` points `boneCapture` is matched against.

    A short source clip (e.g. a ~1s Mixamo cycle) played against a much
    longer scene playback range — especially one not starting at frame 1,
    a studio convention here — otherwise just holds the last pose once the
    native clip runs out; the motionclipcycle repeat count is computed from
    the clip's own length specifically to avoid that.

    Falls back to a plain ``file`` SOP if any node type in the chain is
    unavailable on this Houdini build (verified stock, unversioned except
    motionclipcycle, on H20.5/21/22 — this is a defensive guard, not an
    expected path).
    """
    if not supports_rigged_fbx_chain():
        node = parent.createNode('file', node_name)
        node.parm('file').set(fbx_path)
        return node, []

    fbxchar = parent.createNode('kinefx::fbxcharacterimport', node_name)
    fbxchar.parm('fbxfile').set(fbx_path)

    clip = parent.createNode('kinefx::motionclip', node_name + '_pack')
    clip.setInput(0, fbxchar, 2)   # ANIMATED_POSE

    cycle = parent.createNode('kinefx::motionclipcycle', node_name + '_cycle')
    cycle.setInput(0, clip)
    start, end = hou.playbar.playbackRange()
    # Cycles After IS the loop control on this chain — 0 plays once and holds the
    # last pose, which is what Loop off has to mean here for the checkbox to agree
    # with the baked route's Value Clip.
    cycle.parm('cyclesafter').set(
        _cycles_needed_for_range(clip, start, end) if loop else 0)

    evaluate = parent.createNode('kinefx::motionclipevaluate', node_name + '_eval')
    evaluate.setInput(0, cycle)

    deform = parent.createNode('bonedeform', node_name + '_deform')
    deform.setInput(0, fbxchar, 0)   # REST — skin mesh + boneCapture
    deform.setInput(1, fbxchar, 1)   # CAPTURE_POSE — bind-pose skeleton
    deform.setInput(2, evaluate)     # cycled animated skeleton
    return deform, [fbxchar, clip, cycle, evaluate]


def layout_rigged_fbx_chain(deform, upstream):
    """Place the rigged-FBX branch as a spine, not a fan: ``fbxcharacterimport``
    directly above ``bonedeform`` (so the matnet lands on it, like every other
    asset) with the MotionClip pack/cycle/eval nodes hanging in a column to the
    right. Houdini's ``layoutChildren`` otherwise promotes the long MotionClip
    chain to the trunk and shoves ``fbxcharacterimport`` off to the left.

    *upstream* is ``[fbxchar, clip, cycle, evaluate]`` from
    :func:`make_rigged_fbx_import`; call after the network's own layout has
    settled ``deform``'s position. No-op on any other shape."""
    if len(upstream) != 4:
        return
    fbxchar, clip, cycle, evaluate = upstream
    d = deform.position()
    gx, gy = 2.0, 1.0
    fbxchar.setPosition(hou.Vector2(d.x(), d.y() + 4 * gy))
    clip.setPosition(hou.Vector2(d.x() + gx, d.y() + 3 * gy))
    cycle.setPosition(hou.Vector2(d.x() + gx, d.y() + 2 * gy))
    evaluate.setPosition(hou.Vector2(d.x() + gx, d.y() + gy))


def _clip_frame_range(clip_node):
    """``(start, end)`` integer frames of a packed ``motionclip``'s native
    placement in the current scene, from its ``clipinfo`` detail attribute
    (``range`` is in seconds). Falls back to the scene playback range. Shares the
    ``clipinfo`` source with :func:`_cycles_needed_for_range`."""
    try:
        info = clip_node.geometry().attribValue('clipinfo')
        rng = info['range']
        # hou.timeToFrame, NOT seconds*fps: Houdini frame 1 is time 0, so the
        # bare product lands a frame early and bakes a duplicate leading sample.
        return (int(round(hou.timeToFrame(rng[0]))),
                int(round(hou.timeToFrame(rng[1]))))
    except Exception:
        start, end = hou.playbar.playbackRange()
        return int(start), int(end)


def make_rigged_fbx_bake_chain(parent, node_name, fbx_path, loop_to=None):
    """KineFX source streams for a headless UsdSkel bake of a rigged FBX.

    Returns ``(rest, capture, anim, start, end)`` — three ``null`` SOPs plus the
    clip's native frame placement. *rest* taps ``fbxcharacterimport``'s REST
    output (skin + ``boneCapture``), *capture* its CAPTURE_POSE (bind-pose
    skeleton), *anim* the evaluated animated skeleton. These three are the SOP
    node PATHS ``kinefx::sopcharacterimport`` reads to author a
    ``SkelRoot``/``Skeleton``/``SkelAnimation`` — the bake counterpart of the
    live :func:`make_rigged_fbx_import` (which instead ends in ``bonedeform`` for
    viewport deform).

    The animation is left at its NATIVE placement — no normalize, no loop.
    USD holds the last authored sample past the range (so a non-looping clip
    freezes), and offset/loop is a composition-time choice downstream (the
    Reference LOP's ``timeoffset``/``timescale`` = USD ``SdfLayerOffset``, or a
    Retime LOP). Assumes :func:`supports_rigged_fbx_chain` (the caller gates on
    ``_is_rigged_fbx_entry``, which checks it)."""
    fbxchar = parent.createNode('kinefx::fbxcharacterimport', node_name)
    fbxchar.parm('fbxfile').set(fbx_path)

    clip = parent.createNode('kinefx::motionclip', node_name + '_pack')
    clip.setInput(0, fbxchar, 2)   # ANIMATED_POSE

    start, end = _clip_frame_range(clip)

    cycle = parent.createNode('kinefx::motionclipcycle', node_name + '_cycle')
    cycle.setInput(0, clip)
    # *loop_to*: repeat the clip out to that frame and report the longer range, so
    # the LIVE graph loops. A disk bake passes None and stays one cycle — the
    # Value Clip loops that at composition time instead of bloating the cache.
    if loop_to and int(loop_to) > end:
        cycle.parm('cyclesafter').set(_cycles_needed_for_range(clip, start, int(loop_to)))
        end = int(loop_to)
    else:
        cycle.parm('cyclesafter').set(1)   # boundary guard so `end` evaluates cleanly

    evaluate = parent.createNode('kinefx::motionclipevaluate', node_name + '_eval')
    evaluate.setInput(0, cycle)

    rest = parent.createNode('null', node_name + '_rest')
    rest.setInput(0, fbxchar, 0)
    cap = parent.createNode('null', node_name + '_capture')
    cap.setInput(0, fbxchar, 1)
    anim = parent.createNode('null', node_name + '_anim')
    anim.setInput(0, evaluate)
    parent.layoutChildren()
    return rest, cap, anim, start, end
