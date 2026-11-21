"""In-session pack-card thumbnails, rendered the way the Component Builder
renders its own: ``husd.assetutils.saveThumbnailFromViewer`` on the scene
viewer, which is all ``componentoutput``'s "Generate Thumbnail" button does.

The grab is ~0.07s per model. It needs a GUI session and the main thread, so the
queue is drained one model per event-loop tick and the viewport is handed back
when it empties. The pack bake submits the queue; gallery and picker refreshes
retry missing cards. Headless there is no viewer and nothing is queued (see
:func:`geo_preview.queue_prim_previews`); there is no silent Karma bake.

No light rig: the Component Builder's own viewport thumbnail adds none —
``husd.assetutils.saveThumbnailFromViewer`` just flipbooks the viewport (its
headlight), so this matches it and lets the viewport light the model.
"""
import os

import hou

try:
    from PySide6.QtCore import QTimer
except ImportError:
    from PySide2.QtCore import QTimer

_queue = []
_running = False
_state = None
_suspend_depth = 0
_scheduled = False


def available() -> bool:
    if not hou.isUIAvailable():
        return False
    try:
        import toolutils
        return toolutils.sceneViewer() is not None
    except Exception:
        return False


def submit(jobs) -> None:
    """Queue ``usd_prim`` jobs for the viewport. Safe to call while a batch is
    already draining — the jobs join it rather than starting a second run."""
    _queue.extend(jobs)
    _start()


def _start():
    global _running, _scheduled
    if not _queue or _suspend_depth:
        return
    _running = True
    if not _scheduled:
        _scheduled = True
        QTimer.singleShot(0, _tick)


def suspend() -> None:
    global _suspend_depth, _running
    _suspend_depth += 1
    if _suspend_depth == 1:
        _release()
        _running = False


def resume() -> None:
    global _suspend_depth
    if _suspend_depth:
        _suspend_depth -= 1
    _start()


def _viewer():
    import toolutils
    return toolutils.sceneViewer()


def _acquire():
    """Take the viewport over: a sublayer LOP to point at each model's stage,
    with everything we disturb stashed for :func:`_restore`. Transactional — if
    any step fails part-way it restores what it already changed and re-raises, so
    a caller never inherits a half-taken-over viewport."""
    sv = _viewer()
    vp = sv.curViewport()
    stage = hou.node('/stage')
    state = {
        'sv': sv,
        'node': None,
        'pwd': sv.pwd(),
        'display': stage.displayNode(),
        'camera_path': vp.cameraPath(),
        'camera': vp.defaultCamera().stash(),
        'delegate': None,
    }
    try:
        node = stage.createNode('sublayer', 'soul_thumbnail_preview')
        node.parm('num_files').set(1)
        state['node'] = node
        # setPwd FIRST: the delegate calls below only work on a scene-graph view,
        # and the user may be looking at OBJ/SOP geometry when the gallery
        # refreshes — reading the delegate before this raises and drops the batch
        sv.setPwd(stage)
        node.setDisplayFlag(True)
        # force Houdini VK: textured and fast, and never trips a renderer licence
        # or a slow progressive Karma grab if the user was on another delegate
        state['delegate'] = sv.currentHydraRenderer()
        if state['delegate'] != 'Houdini VK':
            sv.setHydraRenderer('Houdini VK')
        state['show_render'] = sv.showingRenderPurpose()
        state['show_proxy'] = sv.showingProxyPurpose()
        sv.showRenderPurpose(True)
        sv.showProxyPurpose(False)
        # showMaterials is stored per Hydra renderer, so this must be read
        # AFTER the delegate switch: the user's own delegate can show
        # materials while the VK copy is off, greying every card invisibly
        state['show_materials'] = None
        if hasattr(sv, 'showingMaterials'):
            state['show_materials'] = sv.showingMaterials()
            sv.showMaterials(True)
    except Exception:
        _restore(state)
        raise
    return state


def _restore(state):
    """Undo the takeover, but touch only state we still own — the batch yields
    once per model, so the user may have changed the pwd, camera, delegate or
    display node mid-drain, and those later choices must win over ours."""
    from husd import assetutils
    sv = state['sv']
    node = state.get('node')
    node_path = node.path() if node is not None else None
    stage = hou.node('/stage')
    try:
        vp = sv.curViewport()
        # a guarded read: if the user has navigated to a non-scene-graph view
        # mid-drain, currentHydraRenderer raises — skip the delegate restore
        # without aborting the pwd/camera/display restores below
        try:
            cur_delegate = sv.currentHydraRenderer()
        except Exception:
            cur_delegate = None
        cur_materials = None
        if cur_delegate is not None and hasattr(sv, 'showingMaterials'):
            try:
                cur_materials = sv.showingMaterials()
            except Exception:
                cur_materials = None
        if cur_delegate == 'Houdini VK':
            try:
                cur_render = sv.showingRenderPurpose()
                cur_proxy = sv.showingProxyPurpose()
                if state.get('show_render') is False and cur_render:
                    sv.showRenderPurpose(False)
                if state.get('show_proxy') is True and not cur_proxy:
                    sv.showProxyPurpose(True)
            except Exception:
                pass
        # showMaterials answers for the CURRENT renderer — restore only while
        # VK is still the delegate, or the stashed VK value lands on whatever
        # renderer the user switched to mid-drain
        if (state.get('show_materials') is False and cur_delegate == 'Houdini VK'
                and cur_materials):
            sv.showMaterials(False)
        if (state.get('delegate') and state['delegate'] != 'Houdini VK'
                and cur_delegate == 'Houdini VK'):
            sv.setHydraRenderer(state['delegate'])
        if vp.cameraPath() == assetutils.theThumbnailCameraPrimPath:
            if state['camera_path']:
                vp.setCameraPath(state['camera_path'])
            else:
                vp.setDefaultCamera(state['camera'])
        # restore the display node before the pwd move, while our node is still
        # the one displayed under the stage we parked on
        disp = stage.displayNode()
        if (state['display'] is not None and node_path is not None
                and disp is not None and disp.path() == node_path):
            state['display'].setDisplayFlag(True)
        if state['pwd'] is not None and sv.pwd() == stage:
            sv.setPwd(state['pwd'])
    except Exception:
        pass
    if node is not None:
        try:
            node.destroy()
        except Exception:
            pass


def _release():
    global _state
    state, _state = _state, None
    if state is not None:
        _restore(state)


def _render(job, state):
    from husd import assetutils
    from . import hython_ogl_render

    # match the Component Builder: saveThumbnailFromViewer adds no lights, it
    # flipbooks the viewport as-is — so no rig here either
    scene = hython_ogl_render.build_thumb_scene(job.get('model_file', ''),
                                                lights=False)
    try:
        state['node'].parm('filepath1').set(scene)
        # set the camera on the ACQUIRED viewer, not whatever toolutils resolves
        # now — the user may have focused another Scene Viewer mid-drain, and the
        # grab below captures state['sv']
        state['sv'].curViewport().setCamera(assetutils.theThumbnailCameraPrimPath)
        output = job['output_path'].replace('\\', '/')
        os.makedirs(os.path.dirname(output), exist_ok=True)
        assetutils.saveThumbnailFromViewer(
            sceneviewer=state['sv'], output=output,
            croptocamera=True, res=(512, 512))
        if not os.path.isfile(output):
            raise RuntimeError('viewport wrote no thumbnail: %s' % (output,))
    finally:
        try:
            os.remove(scene)
        except OSError:
            pass


def _tick():
    global _running, _state, _scheduled
    _scheduled = False
    if _suspend_depth:
        _release()
        _running = False
        return
    rearm = True
    with hou.undos.disabler():
        if not _queue:
            _release()
            _running = False
            rearm = False
        else:
            job = _queue.pop(0)
            if _state is None:
                try:
                    _state = _acquire()
                except Exception:
                    # cannot take the viewport over (a closed scene view, a
                    # locked stage): drop the batch, a later refresh retries —
                    # never a silent Karma bake, and don't mark the models
                    # failed, they are renderable, just not right now
                    _queue[:] = []
                    _running = False
                    rearm = False
            if rearm:
                try:
                    _render(job, _state)
                except Exception:
                    # without a marker an unrenderable model re-queues on every
                    # gallery refresh
                    from .hdri_preview import _drop_fail
                    if job.get('publish_to'):
                        _drop_fail(job['publish_to'], job.get('fail_token', ''))
                else:
                    from .hdri_preview import publish_preview
                    if job.get('publish_to'):
                        publish_preview(job['output_path'], job['publish_to'],
                                        job['source_path'],
                                        source_id=job.get('source_id', ''))
    if rearm:
        _scheduled = True
        QTimer.singleShot(0, _tick)
