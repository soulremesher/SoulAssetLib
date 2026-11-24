import unittest
import os
import tempfile
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'python3.11libs'))

import hou
from PySide6 import QtWidgets, QtCore, QtGui
from soul_asset_browser.libraries.base import AssetEntry
from soul_asset_browser.main_panel import _BrowserContent
from soul_asset_browser.asset_loader import AssetLoader, _DEFAULT_IMPORT_SETTINGS, _set_drop_pane
from soul_asset_browser.theme import theme, _derive_native_tokens


class TestPreferencesTabSimplification(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    def setUp(self):
        self.content = _BrowserContent(None)

    def test_preferences_sections(self):
        """Preferences tab must NOT contain Import or USD sections in the UI.
        Networks must be the first section."""
        prefs_idx = next(
            i for i in range(self.content._tabs.count())
            if self.content._tabs.tabText(i) == 'Preferences'
        )
        prefs_widget = self.content._tabs.widget(prefs_idx)
        self.assertIsNotNone(prefs_widget)

        # Inspect all section header QLabels inside the preferences tab
        labels = [lbl.text() for lbl in prefs_widget.findChildren(QtWidgets.QLabel) if lbl.text() in ('Import', 'USD', 'Networks', 'Caching')]
        self.assertNotIn('Import', labels)
        self.assertNotIn('USD', labels)
        self.assertIn('Networks', labels)
        self.assertIn('Caching', labels)

        # First section must be Networks
        self.assertEqual(labels[0], 'Networks')

    def test_network_paths_present(self):
        """Networks section must have OBJ, Shader, and General network path inputs."""
        self.assertTrue(hasattr(self.content, '_pref_obj_networks_dir'))
        self.assertTrue(hasattr(self.content, '_pref_shader_networks_dir'))
        self.assertTrue(hasattr(self.content, '_pref_general_networks_dir'))
        self.assertIsNotNone(self.content._pref_obj_networks_dir)
        self.assertIsNotNone(self.content._pref_shader_networks_dir)
        self.assertIsNotNone(self.content._pref_general_networks_dir)

    def test_headless_settings_preserved(self):
        """Headless settings are accessible to _apply_import_settings and defaults."""
        self.content._reset_prefs_to_defaults()
        self.assertEqual(self.content._matnet_placement, 'current')
        self.assertEqual(self.content._import_settings['fbx']['scale'], 0.01)
        self.assertEqual(self.content._import_settings['obj']['scale'], 0.01)
        self.assertEqual(self.content._import_settings['abc']['scale'], 0.01)
        self.assertTrue(self.content._import_settings['fbx']['attribdelete'])
        self.assertFalse(self.content._import_settings['fbx']['material_sop'])


class TestPerformanceOptimizations(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    def setUp(self):
        self.content = _BrowserContent(None)

    def test_restyle_widget_noop_when_unchanged(self):
        """_restyle_widget does nothing when stylesheet is already identical."""
        btn = QtWidgets.QPushButton("Test")
        css = "background: red;"
        btn.setStyleSheet(css)

        # Spy on setStyleSheet
        call_count = [0]
        orig_set = btn.setStyleSheet
        def wrapped_set(new_css):
            call_count[0] += 1
            orig_set(new_css)
        btn.setStyleSheet = wrapped_set

        self.content._restyle_widget(btn, css)
        self.assertEqual(call_count[0], 0, "_restyle_widget must not call setStyleSheet if css is unchanged")

        self.content._restyle_widget(btn, "background: blue;")
        self.assertEqual(call_count[0], 1, "_restyle_widget must set stylesheet when changed")

    def test_provider_path_cache(self):
        """_provider_for_path caches lookup results."""
        self.content._rebuild_provider_index()
        self.assertIsInstance(getattr(self.content, '_provider_path_cache', None), dict)
        cache = self.content._provider_path_cache

        # Query a non-existent path
        res1 = self.content._provider_for_path("/non/existent/path")
        self.assertIsNone(res1)
        self.assertIn("/non/existent/path", cache)

    def test_immediate_assets_caches_norm_folder(self):
        """_immediate_assets caches _norm_folder attribute on AssetEntry."""
        e = AssetEntry("test", "model", "/some/path/asset.fbx")
        self.assertIsNone(e._norm_folder)
        self.content._all_entries = [e]
        self.content._nav_entries = [e]

        self.content._immediate_assets("/some/path")
        self.assertIsNotNone(e._norm_folder)


class TestSolarisDropRules(unittest.TestCase):
    def setUp(self):
        self.loader = AssetLoader()
        if not hasattr(hou, 'ui'):
            class DummyUI:
                @staticmethod
                def displayMessage(msg, **kwargs):
                    pass
            hou.ui = DummyUI

    def tearDown(self):
        _set_drop_pane(None, pwd=None)

    def test_fbx_rejected_in_lop(self):
        """FBX dropped into Solaris / LOP context must be rejected without creating nodes."""
        stage = hou.node('/stage')
        if stage is None:
            stage = hou.node('/').createNode('stage', 'stage')

        entry = AssetEntry('test_car', 'model', 'C:/assets/car.fbx')
        entry.metadata['file'] = 'C:/assets/car.fbx'

        # Pin drop target to stage
        _set_drop_pane(None, pwd=stage)
        orig_nodes = set(stage.children())
        messages = []
        orig_display = hou.ui.displayMessage
        hou.ui.displayMessage = lambda msg, **kwargs: messages.append(msg)

        try:
            self.loader.load(entry, 'karma')
        finally:
            hou.ui.displayMessage = orig_display

        # Verify warning shown and no new nodes created in stage
        self.assertTrue(any('FBX, OBJ, and Alembic files are supported in the OBJ / SOP context only' in m for m in messages),
                        f"Expected context warning, got: {messages}")
        self.assertEqual(set(stage.children()), orig_nodes)

    def test_fbx_plant_rejected_in_lop(self):
        """FBX plant dropped into Solaris / LOP context must be rejected without creating nodes."""
        stage = hou.node('/stage')
        if stage is None:
            stage = hou.node('/').createNode('stage', 'stage')

        entry = AssetEntry('test_fern', 'plant', 'C:/assets/plant/Var1.fbx')
        entry.metadata['vars'] = [{'label': 'Var1', 'fbx': 'C:/assets/plant/Var1.fbx'}]
        entry.metadata['file'] = 'C:/assets/plant/Var1.fbx'

        _set_drop_pane(None, pwd=stage)
        orig_nodes = set(stage.children())
        messages = []
        orig_display = hou.ui.displayMessage
        hou.ui.displayMessage = lambda msg, **kwargs: messages.append(msg)

        try:
            self.loader.load(entry, 'karma')
        finally:
            hou.ui.displayMessage = orig_display

        self.assertTrue(any('FBX plant' in m for m in messages),
                        f"Expected FBX plant warning, got: {messages}")
        self.assertEqual(set(stage.children()), orig_nodes)

    def test_usd_allowed_in_lop(self):
        """USD dropped into Solaris / LOP context composes via reference or sublayer."""
        stage = hou.node('/stage')
        if stage is None:
            stage = hou.node('/').createNode('stage', 'stage')

        entry = AssetEntry('test_tree', 'model', 'C:/assets/tree.usd')
        entry.metadata['file'] = 'C:/assets/tree.usd'

        with tempfile.NamedTemporaryFile(suffix='.usd', delete=False) as tf:
            usd_path = tf.name.replace('\\', '/')
        try:
            entry.metadata['file'] = usd_path
            _set_drop_pane(None, pwd=stage)
            orig_nodes = set(stage.children())
            self.loader.load(entry, 'karma')
            new_nodes = [c for c in stage.children() if c not in orig_nodes]
            self.assertTrue(len(new_nodes) > 0, "USD asset must create a node in stage")
            self.assertIn(new_nodes[0].type().name(), ('reference', 'reference::2.0', 'sublayer'))
        finally:
            if os.path.exists(usd_path):
                os.remove(usd_path)


class TestSubdirectoryPreservationOnAssetDelete(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix='soul_test_preservation_')
        self.sub_dir = os.path.join(self.temp_dir, 'Vegetation')
        os.makedirs(self.sub_dir, exist_ok=True)
        self.content = _BrowserContent(None)
        if not hasattr(hou, 'ui'):
            class DummyUI:
                @staticmethod
                def displayMessage(msg, **kwargs):
                    return 0
            hou.ui = DummyUI

    def tearDown(self):
        import shutil
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_single_asset_delete_preserves_empty_subdirectory(self):
        """Deleting an asset whose files are the only items in a sub-directory
        must remove the asset files but preserve the sub-directory on disk."""
        asset_file = os.path.join(self.sub_dir, 'Bush.fbx')
        with open(asset_file, 'wb') as f:
            f.write(b'FBX_TEST_DATA')

        class MockLib:
            name = 'UserLib'
            read_only = False
            def get_asset_files(self, entry):
                return {'fbx': entry.metadata.get('file')}

        entry = AssetEntry(
            name='Bush',
            asset_type='model',
            folder_path=self.sub_dir,
            library=MockLib(),
            metadata={'file': asset_file}
        )
        self.content._all_entries = [entry]

        import soul_asset_browser.fs_utils as fs_mod
        orig_move = fs_mod.move_to_trash
        orig_display = hou.ui.displayMessage

        trashed_paths = []
        def mock_move(p):
            trashed_paths.append(p)
            if os.path.isfile(p):
                os.remove(p)

        dialog_calls = []
        def mock_display(msg, **kw):
            dialog_calls.append((msg, kw))
            return 0  # 0 is Delete button

        fs_mod.move_to_trash = mock_move
        hou.ui.displayMessage = mock_display

        try:
            self.content._on_asset_delete_requested([entry])
        finally:
            fs_mod.move_to_trash = orig_move
            hou.ui.displayMessage = orig_display

        # The asset file was trashed/removed
        self.assertIn(asset_file, trashed_paths)
        self.assertFalse(os.path.exists(asset_file))

        # The sub_dir itself was NOT trashed and still exists on disk
        self.assertNotIn(self.sub_dir, trashed_paths)
        self.assertTrue(os.path.isdir(self.sub_dir))
        # Directory is now empty, but intact
        self.assertEqual(os.listdir(self.sub_dir), [])

        # Confirm dialog presented standard Delete/Cancel, not folder destruction
        self.assertEqual(len(dialog_calls), 1)
        self.assertEqual(dialog_calls[0][1].get('buttons'), ('Delete', 'Cancel'))

    def test_multiple_assets_delete_preserves_empty_subdirectory(self):
        """Deleting all assets in a sub-directory preserves the empty sub-directory."""
        file1 = os.path.join(self.sub_dir, 'TreeA.fbx')
        file2 = os.path.join(self.sub_dir, 'TreeB.fbx')
        with open(file1, 'wb') as f:
            f.write(b'FBX_1')
        with open(file2, 'wb') as f:
            f.write(b'FBX_2')

        class MockLib:
            name = 'UserLib'
            read_only = False
            def get_asset_files(self, entry):
                return {'fbx': entry.metadata.get('file')}

        e1 = AssetEntry(name='TreeA', asset_type='model', folder_path=self.sub_dir, library=MockLib(), metadata={'file': file1})
        e2 = AssetEntry(name='TreeB', asset_type='model', folder_path=self.sub_dir, library=MockLib(), metadata={'file': file2})
        self.content._all_entries = [e1, e2]

        import soul_asset_browser.fs_utils as fs_mod
        orig_move = fs_mod.move_to_trash
        orig_display = hou.ui.displayMessage
        trashed_paths = []
        def mock_move(p):
            trashed_paths.append(p)
            if os.path.isfile(p):
                os.remove(p)

        fs_mod.move_to_trash = mock_move
        hou.ui.displayMessage = lambda msg, **kw: 0

        try:
            self.content._on_asset_delete_requested([e1, e2])
        finally:
            fs_mod.move_to_trash = orig_move
            hou.ui.displayMessage = orig_display

        self.assertIn(file1, trashed_paths)
        self.assertIn(file2, trashed_paths)
        self.assertNotIn(self.sub_dir, trashed_paths)
        self.assertTrue(os.path.isdir(self.sub_dir))
        self.assertEqual(os.listdir(self.sub_dir), [])

    def test_explicit_folder_delete_trashes_directory(self):
        """Explicit right-click folder delete (_on_delete_directory_requested) DOES trash the directory."""
        import soul_asset_browser.fs_utils as fs_mod
        orig_move = fs_mod.move_to_trash
        orig_display = hou.ui.displayMessage
        trashed_paths = []
        fs_mod.move_to_trash = lambda p: trashed_paths.append(p)
        hou.ui.displayMessage = lambda msg, **kw: 0

        # Create dummy provider matching the folder
        class DummyProvider:
            root = self.temp_dir
            name = 'UserLib'
            read_only = False

        self.content._provider_for_path = lambda path: DummyProvider()
        self.content._folder_is_destroyable = lambda path: True

        try:
            self.content._on_delete_directory_requested(self.sub_dir)
        finally:
            fs_mod.move_to_trash = orig_move
            hou.ui.displayMessage = orig_display

        self.assertIn(self.sub_dir, trashed_paths)


class TestLiveThemeUpdates(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    def test_app_theme_changed_connection(self):
        """globalThemeManager().appThemeChanged is connected to _on_app_palette_changed."""
        try:
            from hutil.qt.pluto import themes as pluto_themes
            mgr = pluto_themes.globalThemeManager()
        except Exception:
            self.skipTest("hutil.qt.pluto not available")

        content = _BrowserContent(None)
        self.assertTrue(hasattr(content, '_on_app_palette_changed'))

        theme_calls = []
        orig_apply = content._apply_theme
        content._apply_theme = lambda name: (theme_calls.append(name), orig_apply(name))

        # Invalidate fingerprint to verify signal emission triggers theme refresh
        content._last_native_fingerprint = None
        theme._last_native_fingerprint = None
        try:
            mgr.appThemeChanged.emit()
            self.assertGreater(len(theme_calls), 0)
        finally:
            content._apply_theme = orig_apply

    def test_live_palette_change_rederives_tokens(self):
        """_on_app_palette_changed detects fingerprint change and re-applies theme."""
        content = _BrowserContent(None)

        content._last_native_fingerprint = None
        theme._last_native_fingerprint = None

        applied = []
        orig_apply = content._apply_theme
        content._apply_theme = lambda name: applied.append(name)

        try:
            content._on_app_palette_changed()
            self.assertIn('default', applied)
            self.assertIsNotNone(theme._last_native_fingerprint)

            # Second call with identical fingerprint must be a no-op
            applied.clear()
            content._on_app_palette_changed()
            self.assertEqual(len(applied), 0)
        finally:
            content._apply_theme = orig_apply

    def test_pluto_theme_color_change_updates_tokens_live(self):
        """When pluto theme provides a new highlight color, theme.accent updates immediately."""
        try:
            from hutil.qt.pluto import themes as pluto_themes
        except Exception:
            self.skipTest("hutil.qt.pluto not available")

        class MockAppTheme:
            highlight = QtGui.QColor('#ff00aa')
            def palette(self):
                return QtWidgets.QApplication.palette()

        class MockMgr:
            appTheme = MockAppTheme()

        orig_global_mgr = pluto_themes.globalThemeManager
        pluto_themes.globalThemeManager = lambda: MockMgr()
        try:
            theme._last_native_fingerprint = None
            _derive_native_tokens(theme)
            self.assertEqual(theme.accent.lower(), '#ff00aa')
        finally:
            pluto_themes.globalThemeManager = orig_global_mgr
            theme._last_native_fingerprint = None
            _derive_native_tokens(theme)


if __name__ == '__main__':
    unittest.main()
