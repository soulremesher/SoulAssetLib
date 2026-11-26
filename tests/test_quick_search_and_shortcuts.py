import os
import sys
import tempfile
import types
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_LIBS_DIR = os.path.join(_REPO_ROOT, 'python3.11libs')
if _LIBS_DIR not in sys.path:
    sys.path.insert(0, _LIBS_DIR)

# Provide a lightweight stub for `hou` when running outside Houdini.
if 'hou' not in sys.modules:
    _hou_stub = types.ModuleType('hou')
    _hou_stub.paneTabType = SimpleNamespace(
        PythonPanel='PythonPanel',
        Parm='Parm',
        NetworkEditor='NetworkEditor',
    )

    class _OperationInterrupted(Exception):
        pass

    _hou_stub.OperationInterrupted = _OperationInterrupted
    _hou_stub.session = SimpleNamespace()
    _hou_stub.ui = SimpleNamespace(curDesktop=lambda: None, displayMessage=lambda *a, **kw: None)
    _hou_stub.undos = SimpleNamespace(group=lambda _name: MagicMock(__enter__=lambda s: None, __exit__=lambda *a: False))
    _hou_stub.isUIAvailable = lambda: False
    _hou_stub.lopNodeTypeCategory = lambda: 'Lop'
    _hou_stub.sopNodeTypeCategory = lambda: 'Sop'
    _hou_stub.objNodeTypeCategory = lambda: 'Object'
    sys.modules['hou'] = _hou_stub

from soul_asset_browser import pane_toggle, quick_search, shortcuts


class ShortcutTests(unittest.TestCase):
    def test_defaults_avoid_soulshot_and_include_core_actions(self):
        defaults = shortcuts.default_shortcuts()
        self.assertEqual(defaults['quick_search'], ['Ctrl+Shift+Space'])
        self.assertEqual(defaults['toggle_panel'], ['Alt+Shift+A'])
        all_default_combos = {c for combos in defaults.values() for c in combos}
        for reserved in ('Alt+Q', 'Alt+W', 'Alt+E'):
            self.assertNotIn(reserved, all_default_combos)

    def test_normalize_combo_and_multi_combo_bindings(self):
        self.assertEqual(shortcuts.normalize_combo('shift + ctrl + space'), 'Ctrl+Shift+Space')
        self.assertEqual(shortcuts.normalize_combo('alt+shift+a'), 'Alt+Shift+A')
        self.assertEqual(shortcuts.normalize_combo('ctrl+alt+f5'), 'Ctrl+Alt+F5')

        merged = shortcuts.normalize_bindings({
            'quick_search': ['ctrl+shift+space', 'Ctrl+Space', 'SHIFT+CTRL+SPACE'],
            'toggle_panel': [],
        })
        self.assertEqual(merged['quick_search'], ['Ctrl+Shift+Space', 'Ctrl+Space'])
        # Explicitly unbound action stays empty instead of reverting to default.
        self.assertEqual(merged['toggle_panel'], [])
        # Unspecified actions keep their default list.
        self.assertEqual(merged['relink_files'], [])

    def test_conflict_detection_flags_soulshot_and_duplicates(self):
        bindings = shortcuts.default_shortcuts()
        bindings['save_incremental'] = ['Alt+Q', 'Ctrl+Shift+Space']
        conflicts = shortcuts.detect_conflicts(bindings)
        self.assertIn('save_incremental', conflicts)
        self.assertIn('quick_search', conflicts)
        joined = ' | '.join(conflicts['save_incremental'])
        self.assertIn('SoulShot', joined)
        self.assertIn('Quick Search Assets', joined)

    def test_load_shortcuts_from_config_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = os.path.join(tmp, 'user_libraries.json')
            with open(cfg, 'w', encoding='utf-8') as f:
                f.write('{"shortcuts": {"quick_search": ["Alt+Space", "Ctrl+Shift+Space"]}}')
            loaded = shortcuts.load_shortcuts_from_config(cfg)
            self.assertEqual(loaded['quick_search'], ['Alt+Space', 'Ctrl+Shift+Space'])
            self.assertEqual(loaded['toggle_panel'], ['Alt+Shift+A'])


class _MockTab:
    def __init__(self, tab_type, name, iface_name=None, pane=None):
        self._type = tab_type
        self._name = name
        self._iface_name = iface_name
        self._pane = pane
        self.activated_count = 0

    def type(self):
        return self._type

    def name(self):
        return self._name

    def pane(self):
        return self._pane

    def activeInterface(self):
        if self._iface_name is None:
            return None
        return SimpleNamespace(name=lambda: self._iface_name)

    def isCurrentTab(self):
        return self._pane.currentTab() is self

    def setIsCurrentTab(self):
        self.activated_count += 1
        self._pane._current = self


class _MockPane:
    def __init__(self, pid):
        self._pid = pid
        self._tabs = []
        self._current = None

    def id(self):
        return self._pid

    def tabs(self):
        return list(self._tabs)

    def currentTab(self):
        return self._current


class PaneToggleTests(unittest.TestCase):
    def setUp(self):
        pane_toggle._PREV_TAB_BY_PANE.clear()

    def test_toggle_between_parm_and_asset_browser(self):
        import hou
        pane = _MockPane(42)
        parm_tab = _MockTab(hou.paneTabType.Parm, 'parm1', pane=pane)
        other_tab = _MockTab('SceneView', 'scene1', pane=pane)
        browser_tab = _MockTab(hou.paneTabType.PythonPanel, 'sal1', iface_name='SoulAssetBrowser', pane=pane)
        pane._tabs = [other_tab, parm_tab, browser_tab]
        pane._current = other_tab

        desktop = SimpleNamespace(
            paneTabs=lambda: pane._tabs,
            floatingPanels=lambda: [],
        )
        search_mock = MagicMock()
        hou.session.soul_asset_browser_panel = SimpleNamespace(
            _content=SimpleNamespace(_tabs=MagicMock(), _search=search_mock)
        )

        with patch.object(hou.ui, 'curDesktop', return_value=desktop):
            # Switch from other_tab -> SoulAssetBrowser
            self.assertTrue(pane_toggle.toggle_asset_browser(focus_search=True))
            self.assertIs(pane.currentTab(), browser_tab)
            search_mock.setFocus.assert_called_once()

            # Switch back -> remembers other_tab
            self.assertFalse(pane_toggle.toggle_asset_browser(focus_search=True))
            self.assertIs(pane.currentTab(), other_tab)

            # Switch to SoulAssetBrowser, then simulate previous tab closed -> falls back to Parm
            self.assertTrue(pane_toggle.toggle_asset_browser(focus_search=False))
            pane._tabs.remove(other_tab)
            self.assertFalse(pane_toggle.toggle_asset_browser(focus_search=False))
            self.assertIs(pane.currentTab(), parm_tab)

    def test_focus_asset_browser_sets_search_text(self):
        import hou
        pane = _MockPane(7)
        parm_tab = _MockTab(hou.paneTabType.Parm, 'parm1', pane=pane)
        browser_tab = _MockTab(hou.paneTabType.PythonPanel, 'sal1', iface_name='SoulAssetBrowser', pane=pane)
        pane._tabs = [parm_tab, browser_tab]
        pane._current = parm_tab

        desktop = SimpleNamespace(
            paneTabs=lambda: pane._tabs,
            floatingPanels=lambda: [],
        )
        search_mock = MagicMock()
        tabs_mock = MagicMock()
        hou.session.soul_asset_browser_panel = SimpleNamespace(
            _content=SimpleNamespace(_tabs=tabs_mock, _search=search_mock)
        )

        with patch.object(hou.ui, 'curDesktop', return_value=desktop):
            self.assertTrue(pane_toggle.focus_asset_browser(search_text='brick wall'))
            self.assertIs(pane.currentTab(), browser_tab)
            tabs_mock.setCurrentIndex.assert_called_with(0)
            search_mock.setPlainText.assert_called_with('brick wall')
            search_mock.selectAll.assert_called_once()


def _make_entry(name, asset_type='model', lib_name='StudioLib', folder='Props/Wood', tags=()):
    lib = SimpleNamespace(name=lib_name, root='F:/Assets')
    return SimpleNamespace(
        name=name,
        asset_type=asset_type,
        library=lib,
        folder_path=f'F:/Assets/{folder}',
        preview_path='',
        metadata={'tags': list(tags)},
    )


class QuickSearchTests(unittest.TestCase):
    def setUp(self):
        quick_search._RECENT_KEYS.clear()

    def test_parse_query_prefixes_and_tokens(self):
        self.assertEqual(quick_search.parse_query('m: Red Brick'), ('m', ['red', 'brick']))
        self.assertEqual(quick_search.parse_query('h:studio'), ('h', ['studio']))
        self.assertEqual(quick_search.parse_query('f:'), ('f', []))
        self.assertEqual(quick_search.parse_query('oak tree'), (None, ['oak', 'tree']))

    def test_ranking_prefers_exact_and_prefix_and_recent(self):
        exact = _make_entry('Brick', 'material', folder='Walls')
        prefix = _make_entry('BrickWall', 'material', folder='Walls')
        substr = _make_entry('Old_Brick_01', 'material', folder='Walls')
        tagged = _make_entry('Wall_02', 'material', folder='Walls', tags=['brick'])
        folder_only = _make_entry('Mortar', 'material', folder='Bricks/Old')

        entries = [folder_only, tagged, substr, prefix, exact]
        res = quick_search.search_entries(entries, 'brick')
        self.assertEqual([e.name for e in res], ['Brick', 'BrickWall', 'Old_Brick_01', 'Wall_02', 'Mortar'])

        # Prefix filter 'g:' restricts to models/plants
        geo = _make_entry('Brick_Pillar', 'model')
        mat_only = quick_search.search_entries([exact, geo], 'g: brick')
        self.assertEqual([e.name for e in mat_only], ['Brick_Pillar'])

        # Favorites filter 'f:'
        favs = {quick_search.favorite_entry_key(tagged)}
        fav_res = quick_search.search_entries(entries, 'f: brick', favorites=favs)
        self.assertEqual([e.name for e in fav_res], ['Wall_02'])

        # Recent boost elevates a previously placed entry above another substring match
        quick_search.record_recent_entry(substr)
        boosted = quick_search.search_entries([prefix, substr], 'rick')
        self.assertEqual(boosted[0].name, 'Old_Brick_01')

    def test_import_entry_interactive_uses_select_position_and_handles_cancel(self):
        import hou
        entry = _make_entry('Oak_Tree', 'model')

        mock_pane = MagicMock()
        mock_pane.type.return_value = hou.paneTabType.NetworkEditor
        mock_pane.listMode.return_value = False
        mock_pane.selectPosition.return_value = (12.5, -4.0)

        desktop = SimpleNamespace(
            paneTabUnderCursor=lambda: mock_pane,
            paneTabOfType=lambda _t: mock_pane,
        )
        mock_loader = MagicMock()
        mock_loader.ensure_local.return_value = True
        mock_loader.pop_renderer_unavailable.return_value = None
        panel_content = SimpleNamespace(
            _loader=mock_loader,
            _default_renderer='Karma',
            _use_absolute_paths=False,
        )

        with patch.object(hou.ui, 'curDesktop', return_value=desktop):
            ok = quick_search.import_entry_interactive(entry, panel_content=panel_content)
        self.assertTrue(ok)
        mock_pane.selectPosition.assert_called_once()
        mock_loader.set_drop_net_pos.assert_any_call(mock_pane, (12.5, -4.0))
        mock_loader.load.assert_called_once_with(entry, 'Karma', use_absolute=False)
        mock_loader.set_drop_net_pos.assert_called_with(None, None)

        # Pressing Esc during selectPosition raises OperationInterrupted and cancels cleanly
        mock_loader.reset_mock()
        mock_pane.selectPosition.side_effect = hou.OperationInterrupted('cancelled')
        with patch.object(hou.ui, 'curDesktop', return_value=desktop):
            ok_cancel = quick_search.import_entry_interactive(entry, panel_content=panel_content)
        self.assertFalse(ok_cancel)
        mock_loader.load.assert_not_called()


if __name__ == '__main__':
    unittest.main()
