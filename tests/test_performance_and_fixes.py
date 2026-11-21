import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'python3.11libs'))


class PerformanceAndFixesTests(unittest.TestCase):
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

    def test_task1_watcher_suppression_and_identity_relocate(self):
        from soul_asset_browser.library_watch import LibraryWatchMixin
        from soul_asset_browser.asset_identity import IdentityStore
        from soul_asset_browser.libraries.base import AssetEntry
        from soul_asset_browser.project_collections import legacy_asset_key

        tmp = tempfile.mkdtemp(prefix='soul_test_task1_')
        try:
            src_dir = os.path.join(tmp, 'src')
            dst_dir = os.path.join(tmp, 'dst')
            os.makedirs(src_dir, exist_ok=True)
            os.makedirs(dst_dir, exist_ok=True)
            src_file = os.path.join(src_dir, 'rock.fbx')
            dst_file = os.path.join(dst_dir, 'rock.fbx')
            with open(src_file, 'wb') as f:
                f.write(b'fbx')

            class _WatchHost(LibraryWatchMixin):
                def __init__(self):
                    self._watch_snapshots = {}
                    self._watch_pending = set()
                    self._watch_timer = type('T', (), {
                        'started': False,
                        'start': lambda s: setattr(s, 'started', True),
                        'stop': lambda s: setattr(s, 'started', False),
                    })()

            host = _WatchHost()
            with host._suppress_watch([src_dir, dst_dir]):
                host._directory_changed(src_dir)
                host._file_changed(src_file)
                self.assertEqual(host._watch_pending, set())
                self.assertFalse(host._watch_timer.started)

            # IdentityStore preserves UUID across move
            db_path = os.path.join(tmp, 'ids.sqlite3')
            store = IdentityStore(db_path)
            lib = type('Lib', (), {'name': 'Main', 'root': tmp})()
            entry = AssetEntry('rock', 'model', src_dir, metadata={'file': src_file}, library=lib)
            store.assign([entry])
            orig_id = entry.metadata['soul_asset_id']
            self.assertEqual(len(orig_id), 32)
            old_alias = legacy_asset_key(entry)

            shutil.move(src_file, dst_file)
            entry.folder_path = dst_dir
            entry.metadata['file'] = dst_file
            new_alias = legacy_asset_key(entry)
            store.relocate_entries([(entry, old_alias, new_alias)])

            aliases = store.aliases()
            self.assertNotIn(old_alias, aliases)
            self.assertEqual(aliases.get(new_alias), 'id:' + orig_id)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_task1_in_place_tree_and_grid_delta(self):
        from soul_asset_browser.asset_tree import AssetNavTree
        from soul_asset_browser.asset_grid import AssetGridWidget
        from soul_asset_browser.libraries.base import AssetEntry

        tmp = tempfile.mkdtemp(prefix='soul_test_delta_')
        try:
            f_src = os.path.join(tmp, 'Props')
            f_dst = os.path.join(tmp, 'Env')
            os.makedirs(f_src, exist_ok=True)
            os.makedirs(f_dst, exist_ok=True)
            lib = type('Lib', (), {'name': 'Main', 'root': tmp})()
            e1 = AssetEntry('chair', 'model', f_src, metadata={'file': os.path.join(f_src, 'chair.fbx')}, library=lib)
            e2 = AssetEntry('table', 'model', f_src, metadata={'file': os.path.join(f_src, 'table.fbx')}, library=lib)
            e_dir_src = AssetEntry('Props', 'folder', f_src, library=lib)
            e_dir_dst = AssetEntry('Env', 'folder', f_dst, library=lib)

            tree = AssetNavTree()
            with patch('soul_asset_browser.asset_tree.is_writable_library', return_value=True):
                tree.set_entries([e_dir_src, e_dir_dst, e1, e2])
                lib_item = tree.topLevelItem(0)
                props_item = lib_item.child(1)  # 'Env', 'Props'
                env_item = lib_item.child(0)
                self.assertEqual(props_item.text(1), '2')
                self.assertEqual(env_item.text(1), '')

                e1.folder_path = f_dst
                tree.update_moved_entries([e1], {id(e1): f_src}, f_dst)
                self.assertEqual(props_item.text(1), '1')
                self.assertEqual(env_item.text(1), '1')

            grid = AssetGridWidget()
            grid.set_assets([e1, e2])
            self.assertEqual(grid._list.count(), 2)
            removed = grid.remove_entries([e1])
            self.assertEqual(removed, 1)
            self.assertEqual(grid._list.count(), 1)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_task2_libraries_tab_obsolete_controls_removed(self):
        src = (ROOT / 'python3.11libs/soul_asset_browser/main_panel.py').read_text(encoding='utf-8')
        for obsolete in (
            "QPushButton('Re-run setup",
            "QPushButton('Download Missing Assets')",
            "QCheckBox('Show Local Library ($HIP)')",
            'def _update_download_btn',
            'def _on_download_lib_clicked',
            'def _on_hip_tex_toggled',
        ):
            self.assertNotIn(obsolete, src)

    def test_task3_tree_preserves_collapsed_state_across_rebuilds(self):
        from soul_asset_browser.asset_tree import AssetNavTree
        from soul_asset_browser.libraries.base import AssetEntry

        tmp = tempfile.mkdtemp(prefix='soul_test_tree_state_')
        try:
            sub_a = os.path.join(tmp, 'SubA')
            sub_a_child = os.path.join(sub_a, 'Nested')
            os.makedirs(sub_a_child, exist_ok=True)
            lib = type('Lib', (), {'name': 'Studio', 'root': tmp})()
            entries = [
                AssetEntry('SubA', 'folder', sub_a, library=lib),
                AssetEntry('Nested', 'folder', sub_a_child, library=lib),
                AssetEntry('crate', 'model', sub_a_child, metadata={'file': os.path.join(sub_a_child, 'crate.fbx')}, library=lib),
            ]
            tree = AssetNavTree()
            with patch('soul_asset_browser.asset_tree.is_writable_library', return_value=True):
                tree.set_entries(entries)
                lib_item = tree.topLevelItem(0)
                sub_item = lib_item.child(0)
                self.assertTrue(lib_item.isExpanded())
                self.assertFalse(sub_item.isExpanded())

                # User collapses lib_item and expands sub_item
                lib_item.setExpanded(False)
                sub_item.setExpanded(True)

                # Rebuild (simulating refresh/rescan) must preserve both states
                tree.set_entries(entries, expand_map={'Studio': True})
                lib_item2 = tree.topLevelItem(0)
                sub_item2 = lib_item2.child(0)
                self.assertFalse(lib_item2.isExpanded())
                self.assertTrue(sub_item2.isExpanded())
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_task4_flat_mode_5000_assets_fast_and_zero_io_in_data(self):
        if self._qt == 'PySide6':
            from PySide6.QtCore import Qt
            from PySide6.QtWidgets import QListView
            _BATCHED = QListView.LayoutMode.Batched
        else:
            from PySide2.QtCore import Qt
            from PySide2.QtWidgets import QListView
            _BATCHED = QListView.Batched
        from soul_asset_browser.asset_grid import AssetGridWidget
        from soul_asset_browser.libraries.base import AssetEntry

        entries = [
            AssetEntry(
                f'Asset_{i}', 'model', f'F:/Lib/Cat_{i % 25}',
                preview_path=f'F:/Lib/Cat_{i % 25}/Asset_{i}.png',
                metadata={'file': f'F:/Lib/Cat_{i % 25}/Asset_{i}.fbx'},
            )
            for i in range(5000)
        ]
        grid = AssetGridWidget()
        self.assertTrue(grid._list.uniformItemSizes())
        self.assertEqual(grid._list.layoutMode(), _BATCHED)
        self.assertEqual(grid._list.batchSize(), 100)

        t0 = time.perf_counter()
        grid.set_assets(entries)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        self.assertLess(elapsed_ms, 50.0, f'set_assets(5000) took {elapsed_ms:.2f} ms')
        self.assertEqual(grid._list.count(), 5000)

        # Verify model.data() performs ZERO filesystem I/O
        model = grid._list._model
        with patch('os.path.exists', side_effect=AssertionError('os.path.exists called in data()')), \
             patch('os.path.isfile', side_effect=AssertionError('os.path.isfile called in data()')), \
             patch('os.stat', side_effect=AssertionError('os.stat called in data()')):
            for row in (0, 100, 2500, 4999):
                idx = model.index(row, 0)
                self.assertEqual(model.data(idx, Qt.DisplayRole), f'Asset_{row}')
                self.assertIsNotNone(model.data(idx, Qt.DecorationRole))

    def test_idle_grid_and_drop_service_do_not_filter_global_app_events(self):
        from PySide6.QtCore import QEvent, QMimeData, QPoint, Qt, QUrl
        from PySide6.QtGui import QDragEnterEvent, QDropEvent
        from PySide6.QtWidgets import QHBoxLayout, QLabel, QScrollArea, QVBoxLayout, QWidget
        from soul_asset_browser.asset_grid import AssetGridWidget
        from soul_dragdrop.service import DropService

        win = QWidget()
        layout = QHBoxLayout(win)
        sa = QScrollArea()
        inner = QWidget()
        v = QVBoxLayout(inner)
        for i in range(40):
            v.addWidget(QLabel(f'Parm {i}'))
        sa.setWidget(inner)
        grid = AssetGridWidget()
        layout.addWidget(sa)
        layout.addWidget(grid)
        win.resize(800, 400)
        win.show()
        self._app.processEvents()

        try:
            # While idle and focused/hovered elsewhere, grid must NOT install an app-level filter
            self.assertFalse(grid._list._app_filter_installed)

            # Entering grid viewport arms the LIFO filter; leaving disarms it
            grid._list.eventFilter(grid._list.viewport(), QEvent(QEvent.Type.Enter))
            self.assertTrue(grid._list._app_filter_installed)
            grid._list.eventFilter(grid._list.viewport(), QEvent(QEvent.Type.Leave))
            self.assertFalse(grid._list._app_filter_installed)

            # DropService uses QWindow filters so scrolling sibling widgets triggers zero DropService calls
            calls = []
            svc = DropService()
            orig_filter = svc.eventFilter

            def _counting_filter(o, e):
                calls.append(e.type())
                return orig_filter(o, e)

            svc.eventFilter = _counting_filter
            accepted = []
            consumer = type('C', (), {
                'claim': lambda _s, paths, _ctx: bool(paths),
                'accept': lambda _s, paths, _ctx: accepted.append(list(paths)) or True,
            })()
            svc.register(consumer)
            try:
                calls.clear()
                for i in range(20):
                    sa.verticalScrollBar().setValue(i * 10)
                    self._app.processEvents()
                self.assertEqual(calls, [])

                md = QMimeData()
                md.setUrls([QUrl.fromLocalFile(os.path.join(os.path.dirname(__file__), 'test_performance_and_fixes.py'))])
                wh = win.windowHandle()
                self.assertIsNotNone(wh)
                with patch('soul_dragdrop.service._load_enabled', return_value=True), \
                     patch('soul_dragdrop.service.network_editor_at_screen', return_value='NE'):
                    de = QDragEnterEvent(QPoint(10, 10), Qt.DropAction.CopyAction, md, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
                    self.assertTrue(self._app.sendEvent(wh, de))
                    dr = QDropEvent(QPoint(10, 10), Qt.DropAction.CopyAction, md, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
                    self.assertTrue(self._app.sendEvent(wh, dr))
                self.assertEqual(len(accepted), 1)
            finally:
                svc.unregister(consumer)
                self.assertEqual(svc._filtered_windows, [])
        finally:
            grid._list._remove_app_filter()
            win.close()
