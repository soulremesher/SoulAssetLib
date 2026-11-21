"""Procedural UV-mapped 3D preview meshes for the SBSAR Material Editor viewport.

Each mesh is returned as ``(vertex_bytes, index_bytes, index_count)`` with
interleaved float32 vertex layout (stride = 44 bytes):
    pos (vec3) | normal (vec3) | tangent (vec3) | uv (vec2)
All triangles use counter-clockwise (CCW) outward winding.
"""

from __future__ import annotations

import math
from functools import lru_cache
import struct

try:
    import numpy as _np
    _HAS_NUMPY = True
except Exception:
    _np = None
    _HAS_NUMPY = False


SURFACE_CHOICES = (
    ('plane', 'Plane'),
    ('rounded_cube', 'Rounded Cube'),
    ('cube', 'Cube'),
    ('sphere', 'Sphere'),
    ('rounded_cylinder', 'Rounded Cylinder'),
    ('cylinder', 'Cylinder'),
)


def _pack_mesh(verts: list[tuple], indices: list[int]) -> tuple[bytes, bytes, int]:
    if _HAS_NUMPY:
        v_arr = _np.asarray(verts, dtype=_np.float32)
        i_arr = _np.asarray(indices, dtype=_np.uint32)
        return v_arr.tobytes(), i_arr.tobytes(), int(i_arr.size)
    flat_v = [c for v in verts for c in v]
    v_bytes = struct.pack(f'{len(flat_v)}f', *flat_v)
    i_bytes = struct.pack(f'{len(indices)}I', *indices)
    return v_bytes, i_bytes, len(indices)


def _normalize3(x: float, y: float, z: float) -> tuple[float, float, float]:
    l = math.sqrt(x * x + y * y + z * z)
    if l < 1e-8:
        return (0.0, 0.0, 1.0)
    return (x / l, y / l, z / l)


def _ortho_tangent(nx: float, ny: float, nz: float, tx: float, ty: float, tz: float) -> tuple[float, float, float]:
    dot = tx * nx + ty * ny + tz * nz
    ox = tx - nx * dot
    oy = ty - ny * dot
    oz = tz - nz * dot
    l = math.sqrt(ox * ox + oy * oy + oz * oz)
    if l < 1e-6:
        # Fallback axis perpendicular to N
        if abs(ny) < 0.9:
            ox, oy, oz = nz, 0.0, -nx
        else:
            ox, oy, oz = 1.0, 0.0, 0.0
        l = math.sqrt(ox * ox + oy * oy + oz * oz)
    return (ox / l, oy / l, oz / l)


def _ortho_tangent_np(normals, t_hints):
    """Vectorized Gram-Schmidt tangent orthogonalization against *normals*."""
    dot = _np.sum(t_hints * normals, axis=-1, keepdims=True)
    orth = t_hints - normals * dot
    length = _np.linalg.norm(orth, axis=-1, keepdims=True)
    need_fb = length[:, 0] < 1e-6
    if _np.any(need_fb):
        n_fb = normals[need_fb]
        use_xz = _np.abs(n_fb[:, 1]) < 0.9
        fb = _np.empty_like(n_fb)
        fb[:, 0] = _np.where(use_xz, n_fb[:, 2], 1.0)
        fb[:, 1] = 0.0
        fb[:, 2] = _np.where(use_xz, -n_fb[:, 0], 0.0)
        fb_len = _np.maximum(_np.linalg.norm(fb, axis=-1, keepdims=True), 1e-8)
        orth[need_fb] = fb / fb_len
        length = _np.linalg.norm(orth, axis=-1, keepdims=True)
    return orth / _np.maximum(length, 1e-8)


def _grid_indices_np(rows: int, cols: int, base_idx: int = 0, flip: bool = False):
    """Return flattened uint32 triangle indices for a (rows+1) x cols vertex grid."""
    r = _np.arange(rows, dtype=_np.uint32)[:, None]
    c = _np.arange(cols - 1, dtype=_np.uint32)[None, :]
    a = base_idx + r * _np.uint32(cols) + c
    b = a + _np.uint32(1)
    c_idx = a + _np.uint32(cols)
    d = c_idx + _np.uint32(1)
    if not flip:
        tris = _np.stack((a, c_idx, b, b, c_idx, d), axis=-1)
    else:
        tris = _np.stack((a, b, c_idx, b, d, c_idx), axis=-1)
    return tris.reshape(-1)


def _pack_mesh_np(vert_chunks: list, idx_chunks: list) -> tuple[bytes, bytes, int]:
    v_arr = _np.ascontiguousarray(_np.vstack(vert_chunks), dtype=_np.float32)
    i_arr = _np.ascontiguousarray(_np.concatenate(idx_chunks), dtype=_np.uint32)
    return v_arr.tobytes(), i_arr.tobytes(), int(i_arr.size)


def _build_plane() -> tuple[bytes, bytes, int]:
    verts = [
        (-1.0, -1.0, 0.0,  0.0, 0.0, 1.0,  1.0, 0.0, 0.0,  0.0, 1.0),
        ( 1.0, -1.0, 0.0,  0.0, 0.0, 1.0,  1.0, 0.0, 0.0,  1.0, 1.0),
        (-1.0,  1.0, 0.0,  0.0, 0.0, 1.0,  1.0, 0.0, 0.0,  0.0, 0.0),
        ( 1.0,  1.0, 0.0,  0.0, 0.0, 1.0,  1.0, 0.0, 0.0,  1.0, 0.0),
    ]
    indices = [0, 1, 2, 2, 1, 3]
    return _pack_mesh(verts, indices)


def _build_box(bevel_radius: float = 0.0, segs: int = 64) -> tuple[bytes, bytes, int]:
    """Build a subdivided cube or analytically rounded bevelled cube."""
    half = 0.72
    r = max(0.0, min(half * 0.45, float(bevel_radius)))
    inner = half - r

    # 6 faces: (origin_normal, right_u_axis, up_v_axis) with CCW outward winding
    faces = (
        (( 0.0,  0.0,  1.0), ( 1.0,  0.0,  0.0), ( 0.0,  1.0,  0.0)),  # +Z front
        (( 0.0,  0.0, -1.0), (-1.0,  0.0,  0.0), ( 0.0,  1.0,  0.0)),  # -Z back
        (( 1.0,  0.0,  0.0), ( 0.0,  0.0, -1.0), ( 0.0,  1.0,  0.0)),  # +X right
        ((-1.0,  0.0,  0.0), ( 0.0,  0.0,  1.0), ( 0.0,  1.0,  0.0)),  # -X left
        (( 0.0,  1.0,  0.0), ( 1.0,  0.0,  0.0), ( 0.0,  0.0, -1.0)),  # +Y top
        (( 0.0, -1.0,  0.0), ( 1.0,  0.0,  0.0), ( 0.0,  0.0,  1.0)),  # -Y bottom
    )

    n_grid = segs + 1
    if _HAS_NUMPY:
        u_1d = _np.linspace(0.0, 1.0, n_grid, dtype=_np.float64)
        v_1d = _np.linspace(0.0, 1.0, n_grid, dtype=_np.float64)
        u_grid, v_grid = _np.meshgrid(u_1d, v_1d)
        su = ((2.0 * u_grid - 1.0) * half).reshape(-1, 1)
        sv = ((1.0 - 2.0 * v_grid) * half).reshape(-1, 1)
        uv = _np.stack((u_grid, v_grid), axis=-1).reshape(-1, 2)
        m = n_grid * n_grid
        vert_chunks = []
        idx_chunks = []
        base_idx = 0
        for fn, fu, fv in faces:
            fn_a = _np.asarray(fn, dtype=_np.float64).reshape(1, 3)
            fu_a = _np.asarray(fu, dtype=_np.float64).reshape(1, 3)
            fv_a = _np.asarray(fv, dtype=_np.float64).reshape(1, 3)
            pos = fn_a * half + fu_a * su + fv_a * sv
            if r > 1e-5:
                q = _np.clip(pos, -inner, inner)
                delta = pos - q
                dlen = _np.linalg.norm(delta, axis=-1, keepdims=True)
                has_bevel = dlen[:, 0] > 1e-6
                normals = _np.broadcast_to(fn_a, (m, 3)).copy()
                if _np.any(has_bevel):
                    n_b = delta[has_bevel] / dlen[has_bevel]
                    normals[has_bevel] = n_b
                    pos[has_bevel] = q[has_bevel] + n_b * r
            else:
                normals = _np.broadcast_to(fn_a, (m, 3)).copy()
            tangents = _ortho_tangent_np(normals, _np.broadcast_to(fu_a, (m, 3)))
            vert_chunks.append(_np.hstack((pos, normals, tangents, uv)))
            idx_chunks.append(_grid_indices_np(segs, n_grid, base_idx))
            base_idx += m
        return _pack_mesh_np(vert_chunks, idx_chunks)

    verts: list[tuple] = []
    indices: list[int] = []

    for fn, fu, fv in faces:
        base_idx = len(verts)
        for iy in range(n_grid):
            v_param = iy / float(segs)
            sv = (1.0 - 2.0 * v_param) * half  # +half at top (v=0) -> -half at bottom (v=1)
            for ix in range(n_grid):
                u_param = ix / float(segs)
                su = (2.0 * u_param - 1.0) * half
                px = fn[0] * half + fu[0] * su + fv[0] * sv
                py = fn[1] * half + fu[1] * su + fv[1] * sv
                pz = fn[2] * half + fu[2] * su + fv[2] * sv

                if r > 1e-5:
                    qx = max(-inner, min(inner, px))
                    qy = max(-inner, min(inner, py))
                    qz = max(-inner, min(inner, pz))
                    dx, dy, dz = px - qx, py - qy, pz - qz
                    dlen = math.sqrt(dx * dx + dy * dy + dz * dz)
                    if dlen > 1e-6:
                        nx, ny, nz = dx / dlen, dy / dlen, dz / dlen
                        px, py, pz = qx + nx * r, qy + ny * r, qz + nz * r
                    else:
                        nx, ny, nz = fn
                else:
                    nx, ny, nz = fn

                tx, ty, tz = _ortho_tangent(nx, ny, nz, fu[0], fu[1], fu[2])
                verts.append((px, py, pz, nx, ny, nz, tx, ty, tz, u_param, v_param))

        for iy in range(segs):
            for ix in range(segs):
                a = base_idx + iy * n_grid + ix
                b = a + 1
                c = a + n_grid
                d = c + 1
                # v_param increases downward, so (a, c, b) and (b, c, d) are CCW outward
                indices.extend((a, c, b, b, c, d))

    return _pack_mesh(verts, indices)


def _build_sphere(slices: int = 128, stacks: int = 88) -> tuple[bytes, bytes, int]:
    radius = 0.88
    cols = slices + 1
    if _HAS_NUMPY:
        v_1d = _np.linspace(0.0, 1.0, stacks + 1, dtype=_np.float64)
        u_1d = _np.linspace(0.0, 1.0, cols, dtype=_np.float64)
        u_grid, v_grid = _np.meshgrid(u_1d, v_1d)
        phi = v_grid * math.pi
        theta = u_grid * (2.0 * math.pi)
        sp, cp = _np.sin(phi), _np.cos(phi)
        st, ct = _np.sin(theta), _np.cos(theta)
        normals = _np.stack((sp * st, cp, sp * ct), axis=-1).reshape(-1, 3)
        pos = normals * radius
        t_hint = _np.stack((ct, _np.zeros_like(ct), -st), axis=-1).reshape(-1, 3)
        tangents = _ortho_tangent_np(normals, t_hint)
        uv = _np.stack((u_grid * 2.0, v_grid), axis=-1).reshape(-1, 2)
        verts_np = _np.hstack((pos, normals, tangents, uv))
        idx_np = _grid_indices_np(stacks, cols, 0)
        return _pack_mesh_np([verts_np], [idx_np])

    verts: list[tuple] = []
    indices: list[int] = []

    for iy in range(stacks + 1):
        v = iy / float(stacks)
        phi = v * math.pi  # 0 (north pole +Y) -> pi (south pole -Y)
        sp = math.sin(phi)
        cp = math.cos(phi)
        for ix in range(cols):
            u = ix / float(slices)
            theta = u * (2.0 * math.pi)
            st = math.sin(theta)
            ct = math.cos(theta)
            nx = sp * st
            ny = cp
            nz = sp * ct
            px, py, pz = nx * radius, ny * radius, nz * radius
            tx, ty, tz = _ortho_tangent(nx, ny, nz, ct, 0.0, -st)
            verts.append((px, py, pz, nx, ny, nz, tx, ty, tz, u * 2.0, v))

    for iy in range(stacks):
        for ix in range(slices):
            a = iy * cols + ix
            b = a + 1
            c = a + cols
            d = c + 1
            indices.extend((a, c, b, b, c, d))

    return _pack_mesh(verts, indices)


def _build_cylinder(bevel_radius: float = 0.0, slices: int = 128, height_segs: int = 64) -> tuple[bytes, bytes, int]:
    """Build a subdivided cylinder or smoothly bevelled rounded cylinder."""
    radius = 0.64
    half_h = 0.80
    r = max(0.0, min(radius * 0.35, float(bevel_radius)))

    verts: list[tuple] = []
    indices: list[int] = []
    cols = slices + 1

    if r > 1e-5:
        # Continuous revolved profile: top cap -> top bevel -> side -> bottom bevel -> bottom cap
        profile: list[tuple[float, float, float, float]] = []  # (rad, y, nr, ny)
        cap_r = radius - r
        body_h = half_h - r
        bevel_segs = 16
        cap_segs = 16

        # Top cap from center to bevel start
        for i in range(cap_segs):
            t = i / float(cap_segs)
            profile.append((cap_r * t, half_h, 0.0, 1.0))
        # Top bevel arc (angle 0 = +Y -> pi/2 = +R)
        for i in range(bevel_segs + 1):
            a = (i / float(bevel_segs)) * (math.pi * 0.5)
            nr, ny = math.sin(a), math.cos(a)
            profile.append((cap_r + nr * r, body_h + ny * r, nr, ny))
        # Side wall
        for i in range(1, height_segs):
            t = i / float(height_segs)
            y = body_h * (1.0 - 2.0 * t)
            profile.append((radius, y, 1.0, 0.0))
        # Bottom bevel arc (angle pi/2 = +R -> pi = -Y)
        for i in range(bevel_segs + 1):
            a = math.pi * 0.5 + (i / float(bevel_segs)) * (math.pi * 0.5)
            nr, ny = math.sin(a), math.cos(a)
            profile.append((cap_r + nr * r, -body_h + ny * r, nr, ny))
        # Bottom cap to center
        for i in range(1, cap_segs + 1):
            t = 1.0 - i / float(cap_segs)
            profile.append((cap_r * t, -half_h, 0.0, -1.0))

        # Arc-length V parameter so texture doesn't stretch on bevels
        arc = [0.0]
        for i in range(1, len(profile)):
            dr = profile[i][0] - profile[i - 1][0]
            dy = profile[i][1] - profile[i - 1][1]
            arc.append(arc[-1] + math.hypot(dr, dy))
        total_arc = max(1e-5, arc[-1])

        if _HAS_NUMPY:
            prof_arr = _np.asarray(profile, dtype=_np.float64)  # (rows, 4): pr, py, nr, ny
            v_prof = (_np.asarray(arc, dtype=_np.float64) / total_arc) * 1.6
            u_1d = _np.linspace(0.0, 1.0, cols, dtype=_np.float64)
            theta = u_1d * (2.0 * math.pi)
            st = _np.sin(theta)[None, :]
            ct = _np.cos(theta)[None, :]
            pr = prof_arr[:, 0:1]
            py = _np.broadcast_to(prof_arr[:, 1:2], (len(profile), cols))
            nr = prof_arr[:, 2:3]
            ny = _np.broadcast_to(prof_arr[:, 3:4], (len(profile), cols))
            pos = _np.stack((pr * st, py, pr * ct), axis=-1).reshape(-1, 3)
            normals = _np.stack((nr * st, ny, nr * ct), axis=-1).reshape(-1, 3)
            ct_b = _np.broadcast_to(ct, (len(profile), cols))
            st_b = _np.broadcast_to(st, (len(profile), cols))
            t_hint = _np.stack((ct_b, _np.zeros_like(ct_b), -st_b), axis=-1).reshape(-1, 3)
            tangents = _ortho_tangent_np(normals, t_hint)
            u_grid = _np.broadcast_to(u_1d[None, :] * 2.0, (len(profile), cols))
            v_grid = _np.broadcast_to(v_prof[:, None], (len(profile), cols))
            uv = _np.stack((u_grid, v_grid), axis=-1).reshape(-1, 2)
            verts_np = _np.hstack((pos, normals, tangents, uv))
            idx_np = _grid_indices_np(len(profile) - 1, cols, 0)
            return _pack_mesh_np([verts_np], [idx_np])

        for iy, (pr, py, nr, ny) in enumerate(profile):
            v = (arc[iy] / total_arc) * 1.6
            for ix in range(cols):
                u = ix / float(slices)
                theta = u * (2.0 * math.pi)
                st, ct = math.sin(theta), math.cos(theta)
                px, pz = pr * st, pr * ct
                nx, nz = nr * st, nr * ct
                tx, ty, tz = _ortho_tangent(nx, ny, nz, ct, 0.0, -st)
                verts.append((px, py, pz, nx, ny, nz, tx, ty, tz, u * 2.0, v))

        for iy in range(len(profile) - 1):
            for ix in range(slices):
                a = iy * cols + ix
                b = a + 1
                c = a + cols
                d = c + 1
                indices.extend((a, c, b, b, c, d))
        return _pack_mesh(verts, indices)

    # Sharp cylinder: side wall + crisp top/bottom planar caps
    rings = 16
    if _HAS_NUMPY:
        u_1d = _np.linspace(0.0, 1.0, cols, dtype=_np.float64)
        theta = u_1d * (2.0 * math.pi)
        st_1d, ct_1d = _np.sin(theta), _np.cos(theta)
        v_1d = _np.linspace(0.0, 1.0, height_segs + 1, dtype=_np.float64)
        y_1d = half_h * (1.0 - 2.0 * v_1d)

        st = _np.broadcast_to(st_1d[None, :], (height_segs + 1, cols))
        ct = _np.broadcast_to(ct_1d[None, :], (height_segs + 1, cols))
        y_g = _np.broadcast_to(y_1d[:, None], (height_segs + 1, cols))
        zeros = _np.zeros_like(st)

        pos_s = _np.stack((radius * st, y_g, radius * ct), axis=-1).reshape(-1, 3)
        nrm_s = _np.stack((st, zeros, ct), axis=-1).reshape(-1, 3)
        tan_s = _np.stack((ct, zeros, -st), axis=-1).reshape(-1, 3)
        u_g = _np.broadcast_to(u_1d[None, :] * 2.0, (height_segs + 1, cols))
        v_g = _np.broadcast_to(v_1d[:, None], (height_segs + 1, cols))
        uv_s = _np.stack((u_g, v_g), axis=-1).reshape(-1, 2)

        vert_chunks = [_np.hstack((pos_s, nrm_s, tan_s, uv_s))]
        idx_chunks = [_grid_indices_np(height_segs, cols, 0)]
        base_cap = (height_segs + 1) * cols

        frac_1d = _np.linspace(0.0, 1.0, rings + 1, dtype=_np.float64)
        rr = (radius * frac_1d)[:, None]
        cap_rows = rings + 1
        cap_count = cap_rows * cols
        px_c = _np.broadcast_to(rr * st_1d[None, :], (cap_rows, cols))
        pz_c = _np.broadcast_to(rr * ct_1d[None, :], (cap_rows, cols))
        u_cap = 0.5 + 0.5 * (px_c / radius)
        ones_c = _np.ones((cap_rows, cols), dtype=_np.float64)
        zeros_c = _np.zeros((cap_rows, cols), dtype=_np.float64)

        for sign in (1.0, -1.0):
            v_cap = 0.5 + 0.5 * (pz_c / radius) * sign
            pos_c = _np.stack((px_c, ones_c * (sign * half_h), pz_c), axis=-1).reshape(-1, 3)
            nrm_c = _np.stack((zeros_c, ones_c * sign, zeros_c), axis=-1).reshape(-1, 3)
            tan_c = _np.stack((ones_c, zeros_c, zeros_c), axis=-1).reshape(-1, 3)
            uv_c = _np.stack((u_cap, v_cap), axis=-1).reshape(-1, 2)
            vert_chunks.append(_np.hstack((pos_c, nrm_c, tan_c, uv_c)))
            idx_chunks.append(_grid_indices_np(rings, cols, base_cap, flip=(sign < 0.0)))
            base_cap += cap_count
        return _pack_mesh_np(vert_chunks, idx_chunks)

    base_side = len(verts)
    for iy in range(height_segs + 1):
        v = iy / float(height_segs)
        y = half_h * (1.0 - 2.0 * v)
        for ix in range(cols):
            u = ix / float(slices)
            theta = u * (2.0 * math.pi)
            st, ct = math.sin(theta), math.cos(theta)
            px, pz = radius * st, radius * ct
            nx, ny, nz = st, 0.0, ct
            tx, ty, tz = ct, 0.0, -st
            verts.append((px, y, pz, nx, ny, nz, tx, ty, tz, u * 2.0, v))
    for iy in range(height_segs):
        for ix in range(slices):
            a = base_side + iy * cols + ix
            b = a + 1
            c = a + cols
            d = c + 1
            indices.extend((a, c, b, b, c, d))

    # Top and bottom caps (subdivided radially for displacement support)
    for sign in (1.0, -1.0):
        y = sign * half_h
        ny = sign
        base_cap = len(verts)
        for ir in range(rings + 1):
            frac = ir / float(rings)
            rr = radius * frac
            for ix in range(cols):
                theta = (ix / float(slices)) * (2.0 * math.pi)
                st, ct = math.sin(theta), math.cos(theta)
                px, pz = rr * st, rr * ct
                u_cap = 0.5 + 0.5 * (px / radius)
                v_cap = 0.5 + 0.5 * (pz / radius) * sign
                verts.append((px, y, pz, 0.0, ny, 0.0, 1.0, 0.0, 0.0, u_cap, v_cap))
        for ir in range(rings):
            for ix in range(slices):
                a = base_cap + ir * cols + ix
                b = a + 1
                c = a + cols
                d = c + 1
                if sign > 0.0:
                    indices.extend((a, c, b, b, c, d))
                else:
                    indices.extend((a, b, c, b, d, c))

    return _pack_mesh(verts, indices)


@lru_cache(maxsize=8)
def build_mesh(shape: str) -> tuple[bytes, bytes, int]:
    """Return ``(vertex_bytes, index_bytes, index_count)`` for *shape*."""
    key = str(shape or 'plane').strip().lower()
    if key == 'rounded_cube':
        return _build_box(bevel_radius=0.16, segs=64)
    if key == 'cube':
        return _build_box(bevel_radius=0.0, segs=64)
    if key == 'sphere':
        return _build_sphere(slices=128, stacks=88)
    if key == 'rounded_cylinder':
        return _build_cylinder(bevel_radius=0.13, slices=128, height_segs=64)
    if key == 'cylinder':
        return _build_cylinder(bevel_radius=0.0, slices=128, height_segs=64)
    return _build_plane()
