"""
geo_preview.py — render JPEG previews of 3D assets by launching hython
with a viewport render ROP in a subprocess.

Public API:
    ensure_preview(asset_kind, source_path, cache_root, ...) -> Optional[str]
    ensure_previews_batch(jobs, cache_root) -> dict[str, Optional[str]]

Cache layout (mirrors library structure for human-relinkable thumbnails):
    <cache_root>/geo_previews/vN/<library>/<relative_path>--<digest>.jpg
    <cache_root>/geo_previews/vN/<library>/<relative_path>--<digest>.jpg.meta

A JPG without valid .meta is never trusted: renders land in a temp file and
are published by hdri_preview.publish_preview only after validation.

Loose paths (no library) land under:
    <cache_root>/geo_previews/vN/_loose/<sanitized drive>/<rest>--<digest>.jpg
"""
import json
import os
import re
import subprocess
import tempfile
import time
from typing import Dict, List, Optional, Tuple

from .hdri_preview import cache_path_for as _shared_cache_path_for
from .hdri_preview import (_fail_path, _drop_fail, _meta_path, _tmp_path, _remove_quiet, fail_token,
                           _is_fresh, publish_preview, source_identity, generated_if_valid, read_meta)
from . import fs_utils

def renderer_logo_for(renderer: str) -> str:
    """Return a virtual path for the renderer logo, or empty string."""
    if not renderer:
        return ''
    from .renderer_icons import virtual_path, _ICON_CANDIDATES, _COMPOSITE_ICONS
    if renderer in _ICON_CANDIDATES or renderer in _COMPOSITE_ICONS:
        return virtual_path(renderer)
    return ''


# ---------------------------------------------------------------------------
# Cache path helpers
# ---------------------------------------------------------------------------

def cache_path_for(source_path: str, cache_root: str,
                   library_name: str = '', library_root: str = '',
                   source_id: str = '') -> str:
    """Return the JPEG path that mirrors the library layout under cache_root."""
    return _shared_cache_path_for(source_path, cache_root, library_name,
                                  library_root, subdir='geo_previews',
                                  source_id=source_id)


# ---------------------------------------------------------------------------
# Subprocess helpers
# ---------------------------------------------------------------------------

_hython_path: str = ''
_script_path: str = os.path.join(os.path.dirname(__file__), 'hython_ogl_render.py')


def _find_hython() -> str:
    global _hython_path
    if _hython_path and os.path.isfile(_hython_path):
        return _hython_path
    hfs = os.environ.get('HFS', '')
    if not hfs:
        import hou
        hfs = hou.text.expandString('$HFS')
    candidate = os.path.join(hfs, 'bin', 'hython.exe')
    if not os.path.isfile(candidate):
        candidate = os.path.join(hfs, 'bin', 'hython')
    if not os.path.isfile(candidate):
        raise FileNotFoundError('hython not found under %s/bin' % hfs)
    _hython_path = candidate
    return _hython_path


def _plugin_dir() -> str:
    d = os.environ.get('SOUL_ASSET_BROWSER')
    if d and os.path.isdir(d):
        return d
    return os.path.normpath(os.path.join(os.path.dirname(__file__), '..', '..'))


def _subprocess_env() -> dict:
    env = os.environ.copy()
    pylib = os.path.join(_plugin_dir(), 'python3.11libs')
    existing = env.get('PYTHONPATH', '')
    env['PYTHONPATH'] = pylib + os.pathsep + existing if existing else pylib
    return env


def _subprocess_kwargs() -> dict:
    kwargs = {
        'capture_output': True,
        'env': _subprocess_env(),
    }
    if os.name == 'nt':
        kwargs['creationflags'] = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
    return kwargs


def _count_rendered(jobs: List[dict]) -> int:
    """Renders already on disk — the child writes each job's output as it
    finishes, so this poll is the parent's only per-job progress signal."""
    return sum(1 for job in jobs if os.path.isfile(job['output_path']))


def _parse_obj_mesh(source_path: str, max_faces: int = 8000):
    verts, faces = [], []
    try:
        with open(source_path, 'r', encoding='utf-8', errors='ignore') as f:
            for line in f:
                if line.startswith('v '):
                    parts = line.split()
                    if len(parts) >= 4:
                        verts.append((float(parts[1]), float(parts[2]), float(parts[3])))
                elif line.startswith('f '):
                    parts = line.split()[1:]
                    idx = []
                    for p in parts:
                        raw = p.split('/')[0]
                        if raw:
                            vi = int(raw)
                            idx.append(vi - 1 if vi > 0 else len(verts) + vi)
                    for k in range(1, len(idx) - 1):
                        faces.append((idx[0], idx[k], idx[k + 1]))
                        if len(faces) >= max_faces:
                            return verts, faces
    except Exception:
        return [], []
    return verts, faces


def _extract_usd_mesh(source_path: str, max_faces: int = 8000):
    try:
        from pxr import Usd, UsdGeom
        stage = Usd.Stage.Open(source_path)
        if stage is None:
            return [], []
        verts, faces = [], []
        for prim in stage.Traverse():
            if not prim.IsA(UsdGeom.Mesh):
                continue
            mesh = UsdGeom.Mesh(prim)
            pts = mesh.GetPointsAttr().Get()
            counts = mesh.GetFaceVertexCountsAttr().Get()
            indices = mesh.GetFaceVertexIndicesAttr().Get()
            if not pts or not counts or not indices:
                continue
            xform = UsdGeom.Xformable(prim).ComputeLocalToWorldTransform(Usd.TimeCode.Default())
            base = len(verts)
            for p in pts:
                tp = xform.Transform(p)
                verts.append((float(tp[0]), float(tp[1]), float(tp[2])))
            cursor = 0
            for c in counts:
                if c >= 3 and cursor + c <= len(indices):
                    i0 = base + int(indices[cursor])
                    for k in range(1, c - 1):
                        faces.append((i0, base + int(indices[cursor + k]), base + int(indices[cursor + k + 1])))
                        if len(faces) >= max_faces:
                            return verts, faces
                cursor += c
        return verts, faces
    except Exception:
        return [], []


def _existing_blend_usd(source_path: str) -> str:
    base, _ = os.path.splitext(source_path)
    for ext in ('.usdc', '.usd', '.usda'):
        cand = base + ext
        if os.path.isfile(cand):
            return cand
    return ''


def _has_blender_converter() -> bool:
    try:
        from soul_pipeline import blend as blend_mod
        return bool(hasattr(blend_mod, 'blender_executable') and blend_mod.blender_executable())
    except Exception:
        return False


def _resolve_blend_usd(source_path: str) -> str:
    """Return an existing or freshly converted USD path for a .blend file if Blender is configured."""
    existing = _existing_blend_usd(source_path)
    if existing:
        return existing
    try:
        from soul_pipeline import blend as blend_mod
        if hasattr(blend_mod, 'cached_usd_for') and hasattr(blend_mod, 'blender_executable'):
            if blend_mod.blender_executable():
                out_usd = blend_mod.ensure_usd(source_path)
                if out_usd and os.path.isfile(out_usd):
                    return out_usd
    except Exception:
        pass
    return ''


def shared_category_spec(asset_kind: str, source_path: str, metadata: dict = None):
    """Return ``(category_key, render_kind, subtitle)`` for asset types represented
    by a single shared category icon, or ``None`` if per-asset rendering is needed."""
    ext = os.path.splitext(source_path or '')[1].lower()
    if ext == '.vdb':
        return ('vdb', 'model', 'VDB')
    if ext in ('.hda', '.hdanc', '.hdalc', '.otl', '.otlnc', '.otllc') or asset_kind == 'hda':
        return ('hda', 'hda', 'HDA')
    if asset_kind == 'preset':
        return ('preset', 'preset', 'PRESET')
    if asset_kind == 'node_tree':
        ntm = (metadata or {}).get('node_tree_meta') or {}
        if ntm.get('renderer') or ntm.get('material_flag') or ntm.get('is_material_preset'):
            return None
        return ('node', 'node_tree', 'NODE')
    if ext == '.blend':
        if not _existing_blend_usd(source_path) and not _has_blender_converter():
            return ('blend', 'model', 'BLEND')
    return None


def shared_category_path(category_key: str, cache_root: str) -> str:
    from .hdri_preview import _CACHE_KEY_VERSION
    return os.path.join(cache_root, 'shared_thumbs', 'v{}'.format(_CACHE_KEY_VERSION),
                        '{}.jpg'.format(category_key))


def is_shared_thumb_fresh(jpg_path: str) -> bool:
    if not generated_if_valid(jpg_path):
        return False
    data = read_meta(jpg_path)
    try:
        return data.get('kind') == 'shared' and int(data.get('version', 0)) >= 3
    except (TypeError, ValueError):
        return False


def existing_shared_thumb_for_entry(entry, cache_root: str) -> str:
    if not cache_root or entry is None:
        return ''
    at = getattr(entry, 'asset_type', '') or ''
    meta = getattr(entry, 'metadata', None) or {}
    src = meta.get('file') or getattr(entry, 'folder_path', '') or getattr(entry, 'name', '') or ''
    spec = shared_category_spec(at, src, meta)
    if not spec:
        return ''
    jpg = shared_category_path(spec[0], cache_root)
    return jpg if is_shared_thumb_fresh(jpg) else ''


def _extract_hou_vdb(source_path: str, max_res: int = 108):
    """Extract normalized 3D density (+ optional temperature) grids from a .vdb via hou.Geometry."""
    try:
        import hou
        import numpy as np
        g = hou.Geometry()
        g.loadFromFile(source_path)
        prims = g.prims()
        vdb_prims = [p for p in prims if p.type() == hou.primType.VDB]
        vol_prims = [p for p in prims if p.type() == hou.primType.Volume]
        if vdb_prims:
            # Prefer density-like grid if present; treat SDF grids cleanly
            names = []
            for p in vdb_prims:
                try:
                    names.append((p.attribValue('name') or '').lower())
                except Exception:
                    names.append('')
            density_idx = next((i for i, n in enumerate(names) if 'dens' in n or 'smoke' in n or 'fog' in n or 'cloud' in n), 0)
            res_max = max(max(p.resolution()) for p in vdb_prims)
            scale = max(1.0, float(res_max) / float(max_res))
            res_verb = hou.sopNodeTypeCategory().nodeVerb('vdbresample')
            res_verb.setParms({'mode': 3, 'voxelscale': scale, 'order': 1})
            g_res = hou.Geometry()
            res_verb.execute(g_res, [g])
            conv_verb = hou.sopNodeTypeCategory().nodeVerb('convertvdb')
            conv_verb.setParms({'conversion': 0})
            g_vol = hou.Geometry()
            conv_verb.execute(g_vol, [g_res])
            vol_prims = [p for p in g_vol.prims() if p.type() == hou.primType.Volume]
            if not vol_prims:
                return None, None, None
            g_use = g_vol
            density_prim = vol_prims[min(density_idx, len(vol_prims) - 1)]
        elif vol_prims:
            g_use = g
            density_prim = vol_prims[0]
        else:
            return None, None, None

        res = density_prim.resolution()
        if min(res) < 2:
            return None, None, None
        arr = np.frombuffer(density_prim.allVoxelsAsString(), dtype=np.float32).reshape((res[2], res[1], res[0]))
        if float(arr.max()) <= 1e-5 and float(arr.min()) < -1e-4:
            # Signed-distance / level-set volume: interior is negative
            arr = np.maximum(0.0, -arr)
        else:
            arr = np.maximum(0.0, arr)

        temp_arr = None
        for vp in vol_prims:
            if vp is density_prim:
                continue
            try:
                vname = (vp.attribValue('name') or '').lower()
            except Exception:
                vname = ''
            if any(k in vname for k in ('temp', 'heat', 'flame', 'burn')) and vp.resolution() == res:
                temp_arr = np.maximum(0.0, np.frombuffer(vp.allVoxelsAsString(), dtype=np.float32).reshape((res[2], res[1], res[0])))
                break

        bb = g_use.boundingBox()
        sz = bb.sizevec()
        return arr, (float(sz[0]), float(sz[1]), float(sz[2])), temp_arr
    except Exception:
        return None, None, None


def _extract_hou_mesh(source_path: str, target_tris: int = 6000):
    """Extract triangulated points & smooth vertex normals via in-memory SOP verbs."""
    try:
        import hou
        import numpy as np
        g = hou.Geometry()
        g.loadFromFile(source_path)
        if not g.prims():
            return None, None

        # Unpack packed prims (USD / Alembic / packed geo) and convert to polygons
        if any(p.type() != hou.primType.Polygon for p in g.prims()):
            unp = hou.sopNodeTypeCategory().nodeVerb('unpack')
            if unp is not None:
                unp.setParms({'limit_iterations': False})
                g_unp = hou.Geometry()
                unp.execute(g_unp, [g])
                g = g_unp
            conv = hou.sopNodeTypeCategory().nodeVerb('convert')
            if conv is not None:
                g_conv = hou.Geometry()
                conv.execute(g_conv, [g])
                g = g_conv

        div = hou.sopNodeTypeCategory().nodeVerb('divide')
        if div is not None:
            div.setParms({'numsides': 3, 'convex': 1})
            g_tri = hou.Geometry()
            div.execute(g_tri, [g])
            g = g_tri

        poly_count = sum(1 for p in g.prims() if len(p.vertices()) == 3)
        if poly_count == 0:
            return None, None
        if poly_count > target_tris:
            pr = hou.sopNodeTypeCategory().nodeVerb('polyreduce')
            if pr is not None:
                pct = max(2.0, min(100.0, 100.0 * float(target_tris) / float(poly_count)))
                pr.setParms({'percentage': pct})
                g_red = hou.Geometry()
                pr.execute(g_red, [g])
                g = g_red

        nrm = hou.sopNodeTypeCategory().nodeVerb('normal')
        if nrm is not None:
            nrm.setParms({'type': 0})
            g_nrm = hou.Geometry()
            nrm.execute(g_nrm, [g])
            g = g_nrm

        fac = hou.sopNodeTypeCategory().nodeVerb('facet')
        if fac is not None:
            fac.setParms({'unique': 1, 'remove': 1})
            g_fac = hou.Geometry()
            fac.execute(g_fac, [g])
            g = g_fac

        n_prims = len(g.prims())
        raw_p = np.frombuffer(g.pointFloatAttribValuesAsString('P'), dtype=np.float32)
        raw_n = np.frombuffer(g.pointFloatAttribValuesAsString('N'), dtype=np.float32) if g.findPointAttrib('N') is not None else None
        if len(raw_p) == n_prims * 9:
            tri_pts = raw_p.reshape((n_prims, 3, 3)).copy()
            tri_nrms = raw_n.reshape((n_prims, 3, 3)).copy() if (raw_n is not None and len(raw_n) == n_prims * 9) else None
            return tri_pts, tri_nrms

        # Mixed primitives (curves/points alongside triangles): gather valid 3-vertex polys
        all_p = raw_p.reshape((-1, 3))
        all_n = raw_n.reshape((-1, 3)) if raw_n is not None else None
        tri_pts_list = []
        tri_nrms_list = []
        for p in g.prims():
            verts = p.vertices()
            if len(verts) == 3:
                idxs = [v.point().number() for v in verts]
                tri_pts_list.append(all_p[idxs])
                if all_n is not None:
                    tri_nrms_list.append(all_n[idxs])
        if not tri_pts_list:
            return None, None
        return np.asarray(tri_pts_list, dtype=np.float32), (np.asarray(tri_nrms_list, dtype=np.float32) if tri_nrms_list else None)
    except Exception:
        return None, None


def _render_job_in_process(job: dict) -> str:
    """Render one 3D/VDB/blend/HDA/node_tree job in-process without spawning hython."""
    from . import mat_preview
    asset_kind = job.get('asset_kind', 'model')
    source_path = job.get('source_path', '')
    output_path = job.get('output_path', '')
    name = os.path.splitext(os.path.basename(source_path))[0] if source_path else asset_kind
    ext = os.path.splitext(source_path)[1].lower().lstrip('.') if source_path else ''

    effective_source = source_path
    if ext == 'blend':
        usd_cand = _resolve_blend_usd(source_path)
        if usd_cand:
            effective_source = usd_cand
            ext = os.path.splitext(usd_cand)[1].lower().lstrip('.')

    eff_ext = os.path.splitext(effective_source)[1].lower()
    if eff_ext == '.vdb':
        density_grid, bbox_sz, temp_grid = _extract_hou_vdb(effective_source)
        if density_grid is not None and mat_preview.render_vdb_volume_preview(
            density_grid, bbox_sz, output_path, temp_grid=temp_grid, size=512
        ):
            return 'ok'

    if asset_kind in ('model', 'plant') and eff_ext in (
        '.usd', '.usda', '.usdc', '.usdz', '.fbx', '.obj', '.abc',
        '.bgeo', '.sc', '.ply', '.gltf', '.glb', '.vdb',
    ):
        tri_pts, tri_nrms = _extract_hou_mesh(effective_source)
        if tri_pts is not None and mat_preview.render_mesh_preview(
            out_path=output_path, name=name, size=512,
            tri_pts=tri_pts, tri_normals=tri_nrms,
        ):
            return 'ok'
        if eff_ext == '.obj':
            verts, faces = _parse_obj_mesh(effective_source)
            if verts and faces and mat_preview.render_mesh_preview(verts, faces, output_path, name=name, size=512):
                return 'ok'
        elif eff_ext in ('.usd', '.usda', '.usdc', '.usdz'):
            verts, faces = _extract_usd_mesh(effective_source)
            if verts and faces and mat_preview.render_mesh_preview(verts, faces, output_path, name=name, size=512):
                return 'ok'

    if job.get('shared_subtitle'):
        subtitle = job['shared_subtitle']
    else:
        subtitle = ext.upper() if ext else ('NODE' if asset_kind == 'node_tree' else asset_kind.upper())
        if source_path.lower().endswith('.bgeo.sc'):
            subtitle = 'BGEO.SC'
    mat_preview.create_procedural_asset_preview(
        name=name,
        asset_kind=asset_kind,
        subtitle=subtitle,
        out_path=output_path,
        size=512,
    )
    return 'ok' if os.path.isfile(output_path) else 'failed'


def _run_batch(jobs: List[dict], abort=None, progress=None) -> dict:
    """Render preview jobs in-process across worker threads without spawning hython."""
    results = {}
    total = len(jobs)
    if total == 0:
        return results
    if total == 1:
        job = jobs[0]
        if abort is None or not abort():
            out = job.get('output_path', '')
            try:
                results[out] = _render_job_in_process(job)
            except Exception as exc:
                results[out] = str(exc) or 'error'
            if progress is not None:
                progress(1, 1)
        return results

    import threading
    from .background_jobs import run_ordered
    lock = threading.Lock()
    cancelled = abort if abort is not None else (lambda: False)
    workers = min(4, os.cpu_count() or 2)

    def _run_one(job):
        out = job.get('output_path', '')
        try:
            res = _render_job_in_process(job)
        except Exception as exc:
            res = str(exc) or 'error'
        with lock:
            results[out] = res

    for done, _err in run_ordered(jobs, _run_one, cancelled, workers=workers):
        if progress is not None:
            progress(done, total)
    return results


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

_PRIM_RENDER_VERSION = 'vp2'


def _prim_identity(usd_path: str, prim_path: str) -> str:
    return source_identity(usd_path) + '\0' + prim_path


def _prim_render_identity(usd_path: str, prim_path: str) -> str:
    """The identity a card's FRESHNESS is judged against — the plain identity
    plus the renderer version. Bump ``_PRIM_RENDER_VERSION`` whenever the look
    of a card changes: neither the pack nor its mtime moves when we change how
    we draw it, so without this every existing user keeps the cards they have
    (the pre-Karma ones being black). Kept out of :func:`prim_preview_path` on
    purpose — the file stays put and is overwritten, rather than every bump
    stranding a full set of orphans in the cache."""
    return _prim_identity(usd_path, prim_path) + '\0' + _PRIM_RENDER_VERSION


def prim_preview_path(usd_path: str, prim_path: str, cache_root: str) -> str:
    """Cache path of one component's preview inside a baked pack — the cards
    share the pack file, so the prim path is what separates their pictures."""
    if not usd_path or not cache_root:
        return ''
    return _shared_cache_path_for(usd_path, cache_root, subdir='geo_previews',
                                  source_id=_prim_identity(usd_path, prim_path))


_chains: dict = {}


def _pack_model_files(usd_path: str, prim_paths) -> dict:
    """``{prim path: its stand-in .usd}``, rewriting the pack's stand-ins when
    any is missing — a pack baked before the per-model files moved into a
    per-stem folder has them under the old flat names.

    Rewritten from the pack's OWN component list, never from *prim_paths*:
    :func:`usd_baker.write_pack_model_files` deletes any stand-in outside the
    list it is given, and callers pass only the models they still want cards
    for."""
    from . import usd_baker
    files = {p: usd_baker.pack_model_file(usd_path, p) for p in prim_paths}
    if all(os.path.isfile(f) for f in files.values()):
        return files
    from . import usd_catalog
    every = usd_catalog.pack_component_paths(usd_path) or list(prim_paths)
    written = usd_baker.write_pack_model_files(usd_path, every)
    return {p: written.get(p, files[p]) for p in prim_paths}


def queue_prim_previews(usd_path: str, prim_paths, cache_root: str) -> int:
    """Render the missing per-component previews and return how many were queued.

    GUI-only, the way the single-model USD baker makes its thumbnails: they are
    drawn from the scene viewer exactly as the Component Builder draws its own
    (:mod:`viewport_thumbs`, ~0.07s a model), and each appears in the gallery on
    the refresh after it lands. Pack baking queues these immediately; gallery and
    picker refreshes retry missing cards from old or interrupted bakes. Headless
    there is no viewer, so nothing is queued.
    A full Karma bake is deliberately NOT run as a fallback: it is slow and would
    fire silently."""
    from . import viewport_thumbs
    if not viewport_thumbs.available():
        return 0
    if not usd_path or not cache_root or not os.path.isfile(usd_path):
        return 0
    # one chain per pack: a drop mid-render forces a data-source refresh, which
    # would otherwise launch a second full chain over the same jobs
    key = os.path.normcase(os.path.abspath(usd_path))
    stamp = os.path.getmtime(usd_path)
    running = _chains.get(key)
    if running and running[0] == stamp and time.time() < running[1]:
        return 0
    wanted = []
    for prim in prim_paths:
        jpg = prim_preview_path(usd_path, prim, cache_root)
        ident = _prim_render_identity(usd_path, prim)
        if _is_fresh(jpg, usd_path, ident):
            continue
        if os.path.isfile(_fail_path(jpg)):
            # a marker from an older renderer says nothing about this one
            if fail_token(jpg) == _PRIM_RENDER_VERSION:
                continue
            _remove_quiet(_fail_path(jpg))
        wanted.append((prim, jpg, ident))
    if not wanted:
        return 0

    models = _pack_model_files(usd_path, [p for p, _, _ in wanted])
    jobs = []
    for prim, jpg, ident in wanted:
        os.makedirs(os.path.dirname(jpg), exist_ok=True)
        tmp = _tmp_path(jpg, '-%x-%d' % (int(time.time()), len(jobs)))
        _remove_quiet(tmp)
        jobs.append({'asset_kind': 'usd_prim',
                     'source_path': os.path.normpath(os.path.abspath(usd_path)),
                     'prim_path': prim, 'model_file': models.get(prim, ''),
                     'output_path': tmp, 'fail_token': _PRIM_RENDER_VERSION,
                     'publish_to': jpg, 'source_id': ident})
    if not jobs:
        return 0

    viewport_thumbs.submit(jobs)
    # measured ~0.07s a model; budget 1s each so a re-queue is not blocked long,
    # and a crashed batch (which leaves no trace) can get another go
    _chains[key] = (stamp, time.time() + min(7200.0, 60.0 + 1.0 * len(jobs)))
    return len(jobs)


def ensure_preview(asset_kind: str,
                   source_path: str,
                   cache_root: str,
                   library_name: str = '',
                   library_root: str = '',
                   force: bool = False) -> Optional[str]:
    """Render a preview JPG for *source_path* if missing/stale; return its path.

    asset_kind: 'model' or 'node_tree'.
    Returns the JPG path on success, None on any failure.
    """
    results = ensure_previews_batch(
        [(asset_kind, source_path, library_name, library_root)],
        cache_root,
        force=force,
    )
    return results.get(source_path)


def first_sequence_file(source_path: str, metadata: dict) -> str:
    members = metadata.get('members') or []
    if members:
        return members[0]
    frame_range = metadata.get('frame_range')
    if not frame_range:
        return ''
    try:
        frame = int(frame_range[0])
        return re.sub(r'\$F(\d*)(?![A-Za-z_])',
                      lambda m: str(frame).zfill(int(m.group(1) or 0)), source_path)
    except (TypeError, ValueError, IndexError):
        return ''


def _sequence_render_source(member: str, library) -> str:
    if member and not os.path.isfile(member):
        cache_enabled = getattr(library, '_cache_enabled', None)
        if cache_enabled and cache_enabled() and library.remote_reachable(cached=True):
            member = library.to_remote_path(member) or member
    if not member or fs_utils.skip_heavy_online_only(member):
        return ''
    return member


def ensure_previews_batch(
        jobs: List[Tuple[str, str, str, str]],
        cache_root: str,
        abort=None,
        progress=None,
        sequence_sources=None,
        force: bool = False,
) -> Dict[str, Optional[str]]:
    """Render preview JPGs for multiple assets in-process.

    *jobs* is a list of (asset_kind, source_path, library_name, library_root).
    *abort*: optional zero-arg callable — True cancels the running batch.
    *progress*: optional ``callable(done, total)`` over the jobs that actually
    render (a fresh preview is reported once, up front, through ``total``).
    Returns a dict mapping source_path -> jpg_path (or None on failure).
    """
    if not cache_root:
        return {}

    pending = []       # jobs to render
    out_map = {}       # tmp -> (jpg_path, source_path, source_id, render_source_id)
    shared_groups = {} # tmp -> (shared_jpg, [source_path, ...])
    queued_shared = {} # category_key -> tmp or shared_jpg
    results = {}       # source_path -> Optional[str]  (return value)

    for asset_kind, source_path, library_name, library_root in jobs:
        if asset_kind not in ('model', 'plant', 'node_tree', 'hda', 'preset'):
            results[source_path] = None
            continue

        # Share ONE generated category thumbnail across all VDBs, non-material node_trees, HDAs, presets, and unconverted .blends.
        spec = shared_category_spec(asset_kind, source_path)
        if spec is not None and source_path and (sequence_sources or {}).get(source_path) is None:
            cat_key, render_kind, subtitle = spec
            shared_jpg = shared_category_path(cat_key, cache_root)
            if cat_key in queued_shared:
                q_val = queued_shared[cat_key]
                if q_val in shared_groups:
                    shared_groups[q_val][1].append(source_path)
                else:
                    results[source_path] = q_val
                continue
            if not force and is_shared_thumb_fresh(shared_jpg):
                queued_shared[cat_key] = shared_jpg
                results[source_path] = shared_jpg
                continue
            if force:
                for sp in (shared_jpg, _meta_path(shared_jpg), _fail_path(shared_jpg)):
                    _remove_quiet(sp)
            os.makedirs(os.path.dirname(shared_jpg), exist_ok=True)
            tmp = _tmp_path(shared_jpg, '-shared-%d' % len(pending))
            _remove_quiet(tmp)
            pending.append({
                'asset_kind': render_kind,
                'source_path': '',
                'shared_subtitle': subtitle,
                'output_path': tmp,
            })
            shared_groups[tmp] = (shared_jpg, [source_path])
            queued_shared[cat_key] = tmp
            continue

        render_source = source_path
        render_source_id = ''
        sequence = (sequence_sources or {}).get(source_path)
        if sequence is not None:
            if abort is not None and abort():
                results[source_path] = None
                continue
            member, library = sequence
            render_source_id = source_identity(member, library_name, library_root)
            render_source = _sequence_render_source(member, library)
            if abort is not None and abort():
                results[source_path] = None
                continue
        if not source_path or not render_source or not os.path.exists(render_source):
            results[source_path] = None
            continue

        source_id = source_identity(source_path, library_name, library_root)
        jpg_path = cache_path_for(
            source_path, cache_root, library_name, library_root, source_id)
        if not force and _is_fresh(jpg_path, render_source, source_id, render_source_id):
            results[source_path] = jpg_path
            continue

        stale_paths = (jpg_path, _meta_path(jpg_path), _fail_path(jpg_path)) if force else (_fail_path(jpg_path),)
        for sp in stale_paths:
            _remove_quiet(sp)

        os.makedirs(os.path.dirname(jpg_path), exist_ok=True)
        tmp = _tmp_path(jpg_path, '-%d' % len(pending))   # same-key jobs in one batch (B6 collisions) must not share a temp file
        _remove_quiet(tmp)
        pending.append({
            'asset_kind':  asset_kind,
            'source_path': os.path.normpath(os.path.abspath(render_source)),
            'output_path': tmp,
        })
        out_map[tmp] = (jpg_path, source_path, source_id, render_source_id)

    if not pending:
        return results

    if progress is not None:
        progress(0, len(pending))   # the popup's real total: fresh previews never reach the child
    batch_results = _run_batch(pending, abort=abort, progress=progress)
    aborted = abort is not None and abort()

    for job in pending:
        tmp = job['output_path']
        status = batch_results.get(tmp, '')
        if tmp in shared_groups:
            shared_jpg, src_list = shared_groups[tmp]
            if (status == 'ok' or aborted) and publish_preview(
                    tmp, shared_jpg, '', kind='shared'):
                for sp in src_list:
                    results[sp] = shared_jpg
            else:
                _remove_quiet(tmp)
                for sp in src_list:
                    results[sp] = None
            continue

        jpg_path, source_path, source_id, render_source_id = out_map[tmp]

        # A killed child writes no results file, so every job reads as failed —
        # but jobs that finished before the cancel did leave a complete JPEG in
        # their tmp path, and publish_preview validates it. Keep those.
        if (status == 'ok' or aborted) and publish_preview(
                tmp, jpg_path, job['source_path'], source_id=source_id,
                render_source_id=render_source_id):
            results[source_path] = jpg_path
        else:
            _remove_quiet(tmp)
            if not aborted:
                # No fail marker on a cancelled batch — unrendered jobs must retry.
                _drop_fail(jpg_path)
            results[source_path] = None

    return results
