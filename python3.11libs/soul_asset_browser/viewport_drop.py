"""Scene Viewer drop-target resolution + ray-hit placement.

Internal browser drags only — the external soul_dragdrop claim stays
NetworkEditor-scoped so OS file drops on the viewport keep their native
(OD-owned) handling. Resolution is geometry-hit-test based like
_network_editor_at_screen; paneTabUnderCursor is unreliable mid-Qt-drag.

GeometryViewport.queryNodeAtPixel/queryPrimAtPixel raise hou.NotAvailable
outside a live viewer-state mouse event — confirmed even with a pick-capable
state current — so a Qt-drop-driven drop can't rely on them alone. Everything
below has a plain ray/bbox fallback; pick_target_at_drop still tries the
pixel-pick API first (harmless, and picks up automatically if a future
Houdini version lifts the restriction) before falling back.
"""
import hou


def scene_viewer_at_screen(pos):
    """The SceneViewer pane whose on-screen rect contains global point *pos*, or None."""
    if pos is None:
        return None
    x, y = int(pos[0]), int(pos[1])
    try:
        tabs = list(hou.ui.paneTabs()) + list(hou.ui.floatingPaneTabs())
    except Exception:
        return None
    for pt in tabs:
        try:
            if pt.type() != hou.paneTabType.SceneViewer:
                continue
            if pt.qtScreenGeometry().contains(x, y):
                return pt
        except Exception:
            continue
    return None


def viewer_target_network(sv):
    """(network, is_lop) for the context a viewer drop should import into.

    A viewer diving a geo (Sop pwd) walks up to the enclosing Object network —
    pinning Object level is what routes _load_model to its /obj-fallback branch.
    """
    try:
        net = sv.pwd()
    except Exception:
        net = None
    for _ in range(16):
        if net is None:
            break
        try:
            cat = net.childTypeCategory()
        except Exception:
            break
        if cat == hou.lopNodeTypeCategory():
            return net, True
        if cat == hou.objNodeTypeCategory():
            return net, False
        net = net.parent()
    return hou.node('/obj'), False


def _query_pixel_scale(sv):
    """queryNodeAtPixel/queryPrimAtPixel/queryWorldPositionAndNormal take device
    pixels, while qtScreenGeometry/vp.size()/mapToWorld are logical — unscaled
    queries on a Retina display sample the lower-left quadrant."""
    try:
        try:
            from PySide6.QtGui import QGuiApplication
        except ImportError:
            from PySide2.QtGui import QGuiApplication
        screen = (QGuiApplication.screenAt(sv.qtScreenGeometry().center())
                  or QGuiApplication.primaryScreen())
        if screen is not None:
            return screen.devicePixelRatio()
    except Exception:
        pass
    return 1.0


def _pane_to_viewport_coords(sv, screen_pos):
    g = sv.qtScreenGeometry()
    px = int(screen_pos[0]) - g.left()
    py = g.height() - (int(screen_pos[1]) - g.top())  # Houdini viewport coords are lower-left-origin
    vp = sv.curViewport()
    vx, vy, vw, vh = vp.size()
    x, y = px - vx, py - vy
    if x < 0 or y < 0 or x > vw or y > vh:
        return None, None
    return vp, (x, y)


def _obj_ray_hit(net, origin, direction):
    """Nearest displayed-geometry hit in *net* along the world ray (origin, direction).

    Returns (hou.ObjNode, hou.Vector3 world pos, hit prim number) for the
    closest hit, or (None, None, -1).
    """
    best = None
    best_t = None
    best_node = None
    best_prim = -1
    for child in net.children():
        try:
            if not child.isDisplayFlagSet():
                continue
            disp = child.displayNode()
            if disp is None:
                continue
            geo = disp.geometry()
            if geo is None:
                continue
            # ponytail: hard skip over 5M points; upgrade = bbox pretest if drops on heavy scenes lag
            if geo.intrinsicValue('pointcount') > 5_000_000:
                continue
            xform = child.worldTransform()
            inv = xform.inverted()
            o_l = origin * inv
            d_l = ((origin + direction) * inv - o_l).normalized()
            p = hou.Vector3()
            n = hou.Vector3()
            uvw = hou.Vector3()
            prim_num = geo.intersect(o_l, d_l, p, n, uvw)
            if prim_num < 0:
                continue
            hit_world = p * xform
            t = (hit_world - origin).dot(direction)
            if t > 0 and (best_t is None or t < best_t):
                best_t = t
                best = hit_world
                best_node = child
                best_prim = prim_num
        except Exception:
            continue
    return best_node, best, best_prim


def _quote(val):
    return '"{}"'.format(str(val).replace('"', '\\"'))


def obj_component_pattern(geo, prim_num):
    """Material-SOP group pattern for the component the hit prim belongs to,
    or '' when the geometry carries nothing finer than the whole object.

    Current material first (what the user sees shaded), then name/path
    identity, then the smallest primitive group containing the prim.
    """
    if geo is None or prim_num is None or prim_num < 0:
        return ''
    try:
        prim = geo.prim(prim_num)
    except Exception:
        return ''
    for attr in ('shop_materialpath', 'name', 'path'):
        try:
            if geo.findPrimAttrib(attr) is None:
                continue
            val = prim.attribValue(attr)
        except Exception:
            continue
        # '.' is Houdini's viewport-shader marker, not a slot: glTF material import
        # writes it on every primitive, so accepting it would aim the pattern at the
        # whole object instead of the part under the cursor.
        if isinstance(val, str) and val and val != '.':
            return '@{}={}'.format(attr, _quote(val))
    best = None
    best_size = None
    try:
        for grp in geo.primGroups():
            if not grp.contains(prim):
                continue
            size = len(grp.prims())
            if best_size is None or size < best_size:
                best, best_size = grp.name(), size
    except Exception:
        pass
    return best or ''


def mesh_arrays(counts, indices, points, xform=None):
    """One-time numpy prep of a mesh's faceVertexCounts / faceVertexIndices /
    points (any sequences) for repeated subset_hit_metric calls: face start
    offsets, and points moved to world space by the optional 4x4 row-vector
    matrix *xform* (USD Gf.Matrix4d convention, any nested sequence)."""
    import numpy as np
    counts = np.asarray(counts, dtype=np.int64)
    indices = np.asarray(indices, dtype=np.int64)
    pts = np.asarray(points, dtype=np.float64).reshape(-1, 3)
    if xform is not None:
        m = np.asarray([[float(c) for c in row] for row in xform], dtype=np.float64)
        pts = pts @ m[:3, :3] + m[3, :3]
    starts = np.concatenate(([0], np.cumsum(counts)[:-1])) if counts.size else counts
    return starts, counts, indices, pts


def _point_triangle_dist_sq(p, a, b, c):
    """Squared distance from p (3,) to each triangle in (a, b, c) ((M,3) each)."""
    import numpy as np
    ab, ac, ap = b - a, c - a, p - a
    d1, d2 = (ab * ap).sum(1), (ac * ap).sum(1)
    bp = p - b
    d3, d4 = (ab * bp).sum(1), (ac * bp).sum(1)
    cp = p - c
    d5, d6 = (ab * cp).sum(1), (ac * cp).sum(1)
    va, vb_, vc = d3 * d6 - d5 * d4, d5 * d2 - d1 * d6, d1 * d4 - d3 * d2
    denom_ab = np.where(d1 - d3 != 0, d1 - d3, 1.0)
    denom_ac = np.where(d2 - d6 != 0, d2 - d6, 1.0)
    bc_num, bc_den = d4 - d3, (d4 - d3) + (d5 - d6)
    denom_bc = np.where(bc_den != 0, bc_den, 1.0)
    denom_in = np.where(va + vb_ + vc != 0, va + vb_ + vc, 1.0)
    v_in, w_in = (vb_ / denom_in)[:, None], (vc / denom_in)[:, None]
    closest = a + ab * v_in + ac * w_in
    on_bc = (va <= 0) & (bc_num >= 0) & ((d5 - d6) >= 0)
    closest = np.where(on_bc[:, None], b + (c - b) * (bc_num / denom_bc)[:, None], closest)
    on_ac = (vb_ <= 0) & (d2 >= 0) & (d6 <= 0)
    closest = np.where(on_ac[:, None], a + ac * (d2 / denom_ac)[:, None], closest)
    on_ab = (vc <= 0) & (d1 >= 0) & (d3 <= 0)
    closest = np.where(on_ab[:, None], a + ab * (d1 / denom_ab)[:, None], closest)
    at_c = (d6 >= 0) & (d5 <= d6)
    closest = np.where(at_c[:, None], c, closest)
    at_b = (d3 >= 0) & (d4 <= d3)
    closest = np.where(at_b[:, None], b, closest)
    at_a = (d1 <= 0) & (d2 <= 0)
    closest = np.where(at_a[:, None], a, closest)
    return ((p - closest) ** 2).sum(1)


def nearest_face(pt, arrays):
    """(face index, distance) of the mesh face nearest *pt* — exact fan-triangulated
    point-to-surface distance; sampled vertex/centroid distances let a small face
    just behind a coarse face's mid-hit win."""
    import numpy as np
    starts, counts, indices, pts = arrays
    tris = np.maximum(counts - 2, 0) if counts.size else counts
    if counts.size == 0 or not tris.any():
        return None, None
    p = np.asarray(pt, dtype=np.float64)
    tri_cum = np.cumsum(tris)
    total = int(tri_cum[-1])
    best_i, best_d = None, np.inf
    # Triangle-range chunks (a face may span several) keep the temporaries bounded even for one giant n-gon; tri_cum is the only full-length array.
    for t0 in range(0, total, 262144):
        gt = np.arange(t0, min(t0 + 262144, total))
        face = np.searchsorted(tri_cum, gt, side='right')
        within = gt - (tri_cum[face] - tris[face])
        a_idx = starts[face]
        tri_d = _point_triangle_dist_sq(p, pts[indices[a_idx]],
                                        pts[indices[a_idx + within + 1]],
                                        pts[indices[a_idx + within + 2]])
        j = int(np.argmin(tri_d))
        if tri_d[j] < best_d:
            best_d, best_i = float(tri_d[j]), int(face[j])
    if best_i is None:
        return None, None
    return best_i, best_d ** 0.5


def _lop_subset_pick(stage, mesh_path, world_pos):
    """Face-GeomSubset owning the mesh face nearest *world_pos*; None on an
    unclaimed face (subsets need not cover the mesh) so the caller falls back
    to the whole prim's own binding. Face-nearest, not bbox containment —
    nested subsets sharing a volume (shaderball air_bubbles) broke the latter."""
    try:
        from pxr import UsdGeom, UsdShade
        mesh = UsdGeom.Mesh(stage.GetPrimAtPath(mesh_path))
        subsets = [s for s in UsdGeom.Subset.GetGeomSubsets(mesh)
                   if s.GetElementTypeAttr().Get() == UsdGeom.Tokens.face]
        if not subsets:
            return None
        counts = mesh.GetFaceVertexCountsAttr().Get()
        indices = mesh.GetFaceVertexIndicesAttr().Get()
        points = mesh.GetPointsAttr().Get()
        if not counts or not indices or not points:
            return None
        import numpy as np
        # ponytail: hard skip over 2M fan triangles (counts n-gons honestly), mirroring the OBJ path's 5M-point cap; upgrade = BVH/spatial index if subset drops on heavy stages matter
        if int(np.asarray(counts).sum()) - 2 * len(counts) > 2_000_000:
            return None
        xf = UsdGeom.Xformable(mesh).ComputeLocalToWorldTransform(0)
        arrays = mesh_arrays(counts, indices, points, [xf.GetRow(i) for i in range(4)])
        face, _dist = nearest_face(world_pos, arrays)
        if face is None:
            return None
        owners = []
        for s in subsets:
            faces = s.GetIndicesAttr().Get() or []
            if face in set(int(f) for f in faces):
                fam = s.GetFamilyNameAttr().Get() or ''
                owners.append((fam != UsdShade.Tokens.materialBind, len(faces), str(s.GetPath())))
        if owners:
            # materialBind family outranks semantic subsets; narrowest wins within a family
            return min(owners)[2]
    except Exception:
        pass
    return None


def _uninstance_prim_path(net, path):
    """USD forbids authoring on instance proxies (SoulAssetLib model references are
    instanceable), so a proxy pick climbs to the instance root — the only prim
    a material bind can legally land on."""
    try:
        prim = net.displayNode().stage().GetPrimAtPath(path)
        while prim and prim.IsInstanceProxy():
            prim = prim.GetParent()
        return str(prim.GetPath()) if prim else path
    except Exception:
        return path


def _whole_prim_path(net, path):
    """Ctrl (*whole*) target for a LOP pick: the nearest enclosing model-kind
    ancestor (component/assembly, subkind-aware via the Kind registry). With no
    kinds authored the pick stays on the gprim itself — promoting into an
    unkinded parent scope could rebind unrelated sibling objects."""
    try:
        from pxr import Kind, UsdGeom
        stage = net.displayNode().stage()
        prim = stage.GetPrimAtPath(path)
        p = prim
        while p and str(p.GetPath()) != '/':
            kind = p.GetMetadata('kind') or ''
            if kind and (Kind.Registry.IsA(kind, Kind.Tokens.component)
                         or Kind.Registry.IsA(kind, Kind.Tokens.assembly)):
                return str(p.GetPath())
            p = p.GetParent()
        while prim and prim.IsA(UsdGeom.Subset) and prim.GetParent():
            prim = prim.GetParent()
        return str(prim.GetPath()) if prim else path
    except Exception:
        return path


def _lop_bbox_pick(net, world_pos, whole=False):
    """Innermost prim whose world bbox contains *world_pos*, via plain USD API —
    refined to the containing face-GeomSubset unless *whole* is set.

    Fallback for queryPrimAtPixel, which raises hou.NotAvailable outside a
    live viewer-state event — this never touches viewport picking.
    """
    if world_pos is None:
        return None
    try:
        disp = net.displayNode()
        if disp is None:
            return None
        stage = disp.stage()
    except Exception:
        return None
    try:
        from pxr import Usd, UsdGeom, Gf
    except ImportError:
        return None
    pt = Gf.Vec3d(world_pos[0], world_pos[1], world_pos[2])
    cache = UsdGeom.BBoxCache(Usd.TimeCode.Default(),
                              [UsdGeom.Tokens.default_, UsdGeom.Tokens.render])
    best_path = None
    best_vol = None
    try:
        # prune-by-bounds traversal: a subtree whose aggregate bbox excludes the
        # hit point can't contain the pick, and an instance root is a leaf
        # candidate outright — any proxy hit would collapse back to it anyway
        it = iter(Usd.PrimRange.Stage(stage))
        for prim in it:
            try:
                rng = cache.ComputeWorldBound(prim).ComputeAlignedRange()
            except Exception:
                continue
            if rng.IsEmpty() or not rng.Contains(pt):
                it.PruneChildren()
                continue
            if prim.IsInstance():
                it.PruneChildren()
            elif not prim.IsA(UsdGeom.Boundable):
                continue
            # Curves/points (rig widgets, guide curves, locators) are never a
            # sane material-drop target, and their small bboxes routinely
            # spatially overlap the real ray-hit point on the actual surface
            # behind/around them — beating it under "smallest wins" even
            # though the cursor was visually over the surface, not the rig.
            elif prim.IsA(UsdGeom.Curves) or prim.IsA(UsdGeom.Points):
                continue
            size = rng.GetSize()
            vol = size[0] * size[1] * size[2]
            if best_vol is None or vol < best_vol:
                best_vol = vol
                best_path = str(prim.GetPath())
    except Exception:
        return None
    if best_path and not whole:
        return _lop_subset_pick(stage, best_path, world_pos) or best_path
    return best_path


def world_pos_from_drop(sv, screen_pos):
    """World-space position for a drop at *screen_pos*: nearest displayed-geometry
    hit, else the y=0 ground plane, else None (caller places at origin)."""
    try:
        vp, xy = _pane_to_viewport_coords(sv, screen_pos)
        if vp is None:
            return None
        # mapToWorld returns (direction, origin) — direction FIRST
        direction, origin = vp.mapToWorld(xy[0], xy[1])
    except Exception:
        return None

    net, is_lop = viewer_target_network(sv)

    if is_lop:
        try:
            dpr = _query_pixel_scale(sv)
            pos, _normal, hit = vp.queryWorldPositionAndNormal(
                int(xy[0] * dpr), int(xy[1] * dpr))
            if hit:
                return pos
        except Exception:
            pass
    else:
        _node, best, _prim = _obj_ray_hit(net, origin, direction)
        if best is not None:
            return best

    if abs(direction[1]) > 1e-8:
        t = -origin[1] / direction[1]
        if t > 0:
            return origin + direction * t
    return None


def pick_target_at_drop(sv, screen_pos, whole=False):
    """Resolve the OBJ node or LOP prim under a viewport drop cursor.

    Returns ('obj', hou.ObjNode, group_pattern, hit_prim) |
    ('lop', prim_path str, '', -1) | (None, None, '', -1). The OBJ pattern is
    a Material-SOP group for the hit component ('' = whole object) and
    hit_prim the display geometry's prim number under the cursor; the LOP
    path is already the GeomSubset when one contains the hit. *whole* skips
    component resolution (Ctrl). Tries the pixel-pick viewport API first,
    falls back to plain ray/bbox math (see module docstring) since the
    pixel-pick API isn't available outside a live viewer-state event.
    """
    miss = (None, None, '', -1)
    try:
        vp, xy = _pane_to_viewport_coords(sv, screen_pos)
        if vp is None:
            return miss
    except Exception:
        return miss

    net, is_lop = viewer_target_network(sv)
    dpr = _query_pixel_scale(sv)
    x, y = int(xy[0] * dpr), int(xy[1] * dpr)

    if is_lop:
        try:
            prim = vp.queryPrimAtPixel(None, x, y)
        except Exception:
            prim = None
        if prim is not None:
            try:
                path = prim.attribValue('path')
            except Exception:
                path = None
            if path:
                if whole:
                    path = _whole_prim_path(net, path)
                return 'lop', _uninstance_prim_path(net, path), '', -1
        path = _lop_bbox_pick(net, world_pos_from_drop(sv, screen_pos), whole=whole)
        if not path:
            return miss
        if whole:
            path = _whole_prim_path(net, path)
        return 'lop', _uninstance_prim_path(net, path), '', -1

    try:
        node = vp.queryNodeAtPixel(x, y)
    except Exception:
        node = None
    picked = None
    if node is not None:
        picked = node if isinstance(node, hou.ObjNode) else node.parent()
    if picked is not None and whole:
        return 'obj', picked, '', -1

    # The pixel query (when it works) knows the node but not the face — the
    # ray hit supplies the prim for component resolution either way.
    try:
        direction, origin = vp.mapToWorld(xy[0], xy[1])  # mapToWorld stays logical
    except Exception:
        return ('obj', picked, '', -1) if picked is not None else miss
    hit_node, _pos, prim_num = _obj_ray_hit(net, origin, direction)
    if picked is None:
        picked = hit_node
    if picked is None:
        return miss
    if whole or hit_node != picked:
        return 'obj', picked, '', -1
    try:
        pattern = obj_component_pattern(picked.displayNode().geometry(), prim_num)
    except Exception:
        pattern = ''
    return 'obj', picked, pattern, prim_num
