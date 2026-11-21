"""
hython_ogl_render.py — standalone script executed by hython to render
OpenGL thumbnails of 3D assets.

Usage:
    hython.exe hython_ogl_render.py <manifest.json>

The manifest JSON contains:
    plugin_dir : SoulAssetBrowser root (for sys.path when loading node trees)
    jobs       : list of {asset_kind, source_path, output_path}

Builds a shared camera + OpenGL ROP once, then iterates through jobs —
loading geometry, framing, rendering, and clearing the preview subnet
between each job.  Writes a results JSON (manifest path + '.results')
mapping each output_path to "ok" or an error string.

A ``usd_prim`` job takes a different route entirely (:func:`_render_usd_prim`):
Karma, not OpenGL, because a pack card has to show its materials.
"""
import json
import math
import os
import sys

import hou


def _union_bbox(parent):
    """World-space bounds of everything displayed under *parent*, or None."""
    bbox = None
    for child in parent.children():
        try:
            cat = child.type().category().name()
            if cat == 'Sop':
                if not child.isDisplayFlagSet():
                    continue
                cb = child.geometry().boundingBox() * parent.worldTransform()
            elif cat == 'Object':
                d = child.displayNode()
                if d is not None and hasattr(d, 'geometry'):
                    cb = d.geometry().boundingBox() * child.worldTransform()
                else:
                    cb = _union_bbox(child)
            else:
                continue
            if cb is None or max(cb.sizevec()) <= 0:
                continue
            if bbox is None:
                bbox = cb
            else:
                bbox.enlargeToContain(cb)
        except Exception:
            pass
    return bbox


def _thumbnail_lights():
    return os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        'resources', 'thumbnail_lights.usda').replace('\\', '/')


def _husk():
    hfs = os.environ.get('HFS') or hou.text.expandString('$HFS')
    for name in ('husk.exe', 'husk'):
        candidate = os.path.join(hfs, 'bin', name)
        if os.path.isfile(candidate):
            return candidate
    return 'husk'


def _thumb_rop_type():
    """`flipbook` on H22+, `opengl` below it — H22 deprecates the opengl ROP and
    its Vulkan backend dies on the second render in one process (re-measured on
    22.0.429, KNOWN_ISSUES -> Thumbnails / Grid). H21 renders both, but a
    visibly different picture, so its long-standing opengl output stays put."""
    return 'flipbook' if hou.applicationVersion()[0] >= 22 else 'opengl'


def build_thumb_scene(model_file, lights=True):
    """Write the thumbnail stage for one model of a baked pack — the model's
    stand-in USD under a framed camera — and return the path of the temp
    ``.usda``. The caller deletes it.

    *lights* sublayers the Karma rig; the headless husk route needs it, the
    in-session viewport route does NOT (``lights=False``) — the Component
    Builder's own viewport thumbnail adds no lights, it frames the camera and
    lets the viewport light the model, and a sublayered dome blows a matte asset
    to flat white in the VK viewport.

    An inlined ``husd.assetutils.renderThumbnailFromFile_``, whose hardcoded far
    clip renders anything over ~2300 units black (KNOWN_ISSUES → Thumbnails /
    Grid).
    """
    import tempfile
    from pxr import Gf, Sdf, Usd, UsdGeom
    from husd import assetutils
    from husd.utils import createFramedCameraToBounds

    layer = Sdf.Layer.FindOrOpen(model_file) if model_file else None
    if layer is None or not layer.defaultPrim:
        raise RuntimeError('No model file for preview: %s' % (model_file,))

    stage = Usd.Stage.CreateInMemory()
    root_layer = stage.GetRootLayer()
    with Sdf.ChangeBlock():
        # rig first, the order the stock helper composes in (earlier is stronger)
        if lights:
            root_layer.subLayerPaths.append(_thumbnail_lights())
        root_layer.subLayerPaths.append(layer.identifier)

    prim = stage.GetPrimAtPath('/' + layer.defaultPrim)
    bounds = UsdGeom.BBoxCache(
        1.0, ['default', 'proxy', 'render', 'guide']).ComputeLocalBound(prim).GetRange()
    if bounds.IsEmpty():
        raise RuntimeError('No visible geometry to preview: %s' % (model_file,))

    cam = createFramedCameraToBounds(
        stage, bounds, assetutils.theThumbnailCameraPrimPath)
    # measured from the camera it just placed, not from a copy of its framing
    # maths, so a future change to that helper cannot silently reintroduce this
    distance = (UsdGeom.Xformable(cam).ComputeLocalToWorldTransform(
        Usd.TimeCode.EarliestTime()).ExtractTranslation()
        - bounds.GetMidpoint()).GetLength()
    reach = distance + max(bounds.GetSize()) * 2.0
    cam.GetClippingRangeAttr().Set(Gf.Vec2f(max(distance * 0.001, 1e-4), reach))

    fd, scene = tempfile.mkstemp(suffix='.usda', prefix='soul_thumb_')
    os.close(fd)
    root_layer.Export(scene)
    return scene


def _render_usd_prim(job):
    """Render one model of a baked pack with Karma, headlessly."""
    import subprocess

    model_file = job.get('model_file', '')
    scene = build_thumb_scene(model_file)
    output = job['output_path'].replace('\\', '/')
    os.makedirs(os.path.dirname(output), exist_ok=True)
    try:
        proc = subprocess.run(
            [_husk(), scene, '--renderer=Karma', '--res', '512', '512',
             '--autoheadlight', '--make-output-path', '--output', output],
            capture_output=True, text=True,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    finally:
        try:
            os.remove(scene)
        except OSError:
            pass
    if proc.returncode != 0 or not os.path.isfile(output):
        raise RuntimeError('husk failed (%s) for %s: %s' % (
            proc.returncode, model_file, (proc.stderr or '').strip()[-300:]))


def _populate(preview, asset_kind, source_path, prim_path=''):
    if asset_kind == 'model':
        geo = preview.createNode('geo', 'preview_geo')
        ext = os.path.splitext(source_path)[1].lower()
        if ext == '.abc':
            from soul_asset_browser.hou_context import make_alembic_import
            node = make_alembic_import(geo, 'preview_alembic', source_path)
        else:
            node = geo.createNode('file', 'preview_file')
            node.parm('file').set(source_path)
        out = geo.createNode('null', 'OUT')
        out.setInput(0, node)
        out.setDisplayFlag(True)
        out.setRenderFlag(True)

    elif asset_kind == 'node_tree':
        from soul_asset_browser import node_serializer
        try:
            with open(source_path, 'r', encoding='utf-8') as f:
                data = json.load(f)
        except Exception:
            data = {}
        # an Object-level container (a dragged geo node) recreates itself; nested in preview_geo, load_node_tree falls back to /obj, outside the framed preview. 'subnet' is ambiguous and stays SOP
        if data.get('mode') == 'flat':
            obj_level = data.get('source_parent_category', '') == 'Object'
        else:
            root = data.get('root_network_type', '')
            obj_level = (hou.nodeType(hou.objNodeTypeCategory(), root) is not None
                         and hou.nodeType(hou.sopNodeTypeCategory(), root) is None)
        if obj_level:
            parent = preview
        else:
            parent = preview.createNode('geo', 'preview_geo')
        node_serializer.load_node_tree(source_path, parent)
    else:
        raise ValueError('Unknown asset_kind: %s' % asset_kind)


def _publish(job):
    """A chained job publishes its own render — nothing is waiting for it."""
    target = job.get('publish_to')
    if not target:
        return
    from soul_asset_browser.hdri_preview import publish_preview
    publish_preview(job['output_path'], target, job['source_path'],
                    source_id=job.get('source_id', ''))


def _spawn_rest(manifest, manifest_path):
    import subprocess
    import tempfile
    rest = manifest.get('jobs', [])[1:]
    try:
        os.remove(manifest_path)
    except OSError:
        pass
    if not rest:
        return
    fd, path = tempfile.mkstemp(suffix='.json', prefix='soul_ogl_chain_')
    with os.fdopen(fd, 'w', encoding='utf-8') as stream:
        json.dump(dict(manifest, jobs=rest), stream)
    subprocess.Popen([sys.executable, os.path.abspath(__file__), path],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))


def _clear(preview):
    for child in list(preview.children()):
        try:
            child.destroy()
        except Exception:
            pass


def _frame_and_render(preview, cam, rop, output_path):
    try:
        preview.cook(force=True)
    except Exception:
        pass

    bbox = _union_bbox(preview)
    if bbox is None or max(bbox.sizevec()) <= 0:
        raise RuntimeError('No visible geometry to preview')

    center = bbox.center()
    sizevec = bbox.sizevec()
    radius = max(sizevec.x(), sizevec.y(), sizevec.z()) * 0.5 or 1.0

    focal = cam.parm('focal').eval()
    aperture = cam.parm('aperture').eval()
    half_fov = (aperture * 0.5) / focal
    distance = (radius * 1.6) / max(half_fov, 0.05)

    yaw = math.radians(35.0)
    pitch = math.radians(25.0)
    dx = math.sin(yaw) * math.cos(pitch)
    dy = math.sin(pitch)
    dz = math.cos(yaw) * math.cos(pitch)
    cam_pos = hou.Vector3(
        center.x() + dx * distance,
        center.y() + dy * distance,
        center.z() + dz * distance,
    )
    cam.parmTuple('t').set((cam_pos.x(), cam_pos.y(), cam_pos.z()))
    cam.parmTuple('r').set((-25.0, 35.0, 0.0))
    cam.parm('near').set(max(distance * 0.01, 0.001))
    cam.parm('far').set(distance * 10.0)

    os.makedirs(os.path.dirname(output_path), exist_ok=True)
    rop.parm('picture').set(output_path.replace('\\', '/'))
    rop.render()


def main():
    if len(sys.argv) < 2:
        print('Usage: hython hython_ogl_render.py <manifest.json>', file=sys.stderr)
        sys.exit(1)

    manifest_path = sys.argv[1]
    with open(manifest_path, 'r', encoding='utf-8') as f:
        manifest = json.load(f)

    plugin_dir = manifest.get('plugin_dir', '')
    if plugin_dir:
        pylib = os.path.join(plugin_dir, 'python3.11libs')
        if pylib not in sys.path:
            sys.path.insert(0, pylib)

    jobs = manifest.get('jobs', [])
    if not jobs:
        sys.exit(0)

    preview = cam = rop = None
    if any(job['asset_kind'] != 'usd_prim' for job in jobs):
        obj = hou.node('/obj')
        preview = obj.createNode('subnet', 'preview')
        cam = obj.createNode('cam', 'cam')
        cam.parm('focal').set(35.0)
        cam.parm('aperture').set(10.0)
        cam.parmTuple('res').set((512, 512))
        ropnet = obj.createNode('ropnet', 'ropnet')
        rop = ropnet.createNode(_thumb_rop_type(), 'ogl')
        rop.parm('camera').set('/obj/cam')
        rop.parm('scenepath').set('/obj/preview')
        rop.parmTuple('res').set((1280, 720))

    # A chained manifest renders ONE job per process and hands the rest to a
    # fresh one, so a batch survives a render that kills its process. Karma jobs
    # are exempt and arrive unchained — they render a whole pack in one process.
    chain = bool(manifest.get('chain'))
    if chain:
        jobs = jobs[:1]

    results = {}
    for job in jobs:
        out = job['output_path']
        try:
            if job['asset_kind'] == 'usd_prim':
                _render_usd_prim(job)
            else:
                _populate(preview, job['asset_kind'], job['source_path'],
                          job.get('prim_path', ''))
                _frame_and_render(preview, cam, rop, out)
            results[out] = 'ok'
            _publish(job)
        except Exception as exc:
            results[out] = str(exc)
            # chained jobs have no batch bookkeeping: without the marker an
            # unrenderable prim would re-queue on every gallery refresh
            if job.get('publish_to'):
                from soul_asset_browser.hdri_preview import _drop_fail
                _drop_fail(job['publish_to'], job.get('fail_token', ''))
        if preview is not None:
            _clear(preview)

    if chain:
        _spawn_rest(manifest, manifest_path)
        return

    # a detached batch publishes each job itself, so the results file would be
    # written for nobody — and with no caller to clean up, both files would stay
    # in the temp dir for good
    if manifest.get('detached'):
        try:
            os.remove(manifest_path)
        except OSError:
            pass
        return

    results_path = manifest_path + '.results'
    with open(results_path, 'w', encoding='utf-8') as f:
        json.dump(results, f)


if __name__ == '__main__':
    main()
