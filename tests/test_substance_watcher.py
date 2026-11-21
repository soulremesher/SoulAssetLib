import os
from pathlib import Path
import tempfile
import time
import unittest
import zipfile

from PySide6.QtWidgets import QApplication

from soul_asset_browser.asset_tree import AssetNavTree
from soul_asset_browser.hython_sbsar_export import map_plane_to_channel
from soul_asset_browser.libraries.base import AssetEntry
from soul_asset_browser.libraries.user import UserLibraryProvider, _detect_channel_prefix_res
from soul_asset_browser.substance_watcher import (
    SubstanceDownloadWatcher,
    ingest_substance_download,
    is_partial_download,
    resolve_downloads_dir,
)


def _app():
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


class TestSubstanceWatcher(unittest.TestCase):
    def setUp(self):
        _app()
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def test_resolve_downloads_dir_portable_and_custom(self):
        auto_dir = resolve_downloads_dir('')
        self.assertTrue(bool(auto_dir))
        self.assertTrue(os.path.isabs(auto_dir))
        custom = resolve_downloads_dir(os.path.join(self.root, 'CustomDownloads'))
        self.assertEqual(os.path.normcase(custom), os.path.normcase(os.path.join(self.root, 'CustomDownloads')))

    def test_channel_parser_preserves_pbr_grouping_with_substance_suffix(self):
        self.assertEqual(_detect_channel_prefix_res('brick_diff_4k'), ('basecolor', 'brick', '4K'))
        self.assertEqual(
            _detect_channel_prefix_res('brick_diff_4k_substance'),
            ('basecolor', 'brick_substance', '4K'),
        )
        self.assertEqual(
            _detect_channel_prefix_res('brick_rough_4k_substance2'),
            ('roughness', 'brick_substance2', '4K'),
        )

    def test_direct_models_exr_sbs_scrap_and_sbsar_export(self):
        models_dir = os.path.join(self.root, 'Models')
        hdris_dir = os.path.join(self.root, 'HDRIs')
        sub_dir = os.path.join(self.root, 'Substances')
        for d in (models_dir, hdris_dir, sub_dir):
            os.makedirs(d, exist_ok=True)

        self.assertEqual(map_plane_to_channel('baseColor'), 'basecolor')
        self.assertEqual(map_plane_to_channel('normal'), 'normal')
        self.assertEqual(map_plane_to_channel('roughness'), 'roughness')
        self.assertEqual(map_plane_to_channel('metallic'), 'metalness')
        self.assertEqual(map_plane_to_channel('height'), 'displacement')
        self.assertEqual(map_plane_to_channel('ambientOcclusion'), 'ao')

        # Direct .usd and .fbx model downloads route to Models/
        direct_usd = os.path.join(self.root, 'statue.usd')
        direct_fbx = os.path.join(self.root, 'table.fbx')
        Path(direct_usd).write_bytes(b'#usda 1.0')
        Path(direct_fbx).write_bytes(b'Kaydara FBX')
        self.assertEqual(ingest_substance_download(direct_usd, {'substance_models_dir': models_dir})['kind'], 'model')
        self.assertEqual(ingest_substance_download(direct_fbx, {'substance_models_dir': models_dir})['kind'], 'model')
        self.assertEqual(sorted(os.listdir(models_dir)), ['statue.usd', 'table.fbx'])

        # Direct .exr HDRI download routes to HDRIs/
        direct_exr = os.path.join(self.root, 'outdoor_color.exr')
        Path(direct_exr).write_bytes(b'exr_standalone')
        res_exr = ingest_substance_download(direct_exr, {'substance_hdris_dir': hdris_dir})
        self.assertEqual(res_exr['status'], 'imported')
        self.assertEqual(res_exr['kind'], 'hdri')
        self.assertEqual(os.listdir(hdris_dir), ['outdoor_color.exr'])

        # .sbs, .zip, partials, and executables are skipped/rejected
        self.assertTrue(is_partial_download('foo.sbsar.crdownload'))
        sbs_file = os.path.join(self.root, 'source.sbs')
        Path(sbs_file).write_bytes(b'<package/>')
        self.assertEqual(ingest_substance_download(sbs_file, {'substance_textures_dir': sub_dir})['status'], 'skipped')

        zip_file = os.path.join(self.root, 'ignored.zip')
        with zipfile.ZipFile(zip_file, 'w') as zf:
            zf.writestr('a.png', b'png')
        self.assertEqual(ingest_substance_download(zip_file, {'substance_textures_dir': sub_dir})['status'], 'skipped')

        exe_file = os.path.join(self.root, 'evil.exe')
        Path(exe_file).write_bytes(b'MZ')
        self.assertEqual(ingest_substance_download(exe_file, {'substance_textures_dir': sub_dir})['status'], 'rejected')

        # .sbsar moves/copies directly to Substances/ on download (fast; user bakes manually in Inspector)
        sbsar_file = os.path.join(self.root, 'oak_bark.sbsar')
        Path(sbsar_file).write_bytes(b'SBSAR_DATA')

        prefs = {
            'substance_textures_dir': sub_dir,
            'substance_preferred_maps': ['basecolor', 'normal', 'roughness'],
        }
        res_s1 = ingest_substance_download(sbsar_file, prefs)
        self.assertEqual(res_s1['status'], 'imported')
        self.assertEqual(res_s1['kind'], 'sbsar')
        self.assertEqual(os.listdir(sub_dir), ['oak_bark.sbsar'])

        res_s2 = ingest_substance_download(sbsar_file, prefs)
        self.assertEqual(res_s2['status'], 'imported')
        self.assertEqual(res_s2['kind'], 'sbsar')
        self.assertEqual(sorted(os.listdir(sub_dir)), ['oak_bark.sbsar', 'oak_bark_substance.sbsar'])

        # Verify UserLibraryProvider scans .sbsar as asset_type='sbsar' with 'sbsar' tag
        prov = UserLibraryProvider('TestLib', sub_dir)
        sbsar_entries = {e.name: e for e in prov.scan() if e.asset_type == 'sbsar'}
        self.assertIn('oak_bark', sbsar_entries)
        self.assertIn('oak_bark_substance', sbsar_entries)
        self.assertEqual(sbsar_entries['oak_bark'].metadata.get('tags'), 'sbsar')

    def test_sbsar_badge_thumb_inspector_parms_and_manual_bake(self):
        from PySide6.QtGui import QImage
        from soul_asset_browser.asset_grid import _TYPE_LABELS as GRID_TYPE_LABELS
        from soul_asset_browser.asset_tree import _TYPE_LABELS as TREE_TYPE_LABELS
        from soul_asset_browser.main_panel import _SBSAR_ICON, _default_virtual_preview
        from soul_asset_browser.preview_panel import PreviewPanel
        from soul_asset_browser.sbsar_editor import SbsarEditorDialog, render_flat_material_qimage
        from soul_asset_browser.substance_watcher import bake_sbsar_into_folder

        self.assertEqual(GRID_TYPE_LABELS.get('sbsar'), 'SBSAR')
        self.assertEqual(TREE_TYPE_LABELS.get('sbsar'), 'SBSAR')
        self.assertTrue(os.path.isfile(_SBSAR_ICON))

        sub_dir = os.path.join(self.root, 'Substances')
        os.makedirs(sub_dir, exist_ok=True)
        sbsar_file = os.path.join(sub_dir, 'oak_bark.sbsar')
        Path(sbsar_file).write_bytes(b'SBSAR_DATA')

        entry = AssetEntry(
            name='oak_bark',
            asset_type='sbsar',
            folder_path=sub_dir,
            library='TestLib',
            metadata={'file': sbsar_file, 'tags': 'sbsar'},
        )
        self.assertEqual(_default_virtual_preview(entry), _SBSAR_ICON)

        # Inspector stays compact with Edit & Bake SBSAR button + Quick Bake
        panel = PreviewPanel()
        panel.set_sbsar_default_maps(['basecolor', 'normal', 'roughness'])
        panel.set_entry(entry)
        self.assertFalse(panel._sbsar_wrap.isHidden())
        edit_emitted = []
        panel.sbsar_edit_requested.connect(lambda e: edit_emitted.append(e))
        panel._on_sbsar_edit_clicked()
        self.assertEqual(len(edit_emitted), 1)

        # Floating SbsarEditorDialog hosts exposed parms + live 3D/2D preview + Bake
        dlg = SbsarEditorDialog(default_maps=['basecolor', 'normal', 'roughness', 'ao', 'emissive'])
        try:
            dlg._client.request_load = lambda _p: None
            dlg._client.request_preview = lambda *_a, **_kw: None
            dlg.open_entry(entry)

            sample_specs = [
                {'name': 'grp_main', 'label': 'Main', 'kind': 'folder'},
                {'name': 'roughness_shift', 'label': 'Roughness Shift', 'kind': 'float', 'default': 0.0, 'min': -1.0, 'max': 1.0},
                {'name': 'randomseed', 'label': 'Random Seed', 'kind': 'int', 'default': 0, 'min': 0, 'max': 99999},
                {'name': 'use_moss', 'label': 'Add Moss', 'kind': 'toggle', 'default': False},
                {'name': 'pattern', 'label': 'Pattern', 'kind': 'menu', 'default': '0', 'menu_items': ['0', '1'], 'menu_labels': ['A', 'B']},
                {'name': 'tint_color', 'label': 'Tint Color', 'kind': 'color', 'default': [0.5, 0.4, 0.3]},
            ]
            dlg._on_parms_loaded(sbsar_file, sample_specs, ['basecolor', 'normal', 'roughness'], '')
            self.assertTrue(dlg._map_checks['basecolor'].isChecked())
            self.assertTrue(dlg._map_checks['basecolor'].isEnabled())
            self.assertFalse(dlg._map_checks['ao'].isChecked())
            self.assertFalse(dlg._map_checks['ao'].isEnabled())
            self.assertFalse(dlg._map_checks['emissive'].isChecked())
            self.assertFalse(dlg._map_checks['emissive'].isEnabled())
            self.assertIn('roughness_shift', dlg._parm_widgets)
            self.assertIn('randomseed', dlg._parm_widgets)
            self.assertIn('tint_color', dlg._parm_widgets)
            self.assertIn('combined', dlg._channel_btns)
            self.assertIn('basecolor', dlg._channel_btns)
            from soul_asset_browser.theme import theme as _sal_theme
            self.assertIn('QPushButton:checked', dlg._channel_btns['combined'].styleSheet())
            self.assertIn(_sal_theme.accent, dlg._channel_btns['combined'].styleSheet())
            self.assertTrue(dlg._channel_btns['combined'].isChecked())
            from soul_asset_browser.sbsar_editor import _PREVIEW_RES_PX
            self.assertEqual(_PREVIEW_RES_PX, 1024)
            self.assertEqual([dlg._preview_res_combo.itemData(i) for i in range(dlg._preview_res_combo.count())], [256, 512, 1024])
            self.assertEqual(dlg._preview_res_combo.currentData(), 1024)
            import time as _t_mesh
            from soul_asset_browser.sbsar_meshes import SURFACE_CHOICES as _SURFS, build_mesh as _build_mesh
            _build_mesh.cache_clear()
            t_mesh0 = _t_mesh.perf_counter()
            tri_counts = {}
            for skey, _slbl in _SURFS:
                vb, ib, cnt = _build_mesh(skey)
                self.assertGreater(len(vb), 0)
                self.assertGreater(len(ib), 0)
                self.assertEqual(len(vb) % 44, 0)
                self.assertEqual(cnt * 4, len(ib))
                tri_counts[skey] = cnt // 3
            self.assertLess(_t_mesh.perf_counter() - t_mesh0, 0.5)
            self.assertGreaterEqual(tri_counts['rounded_cube'], 40000)
            self.assertGreaterEqual(tri_counts['sphere'], 20000)
            self.assertGreaterEqual(tri_counts['rounded_cylinder'], 20000)
            self.assertEqual([dlg._surface_combo.itemData(i) for i in range(dlg._surface_combo.count())], [k for k, _ in _SURFS])
            self.assertGreaterEqual(dlg._env_combo.count(), 6)
            self.assertFalse(dlg._disp_spin.isEnabled())
            dlg._surface_combo.setCurrentIndex(dlg._surface_combo.findData('sphere'))
            self.assertEqual(dlg._canvas._surface, 'sphere')
            self.assertTrue(dlg._disp_spin.isEnabled())
            dlg._env_combo.setCurrentIndex(2)
            self.assertEqual(dlg._canvas._env_id, 2)
            dlg._exp_spin.setValue(0.6)
            self.assertAlmostEqual(dlg._canvas._exposure, 0.6, places=2)
            dlg._disp_spin.setValue(0.08)
            self.assertAlmostEqual(dlg._canvas._disp_scale, 0.08, places=3)
            dlg._surface_combo.setCurrentIndex(dlg._surface_combo.findData('plane'))
            self.assertFalse(dlg._disp_spin.isEnabled())

            # Generate tiny 64x64 preview textures (including 16-bit RGBA64 / Grayscale16 like rop_comp) and verify GL + 2D + CPU fallback
            bc_png = os.path.join(self.root, 'prev_bc.png')
            n_png = os.path.join(self.root, 'prev_n.png')
            r_png = os.path.join(self.root, 'prev_r.png')
            for path, qfmt, col in (
                (bc_png, QImage.Format.Format_RGB888, 0xB07040),
                (n_png, QImage.Format.Format_RGBA64, 0x8080FF),
                (r_png, QImage.Format.Format_Grayscale16, 0x606060),
            ):
                im = QImage(64, 64, qfmt)
                im.fill(col)
                im.save(path)
            try:
                from PySide6.QtCore import Qt as _QtW
                self.assertTrue(bool(dlg.windowFlags() & _QtW.WindowType.WindowMaximizeButtonHint))
            except Exception:
                pass
            dlg.showMaximized()
            self.assertTrue(dlg.isMaximized())
            dlg._on_preview_ready(sbsar_file, {'basecolor': bc_png, 'normal': n_png, 'roughness': r_png}, 95.0, '')
            self.assertTrue(dlg._env_bar.isVisible())
            dlg._select_preview_mode('basecolor')
            self.assertEqual(dlg._canvas._mode, 'basecolor')
            self.assertFalse(dlg._env_bar.isVisible())
            self.assertTrue(dlg._channel_btns['basecolor'].isChecked())
            self.assertFalse(dlg._channel_btns['combined'].isChecked())
            if dlg._canvas._gl_view is not None:
                self.assertFalse(dlg._canvas._gl_view.isVisible())
            dlg._select_preview_mode('combined')
            self.assertTrue(dlg._env_bar.isVisible())
            if dlg._canvas._gl_view is not None:
                fb = dlg._canvas._gl_view.grabFramebuffer()
                px = fb.pixelColor(fb.width() // 2, fb.height() // 2)
                self.assertGreater(px.red() + px.green() + px.blue(), 120)

                # Infinite HDRI light rotation (no caps) + MMB pan on Plane & 3D
                try:
                    from PySide6.QtCore import Qt as _Qt, QPointF as _QPF, QEvent as _QEv
                    from PySide6.QtGui import QMouseEvent as _QME
                except ImportError:
                    from PySide2.QtCore import Qt as _Qt, QPointF as _QPF, QEvent as _QEv
                    from PySide2.QtGui import QMouseEvent as _QME

                def _send_mouse(ev_type, x, y, btn, btns=None):
                    ev = _QME(ev_type, _QPF(x, y), btn, btns if btns is not None else btn, _Qt.KeyboardModifier.NoModifier)
                    if ev_type == _QEv.Type.MouseButtonPress:
                        dlg._canvas.mousePressEvent(ev)
                    elif ev_type == _QEv.Type.MouseMove:
                        dlg._canvas.mouseMoveEvent(ev)
                    elif ev_type == _QEv.Type.MouseButtonRelease:
                        dlg._canvas.mouseReleaseEvent(ev)
                    elif ev_type == _QEv.Type.MouseButtonDblClick:
                        dlg._canvas.mouseDoubleClickEvent(ev)

                # Drag HDRI infinitely far horizontally and vertically on Plane
                _send_mouse(_QEv.Type.MouseButtonPress, 100, 100, _Qt.MouseButton.LeftButton)
                _send_mouse(_QEv.Type.MouseMove, 1400, -1000, _Qt.MouseButton.LeftButton)
                _send_mouse(_QEv.Type.MouseButtonRelease, 1400, -1000, _Qt.MouseButton.LeftButton)
                self.assertGreater(dlg._canvas._light_yaw, 10.0)
                self.assertGreater(dlg._canvas._light_pitch, 10.0)
                self.assertEqual(dlg._canvas._gl_view._light_x, dlg._canvas._light_yaw)
                self.assertEqual(dlg._canvas._gl_view._light_y, dlg._canvas._light_pitch)

                # MMB pan on Plane at 1.0x zoom
                _send_mouse(_QEv.Type.MouseButtonPress, 120, 120, _Qt.MouseButton.MiddleButton)
                _send_mouse(_QEv.Type.MouseMove, 200, 160, _Qt.MouseButton.MiddleButton)
                _send_mouse(_QEv.Type.MouseButtonRelease, 200, 160, _Qt.MouseButton.MiddleButton)
                self.assertNotAlmostEqual(dlg._canvas._pan_x, 0.0, places=3)
                self.assertNotAlmostEqual(dlg._canvas._pan_y, 0.0, places=3)

                # MMB pan on 3D Sphere moves _cam_target, double-click resets
                dlg._surface_combo.setCurrentIndex(dlg._surface_combo.findData('sphere'))
                _send_mouse(_QEv.Type.MouseButtonPress, 150, 150, _Qt.MouseButton.MiddleButton)
                _send_mouse(_QEv.Type.MouseMove, 230, 190, _Qt.MouseButton.MiddleButton)
                _send_mouse(_QEv.Type.MouseButtonRelease, 230, 190, _Qt.MouseButton.MiddleButton)
                self.assertGreater(sum(abs(v) for v in dlg._canvas._cam_target), 0.05)
                _send_mouse(_QEv.Type.MouseButtonDblClick, 150, 150, _Qt.MouseButton.LeftButton)
                self.assertEqual(dlg._canvas._cam_target, [0.0, 0.0, 0.0])
                self.assertEqual(dlg._canvas._pan_x, 0.0)
                dlg._surface_combo.setCurrentIndex(dlg._surface_combo.findData('plane'))

                dlg._canvas._gl_view._fail_gl('test fallback')
                self.assertTrue(dlg._canvas._gl_disabled)
                self.assertFalse(dlg._canvas._gl_view.isVisible())
            self.assertFalse(dlg._canvas._combined_image.isNull())
            flat = render_flat_material_qimage(dlg._canvas._tex_arrays, light_yaw=0.6, light_pitch=0.4, tiling=2.0)
            self.assertFalse(flat.isNull())

            # Modify parms and emit bake_requested
            dlg._parm_widgets['roughness_shift'][2](0.35)
            dlg._parm_widgets['tint_color'][2]([0.8, 0.2, 0.1])
            dlg._res_combo.setCurrentText('4K')
            dlg._variant_edit.setText('worn')

            emitted = []
            dlg.bake_requested.connect(lambda e, opts: emitted.append((e, opts)))
            dlg._on_bake_clicked()
            self.assertEqual(len(emitted), 1)
            bake_opts = emitted[0][1]
            self.assertEqual(bake_opts['resolution'], '4K')
            self.assertEqual(bake_opts['variant'], 'worn')
            self.assertEqual(bake_opts['maps'], ['basecolor', 'normal', 'roughness'])
            self.assertAlmostEqual(bake_opts['parm_overrides']['roughness_shift'], 0.35, places=3)
            self.assertAlmostEqual(bake_opts['parm_overrides']['tint_color'][0], 0.8, places=3)
        finally:
            dlg.shutdown()
            dlg.close()

        # Verify default bake + versioned bake group under ONE 'oak_bark' PBR asset with sidebar Versions
        from soul_asset_browser.libraries.base import paths_held_by_others
        from soul_asset_browser.preview_panel import delete_version_from_entry

        def _make_fake_exporter(ver_tag=''):
            def _fake_exporter(spath, staging, res, maps):
                out = []
                for m in maps:
                    suf = f'__var_{ver_tag}' if ver_tag else ''
                    p = Path(staging) / f'oak_bark_{m}_{res.lower()}{suf}.png'
                    p.write_bytes(b'png')
                    out.append(str(p))
                return out
            return _fake_exporter

        baked_def = bake_sbsar_into_folder(
            sbsar_file,
            sub_dir,
            preferred_res='2K',
            preferred_maps=bake_opts['maps'],
            sbsar_exporter=_make_fake_exporter(''),
        )
        baked_worn = bake_sbsar_into_folder(
            sbsar_file,
            sub_dir,
            preferred_res='4K',
            preferred_maps=bake_opts['maps'],
            parm_overrides=bake_opts['parm_overrides'],
            variant_suffix='worn',
            sbsar_exporter=_make_fake_exporter('worn'),
        )
        self.assertEqual(len(baked_def), 3)
        self.assertEqual(len(baked_worn), 3)

        prov = UserLibraryProvider('TestLib', sub_dir)
        scanned = prov.scan()
        by_type = [(e.name, e.asset_type) for e in scanned]
        self.assertIn(('oak_bark', 'sbsar'), by_type)
        self.assertIn(('oak_bark', 'pbr'), by_type)
        self.assertEqual(len([e for e in scanned if e.asset_type == 'pbr']), 1)

        sbsar_scanned = next(e for e in scanned if e.asset_type == 'sbsar')
        pbr_scanned = next(e for e in scanned if e.asset_type == 'pbr')
        self.assertEqual(pbr_scanned.metadata.get('resolutions'), ['4K · worn', '2K'])

        # Deleting the PBR material must NEVER delete the same-named oak_bark.sbsar!
        held = paths_held_by_others(scanned, [pbr_scanned])
        self.assertIn(os.path.normcase(os.path.normpath(sbsar_file)), held)

        # Sidebar Versions list shows both PBR versions and supports switching + per-version deletion
        panel.set_entry(pbr_scanned)
        self.assertFalse(panel._versions_wrap.isHidden())
        self.assertTrue(panel._res_combo.isHidden())
        self.assertEqual(panel._versions_list.count(), 2)
        self.assertEqual(panel._versions_list.item(0).text(), '4K · worn')
        self.assertEqual(panel._versions_list.item(1).text(), '2K')
        panel._versions_list.setCurrentRow(1)
        self.assertEqual(pbr_scanned.metadata.get('selected_resolution'), '2K')

        trashed = []
        del_worn = delete_version_from_entry(pbr_scanned, '4K · worn', trash_fn=lambda p: trashed.append(p))
        self.assertEqual(len(del_worn), 3)
        self.assertEqual(pbr_scanned.metadata.get('resolutions'), ['2K'])
        self.assertTrue(os.path.isfile(sbsar_file))

    def test_nav_tree_and_watcher_only_tracks_sbsar_fbx_usd_exr(self):
        tree = AssetNavTree()
        tree._rebuild([])
        self.assertFalse(tree.select_first_library())
        started = []
        tree.substance_requested.connect(lambda: started.append(True))

        sub_item = tree.topLevelItem(tree.topLevelItemCount() - 1)
        self.assertEqual(sub_item.text(0), 'Substance 3D Assets')
        tree._on_item_clicked(sub_item, 0)
        tree._on_item_clicked(sub_item, 0)
        self.assertEqual(len(started), 1)
        tree.set_substance_watching(True)
        self.assertIn('Watching', sub_item.text(0))
        self.assertEqual(sub_item.childCount(), 0)
        tree.set_substance_watching(False)
        self.assertEqual(sub_item.text(0), 'Substance 3D Assets')

        watch_dir = os.path.join(self.root, 'Downloads')
        dest_hdri = os.path.join(self.root, 'OutHdri')
        dest_models = os.path.join(self.root, 'OutModels')
        for d in (watch_dir, dest_hdri, dest_models):
            os.makedirs(d, exist_ok=True)

        # Pre-existing file must NOT be imported when watching starts
        old_exr = os.path.join(watch_dir, 'old.exr')
        Path(old_exr).write_bytes(b'old_exr')
        os.utime(old_exr, (time.time() - 60, time.time() - 60))

        watcher = SubstanceDownloadWatcher()
        imported_events = []
        watcher.assets_imported.connect(lambda res: imported_events.append(res))
        ok, _msg = watcher.start(lambda: {
            'substance_watch_dir': watch_dir,
            'substance_hdris_dir': dest_hdri,
            'substance_models_dir': dest_models,
        })
        self.assertTrue(ok)
        self.assertTrue(watcher.is_watching())

        # .zip must NOT be watched/imported anymore; .exr, .fbx, .usd MUST be imported
        ignored_zip = os.path.join(watch_dir, 'ignored.zip')
        with zipfile.ZipFile(ignored_zip, 'w') as zf:
            zf.writestr('foo.fbx', b'fbx')
        new_exr = os.path.join(watch_dir, 'sky.exr')
        new_fbx = os.path.join(watch_dir, 'prop.fbx')
        new_usd = os.path.join(watch_dir, 'hero.usd')
        for p, data in ((new_exr, b'exr'), (new_fbx, b'fbx'), (new_usd, b'usd')):
            Path(p).write_bytes(data)

        watcher._scan_watch_dir()
        watcher._scan_watch_dir()

        deadline = time.time() + 5.0
        while len(imported_events) < 3 and time.time() < deadline:
            _app().processEvents()
            time.sleep(0.05)

        watcher.shutdown()
        self.assertFalse(watcher.is_watching())
        self.assertEqual(len(imported_events), 3)
        self.assertEqual(os.listdir(dest_hdri), ['sky.exr'])
        self.assertEqual(sorted(os.listdir(dest_models)), ['hero.usd', 'prop.fbx'])
        self.assertFalse(os.path.exists(os.path.join(dest_hdri, 'old.exr')))

    def test_preference_defaults_and_auto_thumbnail_hook(self):
        from soul_asset_browser.main_panel import _PREFERENCE_BINDINGS, _BrowserContent
        from soul_asset_browser.theme import theme

        by_key = {k: default for _attr, k, default in _PREFERENCE_BINDINGS}
        self.assertEqual(by_key['substance_watch_dir'], '')
        self.assertEqual(by_key['substance_models_dir'], '')
        self.assertEqual(by_key['substance_textures_dir'], '')
        self.assertEqual(by_key['substance_hdris_dir'], '')
        self.assertNotIn('substance_preferred_model_format', by_key)
        self.assertNotIn('substance_preferred_tex_res', by_key)
        self.assertFalse(by_key['substance_delete_archive'])

        model_path = os.path.join(self.root, 'crate.usd')
        hdri_path = os.path.join(self.root, 'sky.exr')
        pbr_bc = os.path.join(self.root, 'brick_basecolor_2k.png')
        for p in (model_path, hdri_path, pbr_bc):
            Path(p).write_bytes(b'data')

        w = _BrowserContent()
        self.assertFalse(hasattr(w, '_pref_sub_model_fmt'))
        self.assertFalse(hasattr(w, '_pref_sub_tex_res'))
        self.assertFalse(hasattr(w, '_pref_sub_map_checks'))
        self.assertIn(theme.accent, w._btn_substance_stop.styleSheet())
        requested_batches = []
        w._on_thumbnail_generate_requested = lambda entries, force=True: requested_batches.append((list(entries), force))
        w._load_libraries = lambda force=False: None
        try:
            w._on_substance_imported({
                'label': '3 assets',
                'dest_dirs': [],
                'imported': [model_path, hdri_path, pbr_bc],
            })
            e_model = AssetEntry(name='crate', asset_type='model', folder_path=self.root, library=None, metadata={'file': model_path})
            e_hdri = AssetEntry(name='sky', asset_type='hdri', folder_path=self.root, library=None, metadata={'file': hdri_path})
            e_pbr = AssetEntry(name='brick', asset_type='pbr', folder_path=self.root, library=None, metadata={'channels': {'basecolor': {'2K': pbr_bc}}})
            w._on_scan_finished([e_model, e_hdri, e_pbr], [], [])

            deadline = time.time() + 2.0
            while not requested_batches and time.time() < deadline:
                _app().processEvents()
                time.sleep(0.02)

            self.assertEqual(len(requested_batches), 1)
            entries_out, force_flag = requested_batches[0]
            self.assertFalse(force_flag)
            self.assertEqual([e.name for e in entries_out], ['crate', 'sky', 'brick'])
        finally:
            w.cleanup_workers()

    def test_channel_toggles_do_not_overwrite_exposed_float_parms(self):
        import hou
        from soul_asset_browser.hython_sbsar_export import _configure_sbs_channel_toggles

        class _FakeParm:
            def __init__(self, ptype, val):
                self._ptype = ptype
                self._val = val

            def parmTemplate(self):
                class _PT:
                    def __init__(self, t):
                        self._t = t
                    def type(self):
                        return self._t
                return _PT(self._ptype)

            def set(self, v):
                self._val = v

        class _FakeNode:
            def __init__(self):
                self.parms = {
                    'sbs_roughness': _FakeParm(hou.parmTemplateType.Float, 0.25),
                    'sbs_basecolor': _FakeParm(hou.parmTemplateType.Toggle, 0),
                }

            def parmTemplateGroup(self):
                class _Item:
                    def __init__(self, name, label, ptype, children=()):
                        self._n = name
                        self._l = label
                        self._t = ptype
                        self._c = children
                    def name(self): return self._n
                    def label(self): return self._l
                    def type(self): return self._t
                    def parmTemplates(self): return self._c

                ch_folder = _Item(
                    'sbs_channels',
                    'Channels',
                    hou.parmTemplateType.Folder,
                    [_Item('sbs_basecolor', 'Base Color', hou.parmTemplateType.Toggle)],
                )
                root = _Item(
                    'substance_parms2',
                    'Substance',
                    hou.parmTemplateType.Folder,
                    [_Item('sbs_roughness', 'Roughness', hou.parmTemplateType.Float), ch_folder],
                )
                class _PTG:
                    def find(self, key):
                        return root if key == 'substance_parms2' else None
                return _PTG()

            def parm(self, name):
                return self.parms.get(name)

        node = _FakeNode()
        _configure_sbs_channel_toggles(node, {'basecolor', 'roughness'})
        self.assertEqual(node.parms['sbs_basecolor']._val, 1)
        self.assertAlmostEqual(node.parms['sbs_roughness']._val, 0.25, places=4)


if __name__ == '__main__':
    unittest.main()
