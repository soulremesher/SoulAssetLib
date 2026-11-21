import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'python3.11libs'))


class ThumbnailPipelineOverhaulTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from PySide6.QtWidgets import QApplication
            cls._app = QApplication.instance() or QApplication(sys.argv[:1])
            cls._qt = 'PySide6'
        except ImportError:
            from PySide2.QtWidgets import QApplication
            cls._app = QApplication.instance() or QApplication(sys.argv[:1])
            cls._qt = 'PySide2'

    def test_in_process_2d_and_qimagereader_scaled_decode(self):
        if self._qt == 'PySide6':
            from PySide6.QtGui import QImage
            _FMT = QImage.Format.Format_RGB32
        else:
            from PySide2.QtGui import QImage
            _FMT = QImage.Format_RGB32
        from soul_asset_browser import image_convert, thumbnail_cache

        tmp = tempfile.mkdtemp(prefix='soul_test_2d_')
        try:
            src_png = os.path.join(tmp, 'big_tex.png')
            out_jpg = os.path.join(tmp, 'out_thumb.jpg')
            cache_dir = os.path.join(tmp, 'cache')
            os.makedirs(cache_dir, exist_ok=True)

            img = QImage(512, 256, _FMT)
            img.fill(0x3a6ea5)
            self.assertTrue(img.save(src_png, 'PNG'))

            with patch.object(subprocess, 'Popen', side_effect=AssertionError('must not spawn subprocess')):
                ok = image_convert.render(src_png, out_jpg, width=128)
                self.assertTrue(ok)
                self.assertTrue(os.path.isfile(out_jpg))
                res = QImage(out_jpg)
                self.assertFalse(res.isNull())
                self.assertEqual((res.width(), res.height()), (128, 64))

                # Also verify QImageReader scaled decode in ThumbnailCacheWorker
                worker = thumbnail_cache.ThumbnailCacheWorker([src_png], cache_dir, 128)
                worker._process_one(src_png)
                self.assertTrue(thumbnail_cache.is_cached(src_png, cache_dir))
                # Force regeneration clears & recreates
                worker._process_one(src_png, force=True)
                self.assertTrue(thumbnail_cache.is_cached(src_png, cache_dir))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_geo_blend_vdb_and_procedural_fallback_no_hython_subprocess(self):
        from soul_asset_browser import geo_preview
        from soul_asset_browser.hdri_preview import jpeg_complete, read_meta

        tmp = tempfile.mkdtemp(prefix='soul_test_geo_')
        try:
            cache_dir = os.path.join(tmp, 'cache')
            obj_file = os.path.join(tmp, 'cube.obj')
            vdb_file = os.path.join(tmp, 'cloud.vdb')
            blend_file = os.path.join(tmp, 'chair.blend')
            node_json = os.path.join(tmp, 'utility_net.json')

            with open(obj_file, 'w', encoding='utf-8') as f:
                f.write(
                    'v -1 -1 1\nv 1 -1 1\nv 1 1 1\nv -1 1 1\n'
                    'v -1 -1 -1\nv 1 -1 -1\nv 1 1 -1\nv -1 1 -1\n'
                    'f 1 2 3 4\nf 2 6 7 3\nf 6 5 8 7\nf 5 1 4 8\nf 4 3 7 8\nf 5 6 2 1\n'
                )
            with open(vdb_file, 'wb') as f:
                f.write(b'VDB!' + b'\x00' * 256)
            with open(blend_file, 'wb') as f:
                f.write(b'BLENDER-v300' + b'\x00' * 256)
            with open(node_json, 'w', encoding='utf-8') as f:
                json.dump({'nodes': [{'name': 'wrangle1', 'type': 'attribwrangle'}]}, f)

            jobs = [
                ('model', obj_file, 'Studio', tmp),
                ('model', vdb_file, 'Studio', tmp),
                ('model', blend_file, 'Studio', tmp),
                ('node_tree', node_json, 'Studio', tmp),
            ]
            with patch.object(subprocess, 'Popen', side_effect=AssertionError('must not spawn hython subprocess')):
                results = geo_preview.ensure_previews_batch(jobs, cache_dir, force=True)

            for _, src, _, _ in jobs:
                jpg = results.get(src)
                self.assertIsNotNone(jpg, f'missing thumbnail for {src}')
                self.assertTrue(os.path.isfile(jpg))
                self.assertTrue(jpeg_complete(jpg))
                meta = read_meta(jpg)
                self.assertGreaterEqual(meta.get('version', 0), 3)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_single_card_generate_updates_preview_evicts_cache_and_emits_datachanged(self):
        if self._qt == 'PySide6':
            from PySide6.QtCore import Qt
            from PySide6.QtGui import QImage
            _FMT = QImage.Format.Format_RGB32
        else:
            from PySide2.QtCore import Qt
            from PySide2.QtGui import QImage
            _FMT = QImage.Format_RGB32
        from soul_asset_browser.asset_grid import AssetGridWidget
        from soul_asset_browser.libraries.base import AssetEntry
        from soul_asset_browser.main_panel import _BrowserContent
        from soul_asset_browser import mat_preview_hda, mat_preview, thumbnail_cache

        tmp = tempfile.mkdtemp(prefix='soul_test_single_')
        try:
            cache_dir = os.path.join(tmp, 'cache')
            os.makedirs(cache_dir, exist_ok=True)
            tex_path = os.path.join(tmp, 'wood_albedo.png')
            img = QImage(128, 128, _FMT)
            img.fill(0x885533)
            img.save(tex_path, 'PNG')

            nt_path = os.path.join(tmp, 'wood_shader.json')
            with open(nt_path, 'w', encoding='utf-8') as f:
                json.dump({'nodes': [{'name': 'tex', 'parms': {'file': tex_path}}]}, f)

            lib = type('Lib', (), {'name': 'Studio', 'root': tmp})()
            entry = AssetEntry(
                'wood_shader', 'node_tree', tmp,
                metadata={'file': nt_path, 'node_tree_meta': {'renderer': 'karma', 'material_flag': True}},
                library=lib,
            )

            grid = AssetGridWidget()
            grid.set_cache_root(cache_dir)
            grid.set_assets([entry])

            changed_signals = []
            grid._list._model.dataChanged.connect(lambda tl, br, roles=(): changed_signals.append((tl.row(), list(roles))))

            # Pre-seed stale cache entry
            stale_key = ('stale.jpg', grid._list._model._thumb_edge)
            grid._list._model._thumb_cache.put(stale_key, grid._placeholder)

            # Call _generate_mat_thumbnails directly via lightweight host
            host = type('Host', (), {
                '_clean_preview_hdas': lambda s: None,
                '_cache_root': lambda s: cache_dir,
                '_grid': grid,
                '_preview': type('Prev', (), {'_current_entry': None, 'refresh_thumbnail_if_current': lambda s, e: None})(),
            })()
            _BrowserContent._generate_mat_thumbnails(host, [entry], force=True)

            self.assertIsNotNone(entry.preview_path)
            self.assertTrue(os.path.isfile(entry.preview_path))
            self.assertTrue(any(row == 0 for row, _roles in changed_signals))

            # Also verify loose shader JSON texture extraction worked
            ck = mat_preview.cache_key_for_entry(entry)
            jpg2 = mat_preview_hda.render_material_preview('karma', cache_dir, ck, material_name='wood_shader', node_tree_file=nt_path)
            self.assertTrue(jpg2 and os.path.isfile(jpg2))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_bulk_cache_two_phase_2d_and_3d_pipeline(self):
        if self._qt == 'PySide6':
            from PySide6.QtGui import QImage
            _FMT = QImage.Format.Format_RGB32
        else:
            from PySide2.QtGui import QImage
            _FMT = QImage.Format_RGB32
        from soul_asset_browser.thumbnail_batch import LibraryThumbnailWorker
        from soul_asset_browser import geo_preview

        tmp = tempfile.mkdtemp(prefix='soul_test_bulk_')
        try:
            cache_dir = os.path.join(tmp, 'cache')
            tex_png = os.path.join(tmp, 'brick_diff.png')
            blend_file = os.path.join(tmp, 'bench.blend')
            vdb_file = os.path.join(tmp, 'smoke.vdb')
            mat_file = os.path.join(tmp, 'clay.json')

            img = QImage(128, 128, _FMT)
            img.fill(0xaa4433)
            img.save(tex_png, 'PNG')
            with open(blend_file, 'wb') as f:
                f.write(b'BLENDER-v300' + b'\x00' * 256)
            with open(vdb_file, 'wb') as f:
                f.write(b'VDB!' + b'\x00' * 256)
            with open(mat_file, 'w', encoding='utf-8') as f:
                json.dump({'material': True}, f)

            jobs = [
                {'index': 0, 'name': 'brick_diff', 'type': 'texture', 'preview': '', 'source': tex_png, 'library': 'Studio', 'root': tmp},
                {'index': 1, 'name': 'bench', 'type': 'model', 'preview': '', 'source': blend_file, 'library': 'Studio', 'root': tmp},
                {'index': 2, 'name': 'smoke', 'type': 'model', 'preview': '', 'source': vdb_file, 'library': 'Studio', 'root': tmp},
                {'index': 3, 'name': 'clay', 'type': 'material', 'preview': '', 'source': mat_file, 'library': 'Studio', 'root': tmp},
            ]
            live_items = []
            worker = LibraryThumbnailWorker(jobs, cache_dir, 128)
            worker.item_cached.connect(lambda idx, path: live_items.append((idx, path)))
            worker.run()
            self._app.processEvents()

            # Phase 1 processed texture in-process and emitted live item_cached
            self.assertIn(0, worker.results)
            self.assertTrue(os.path.isfile(worker.results[0]))
            self.assertEqual(len(live_items), 1)
            # Phase 2 queued ALL 3D/blend/VDB/material items (none silently skipped!)
            self.assertEqual(worker.render_indices, [1, 2, 3])

            # Phase 2 renders the .blend and .vdb models cleanly
            p2 = geo_preview.ensure_previews_batch(
                [('model', blend_file, 'Studio', tmp), ('model', vdb_file, 'Studio', tmp)],
                cache_dir,
            )
            self.assertTrue(os.path.isfile(p2[blend_file]))
            self.assertTrue(os.path.isfile(p2[vdb_file]))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_worker_routes_raw_textures_pbr_and_placeholders_without_skipping(self):
        if self._qt == 'PySide6':
            from PySide6.QtGui import QImage
            _FMT = QImage.Format.Format_RGB32
        else:
            from PySide2.QtGui import QImage
            _FMT = QImage.Format_RGB32
        from soul_asset_browser.thumbnail_batch import LibraryThumbnailWorker

        tmp = tempfile.mkdtemp(prefix='soul_test_noskip_')
        try:
            cache_dir = os.path.join(tmp, 'cache')
            tex_png = os.path.join(tmp, 'cloud_albedo.png')
            img = QImage(128, 128, _FMT)
            img.fill(0x5588aa)
            img.save(tex_png, 'PNG')

            jobs = [
                # Raw texture where scan set preview == source must still generate & cache
                {'index': 0, 'name': 'cloud', 'type': 'texture', 'preview': tex_png, 'source': tex_png, 'library': 'Studio', 'root': tmp},
                # Channel-less PBR fallback routes to Phase 2 rather than skipping
                {'index': 1, 'name': 'empty_pbr', 'type': 'pbr', 'preview': '', 'source': '', 'library': 'Studio', 'root': tmp},
                # Placeholder icons must NOT be cached as real thumbnails; route to render_indices
                {'index': 2, 'name': 'shader_net', 'type': 'node_tree', 'preview': 'C:/icons/NetworkThumb.png', 'source': os.path.join(tmp, 's.json'), 'library': 'Studio', 'root': tmp},
                {'index': 3, 'name': 'mesh_a', 'type': 'model', 'preview': 'C:/icons/NoThumb.png', 'source': os.path.join(tmp, 'm.usdc'), 'library': 'Studio', 'root': tmp},
                {'index': 4, 'name': 'hda_a', 'type': 'hda', 'preview': 'virtual:hda', 'source': os.path.join(tmp, 'h.hda'), 'library': 'Studio', 'root': tmp},
            ]
            worker = LibraryThumbnailWorker(jobs, cache_dir, 128)
            worker.run()
            self._app.processEvents()

            self.assertEqual(worker.stats['skipped'], 0)
            self.assertEqual(worker.stats['failed'], 0)
            self.assertEqual(worker.stats['cached'], 1)
            self.assertIn(0, worker.results)
            self.assertTrue(os.path.isfile(worker.results[0]))
            self.assertEqual(worker.render_indices, [1, 2, 3, 4])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_alpha_png_composites_over_dark_background(self):
        if self._qt == 'PySide6':
            from PySide6.QtGui import QImage, QPainter, QColor
            _FMT = QImage.Format.Format_ARGB32
        else:
            from PySide2.QtGui import QImage, QPainter, QColor
            _FMT = QImage.Format_ARGB32
        from soul_asset_browser import image_convert

        tmp = tempfile.mkdtemp(prefix='soul_test_alpha_')
        try:
            src_png = os.path.join(tmp, 'white_cloud.png')
            out_jpg = os.path.join(tmp, 'white_cloud.jpg')
            img = QImage(256, 256, _FMT)
            # Transparent white pixels (common in cloud/FX cutouts) around an opaque center
            img.fill(QColor(255, 255, 255, 0))
            p = QPainter(img)
            p.fillRect(64, 64, 128, 128, QColor(240, 240, 240, 255))
            p.end()
            img.save(src_png, 'PNG')

            ok = image_convert.render(src_png, out_jpg, width=128)
            self.assertTrue(ok)
            res = QImage(out_jpg)
            self.assertFalse(res.isNull())
            corner = res.pixelColor(2, 2)
            center = res.pixelColor(64, 64)
            # Corner should be dark #1e1e1e (~30), definitely not washed out white (255)
            self.assertLess(corner.red(), 60)
            self.assertGreater(center.red(), 180)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_identity_store_fast_path_reuses_ids_without_churn(self):
        from types import SimpleNamespace
        from soul_asset_browser.asset_identity import IdentityStore

        tmp = tempfile.mkdtemp(prefix='soul_test_idfast_')
        try:
            db_path = os.path.join(tmp, 'asset_ids.sqlite3')
            f1 = os.path.join(tmp, 'mesh.usdc')
            with open(f1, 'wb') as f:
                f.write(b'PXR-USDC')
            e1 = SimpleNamespace(asset_type='model', name='mesh', library=None, folder_path=tmp, metadata={'file': f1})
            e2 = SimpleNamespace(asset_type='model', name='mesh', library=None, folder_path=tmp, metadata={'file': f1})

            IdentityStore(db_path).assign([e1])
            first_id = e1.metadata.get('soul_asset_id', '')
            self.assertEqual(len(first_id), 32)

            IdentityStore(db_path).assign([e2])
            self.assertEqual(e2.metadata.get('soul_asset_id', ''), first_id)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_thumbnail_loader_emits_batches_from_threadpool(self):
        import time
        if self._qt == 'PySide6':
            from PySide6.QtGui import QImage, QColor
            _FMT = QImage.Format.Format_RGB888
        else:
            from PySide2.QtGui import QImage, QColor
            _FMT = QImage.Format.Format_RGB888
        from soul_asset_browser.asset_grid import ThumbnailLoader

        tmp = tempfile.mkdtemp(prefix='soul_test_tloader_')
        try:
            loader = ThumbnailLoader()
            loader.set_generation(1)
            batches = []
            loader.batch_ready.connect(lambda b: batches.append(len(b)))
            for i in range(12):
                p = os.path.join(tmp, f'tex_{i}.png')
                img = QImage(256, 256, _FMT)
                for y in range(48):
                    img.setPixelColor(y, y, QColor((i * 19) % 255, y * 4, 200))
                img.save(p, 'PNG')
                loader.request(1, i, p, '', 128)
            deadline = time.perf_counter() + 3.0
            while sum(batches) < 12 and time.perf_counter() < deadline:
                self._app.processEvents()
                time.sleep(0.01)
            self.assertEqual(sum(batches), 12)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_grid_favorite_hover_and_multi_reload_no_attribute_error(self):
        import time
        if self._qt == 'PySide6':
            from PySide6.QtCore import QEvent, QPointF, Qt
            from PySide6.QtGui import QImage, QColor, QMouseEvent
            _FMT = QImage.Format.Format_RGB888
            _MMOVE = QEvent.Type.MouseMove
            _NOBTN = Qt.MouseButton.NoButton
            _NOMOD = Qt.KeyboardModifier.NoModifier
        else:
            from PySide2.QtCore import QEvent, QPointF, Qt
            from PySide2.QtGui import QImage, QColor, QMouseEvent
            _FMT = QImage.Format.Format_RGB888
            _MMOVE = QEvent.MouseMove
            _NOBTN = Qt.NoButton
            _NOMOD = Qt.NoModifier
        from soul_asset_browser.asset_grid import AssetGridWidget
        from soul_asset_browser.libraries.base import AssetEntry
        from soul_asset_browser import texture_preview

        tmp = tempfile.mkdtemp(prefix='soul_test_multireload_')
        try:
            cache_dir = os.path.join(tmp, 'cache')
            entries = []
            for i in range(12):
                p = os.path.join(tmp, f'tile_{i}.png')
                img = QImage(256, 256, _FMT)
                for y in range(48):
                    img.setPixelColor(y, y, QColor((i * 21) % 255, y * 4, 180))
                img.save(p, 'PNG')
                entries.append(AssetEntry(name=f'tile_{i}', asset_type='texture', folder_path=tmp, preview_path=p, metadata={'file': p}))

            grid = AssetGridWidget()
            grid.set_cache_root(cache_dir)
            grid.set_assets(entries)
            grid.resize(600, 400)
            grid.show()
            self._app.processEvents()

            item0 = grid._list.item(0)
            self.assertEqual(grid._list.row(item0), 0)
            rect0 = grid._list.visualItemRect(item0)
            ev = QMouseEvent(_MMOVE, QPointF(rect0.center()), _NOBTN, _NOBTN, _NOMOD)
            grid._list.eventFilter(grid._list.viewport(), ev)

            new_paths = []
            for e in entries:
                jpg = texture_preview.ensure_preview(e.metadata['file'], cache_dir, 'Studio', tmp)
                self.assertTrue(jpg and os.path.isfile(jpg))
                e.preview_path = jpg
                new_paths.append(jpg)

            grid.reload_thumbnails_for(entries)
            deadline = time.perf_counter() + 2.0
            edge = grid._list._model._thumb_edge
            while time.perf_counter() < deadline:
                self._app.processEvents()
                if all(grid._list._model._thumb_cache.get((np_p, edge)) is not None for np_p in new_paths[:6]):
                    break
                time.sleep(0.01)
            hits = sum(1 for np_p in new_paths[:6] if grid._list._model._thumb_cache.get((np_p, edge)) is not None)
            self.assertEqual(hits, 6)
            grid.close()
            grid.deleteLater()
            self._app.processEvents()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_shared_category_thumbnail_for_vdbs_and_nodes_and_hdas(self):
        from soul_asset_browser import geo_preview, hdri_preview

        tmp = tempfile.mkdtemp(prefix='soul_test_shared_')
        try:
            cache_dir = os.path.join(tmp, 'cache')
            jobs = []
            for i in range(10):
                p = os.path.join(tmp, f'cloud_{i}.vdb')
                with open(p, 'wb') as f:
                    f.write(b'VDB!' + b'\x00' * 16)
                jobs.append(('model', p, 'Studio', tmp))
            for i in range(5):
                p = os.path.join(tmp, f'net_{i}.json')
                with open(p, 'w', encoding='utf-8') as f:
                    f.write('{}')
                jobs.append(('node_tree', p, 'Studio', tmp))
            for i in range(3):
                p = os.path.join(tmp, f'op_{i}.hdanc')
                with open(p, 'wb') as f:
                    f.write(b'HDA!')
                jobs.append(('node_tree', p, 'Studio', tmp))

            results = geo_preview.ensure_previews_batch(jobs, cache_dir, force=True)
            vdb_paths = {results[j[1]] for j in jobs[:10]}
            node_paths = {results[j[1]] for j in jobs[10:15]}
            hda_paths = {results[j[1]] for j in jobs[15:18]}

            self.assertEqual(len(vdb_paths), 1)
            self.assertEqual(len(node_paths), 1)
            self.assertEqual(len(hda_paths), 1)
            self.assertEqual(len(vdb_paths | node_paths | hda_paths), 3)
            for p in (vdb_paths | node_paths | hda_paths):
                self.assertTrue(os.path.isfile(p))
                self.assertTrue(hdri_preview.is_shared_category_preview(p, cache_dir))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
