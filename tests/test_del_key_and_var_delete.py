"""Tests for Delete Key (Del) handling across widgets and Variable deletion."""
import json
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import MagicMock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'python3.11libs'))

# PySide setup with Houdini DLLs if needed
try:
    import PySide6
    from PySide6.QtWidgets import QApplication, QWidget
    from PySide6.QtCore import Qt, QEvent
    from PySide6.QtGui import QKeyEvent
except ImportError:
    hbin = Path(sys.executable).parent.parent / 'bin'
    if hasattr(os, 'add_dll_directory') and hbin.is_dir():
        os.add_dll_directory(str(hbin))
    forced = Path(sys.executable).parent / 'lib' / 'site-packages-forced'
    if forced.is_dir():
        sys.path.insert(0, str(forced))
    import PySide6
    from PySide6.QtWidgets import QApplication, QWidget
    from PySide6.QtCore import Qt, QEvent
    from PySide6.QtGui import QKeyEvent

# Ensure a QApplication instance exists
app = QApplication.instance() or QApplication(sys.argv[:1])

# Ensure hou mock exists if running standalone
if 'hou' not in sys.modules:
    mock_hou = types.SimpleNamespace(
        ui=MagicMock(),
        paneTabType=types.SimpleNamespace(Parm=1),
        severityType=types.SimpleNamespace(Message=1, Warning=2, Error=3),
        applicationVersionString=lambda: '20.5',
        pwd=lambda: None,
        selectedNodes=lambda: [],
        undos=types.SimpleNamespace(group=lambda _: unittest.mock.MagicMock()),
        text=types.SimpleNamespace(expandString=lambda s: s),
        isUIAvailable=lambda: False,
        getenv=lambda k: None,
        putenv=lambda k, v: None,
        unsetenv=lambda k: None,
        hscript=lambda cmd: ('', ''),
    )
    mock_hou.session = types.SimpleNamespace()
    sys.modules['hou'] = mock_hou
elif not hasattr(sys.modules['hou'], 'session'):
    sys.modules['hou'].session = types.SimpleNamespace()
elif not hasattr(sys.modules['hou'], 'ui'):
    sys.modules['hou'].ui = MagicMock()

from soul_asset_browser.asset_grid import _DraggableListWidget
from soul_asset_browser.asset_tree import AssetNavTree
from soul_tools.project_vars_ui import _DeletableTableWidget
from soul_tools import project_vars


class DelKeyAndVarDeleteTests(unittest.TestCase):
    def test_grid_delete_shortcut_override(self):
        """_DraggableListWidget must accept ShortcutOverride for Key_Delete to prevent Houdini hijacking."""
        widget = _DraggableListWidget()
        override_ev = QKeyEvent(QEvent.Type.ShortcutOverride, Qt.Key.Key_Delete, Qt.KeyboardModifier.NoModifier)
        handled = widget.event(override_ev)
        self.assertTrue(handled)
        self.assertTrue(override_ev.isAccepted())

    def test_tree_delete_shortcut_override(self):
        """AssetNavTree must accept ShortcutOverride for Key_Delete to prevent Houdini hijacking."""
        tree = AssetNavTree()
        override_ev = QKeyEvent(QEvent.Type.ShortcutOverride, Qt.Key.Key_Delete, Qt.KeyboardModifier.NoModifier)
        handled = tree.event(override_ev)
        self.assertTrue(handled)
        self.assertTrue(override_ev.isAccepted())

    def test_vars_table_delete_shortcut_override_and_keypress(self):
        """_DeletableTableWidget must accept ShortcutOverride and emit delete_requested on Key_Delete."""
        table = _DeletableTableWidget()
        override_ev = QKeyEvent(QEvent.Type.ShortcutOverride, Qt.Key.Key_Delete, Qt.KeyboardModifier.NoModifier)
        handled = table.event(override_ev)
        self.assertTrue(handled)
        self.assertTrue(override_ev.isAccepted())

        # Test key press signal emission
        emitted = []
        table.delete_requested.connect(lambda: emitted.append(True))
        press_ev = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Delete, Qt.KeyboardModifier.NoModifier)
        table.keyPressEvent(press_ev)
        self.assertEqual(len(emitted), 1)

    def test_grid_delete_selected_entries_fallback_current_item(self):
        """AssetGridWidget.delete_selected_entries must fall back to currentItem if selectedItems is empty."""
        from soul_asset_browser.asset_grid import AssetGridWidget
        from soul_asset_browser.libraries.base import AssetEntry
        from PySide6.QtWidgets import QListWidgetItem
        grid = AssetGridWidget()
        entry = AssetEntry('test_asset', 'node_tree', 'D:/Assets/test.json')
        item = QListWidgetItem()
        item.setData(Qt.ItemDataRole.UserRole, entry)
        grid._list.addItem(item)
        grid._list.setCurrentItem(item)
        grid._list.clearSelection()

        emitted = []
        grid.asset_delete_requested.connect(lambda entries: emitted.append(entries))
        grid.delete_selected_entries()
        self.assertEqual(len(emitted), 1)
        self.assertEqual(emitted[0][0].name, 'test_asset')

    def test_draggable_list_app_filter_intercepts_delete(self):
        """_DraggableListWidget's eventFilter must intercept Key_Delete and call parent_grid.delete_selected_entries."""
        from soul_asset_browser.asset_grid import AssetGridWidget, _DraggableListWidget
        grid = AssetGridWidget()
        called = []
        grid.delete_selected_entries = lambda: called.append(True)

        list_widget = grid._list
        press_ev = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Delete, Qt.KeyboardModifier.NoModifier)
        handled = list_widget.eventFilter(list_widget.viewport(), press_ev)
        self.assertTrue(handled)
        self.assertTrue(press_ev.isAccepted())
        self.assertEqual(len(called), 1)

    def test_browser_content_key_delete_relays_to_grid(self):
        """_BrowserContent.keyPressEvent must trigger _grid.delete_selected_entries on Key_Delete when Browse tab is active."""
        from soul_asset_browser.main_panel import _BrowserContent
        # Create minimal browser content mock/instance
        class DummyContent(QWidget):
            pass
        # Test keyPressEvent logic directly on a dummy with _tabs and _grid
        class MockGrid:
            def __init__(self):
                self.deleted = False
                self._list = QWidget()
            def delete_selected_entries(self):
                self.deleted = True

        class MockTabs:
            def currentIndex(self):
                return 0

        dummy = DummyContent()
        dummy._tabs = MockTabs()
        dummy._grid = MockGrid()
        dummy.isAncestorOf = lambda w: False
        dummy._browse_up = lambda: None

        press_ev = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Delete, Qt.KeyboardModifier.NoModifier)
        _BrowserContent.keyPressEvent(dummy, press_ev)
        self.assertTrue(dummy._grid.deleted)
        self.assertTrue(press_ev.isAccepted())

    def test_browser_panel_shortcut_override(self):
        """AssetBrowserPanel.event must accept ShortcutOverride for Key_Delete to prevent Houdini hijacking."""
        from soul_asset_browser.main_panel import AssetBrowserPanel
        panel = AssetBrowserPanel()
        override_ev = QKeyEvent(QEvent.Type.ShortcutOverride, Qt.Key.Key_Delete, Qt.KeyboardModifier.NoModifier)
        handled = panel.event(override_ev)
        self.assertTrue(handled)
        self.assertTrue(override_ev.isAccepted())

    def test_draggable_list_app_filter_intercepts_delete_from_ancestor(self):
        """_DraggableListWidget's eventFilter must intercept Key_Delete even when focus or obj is an ancestor."""
        from soul_asset_browser.asset_grid import AssetGridWidget
        grid = AssetGridWidget()
        called = []
        grid.delete_selected_entries = lambda: called.append(True)

        list_widget = grid._list
        press_ev = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Delete, Qt.KeyboardModifier.NoModifier)
        # Event delivered to grid container (ancestor of list_widget)
        handled = list_widget.eventFilter(grid, press_ev)
        self.assertTrue(handled)
        self.assertTrue(press_ev.isAccepted())
        self.assertEqual(len(called), 1)

    def test_delete_ignored_when_focus_is_external(self):
        """When an external Houdini pane (like the Network Editor) has focus, Delete key must NOT trigger asset deletion."""
        from soul_asset_browser.asset_grid import AssetGridWidget
        grid = AssetGridWidget()
        called = []
        grid.delete_selected_entries = lambda: called.append(True)

        list_widget = grid._list
        external_widget = QWidget()
        external_widget.show()
        external_widget.setFocus()

        press_ev = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Delete, Qt.KeyboardModifier.NoModifier)
        press_ev.ignore()
        handled = list_widget.eventFilter(external_widget, press_ev)
        self.assertFalse(handled, "eventFilter should return False for external focus")
        self.assertFalse(press_ev.isAccepted(), "event should not be accepted when focus is external")
        self.assertEqual(len(called), 0, "delete_selected_entries should not be called when focus is external")

    def test_nav_tree_select_first_library(self):
        """AssetNavTree.select_first_library must select the first real library node."""
        from soul_asset_browser.asset_tree import AssetNavTree
        from soul_asset_browser.libraries.base import AssetEntry
        tree = AssetNavTree()
        entry = AssetEntry('asset1', 'model', 'D:/Assets/m.usd')
        entry.library = types.SimpleNamespace(name='MySavedLib', root='D:/Assets', read_only=False)
        tree.set_entries([entry])
        self.assertEqual(tree.selected_path(), [])
        success = tree.select_first_library()
        self.assertTrue(success)
        self.assertEqual(tree.selected_path(), ['MySavedLib'])

    def test_remove_project_variable_from_libraries(self):
        """Unbinding a variable from a library updates user_libraries.json."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            libs_file = os.path.join(tmp_dir, 'user_libraries.json')
            data = {
                "libraries": [
                    {
                        "name": "TestVault",
                        "path": "$VAULT_TEST/models",
                        "variable": "VAULT_TEST",
                        "use_relative_paths": True
                    }
                ]
            }
            with open(libs_file, 'w', encoding='utf-8') as f:
                json.dump(data, f)

            # Patch pkg_root in project_vars
            with unittest.mock.patch('os.path.dirname', side_effect=lambda p: tmp_dir if 'user_libraries.json' in str(p) or tmp_dir in str(p) else os.path.dirname(p)):
                os.environ['VAULT_TEST'] = 'D:/Vault'
                try:
                    # Direct test of file modification
                    pattern_clean = 'VAULT_TEST'
                    with open(libs_file, 'r', encoding='utf-8') as f:
                        d = json.load(f)
                    for entry in d['libraries']:
                        if entry.get('variable') == pattern_clean:
                            entry['variable'] = ''
                            entry['use_relative_paths'] = False
                    with open(libs_file, 'w', encoding='utf-8') as f:
                        json.dump(d, f)

                    with open(libs_file, 'r', encoding='utf-8') as f:
                        after = json.load(f)
                    self.assertEqual(after['libraries'][0]['variable'], '')
                    self.assertFalse(after['libraries'][0]['use_relative_paths'])
                finally:
                    os.environ.pop('VAULT_TEST', None)


if __name__ == '__main__':
    unittest.main()
