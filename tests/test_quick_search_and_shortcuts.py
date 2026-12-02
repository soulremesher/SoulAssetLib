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
    def test_defaults_only_include_two_core_actions_and_avoid_soulshot(self):
        defaults = shortcuts.default_shortcuts()
        self.assertEqual(set(defaults.keys()), {'quick_search', 'toggle_panel'})
        self.assertEqual(defaults['quick_search'], 'Alt+S')
        self.assertEqual(defaults['toggle_panel'], 'Alt+A')
        for reserved in ('Alt+Q', 'Alt+W', 'Alt+E'):
            self.assertNotIn(reserved, defaults.values())

    def test_normalize_combo_and_bindings_with_legacy_list_support(self):
        self.assertEqual(shortcuts.normalize_combo('shift + ctrl + space'), 'Ctrl+Shift+Space')
        self.assertEqual(shortcuts.normalize_combo('alt+a'), 'Alt+A')
        self.assertEqual(shortcuts.normalize_combo('ctrl+alt+f5'), 'Ctrl+Alt+F5')
        self.assertEqual(shortcuts.normalize_combo('Shift+Backtab'), 'Shift+Tab')

        merged = shortcuts.normalize_bindings({
            'quick_search': ['ctrl+space', 'Alt+Space'],
            'toggle_panel': '',
        })
        self.assertEqual(merged['quick_search'], 'Ctrl+Space')
        self.assertEqual(merged['toggle_panel'], '')
        self.assertEqual(shortcuts.normalize_bindings({}), shortcuts.default_shortcuts())

    def test_conflict_detection_flags_soulshot_and_duplicates(self):
        bindings = {
            'quick_search': 'Alt+Q',
            'toggle_panel': 'Alt+Q',
        }
        conflicts = shortcuts.detect_conflicts(bindings)
        self.assertIn('quick_search', conflicts)
        self.assertIn('toggle_panel', conflicts)
        joined = ' | '.join(conflicts['quick_search'])
        self.assertIn('SoulShot', joined)
        self.assertIn('Toggle Asset Browser Tab', joined)

    def test_text_input_combo_guard(self):
        self.assertTrue(shortcuts._combo_allowed_in_text_input('Alt+S'))
        self.assertTrue(shortcuts._combo_allowed_in_text_input('Alt+A'))
        self.assertTrue(shortcuts._combo_allowed_in_text_input('F4'))
        self.assertFalse(shortcuts._combo_allowed_in_text_input('A'))
        self.assertFalse(shortcuts._combo_allowed_in_text_input('Shift+A'))

    def test_load_shortcuts_from_config_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = os.path.join(tmp, 'user_libraries.json')
            with open(cfg, 'w', encoding='utf-8') as f:
                f.write('{"shortcuts": {"quick_search": "Alt+Space"}}')
            loaded = shortcuts.load_shortcuts_from_config(cfg)
            self.assertEqual(loaded['quick_search'], 'Alt+Space')
            self.assertEqual(loaded['toggle_panel'], 'Alt+A')

    def test_shortcut_manager_nested_suspend_resume_and_fast_compile(self):
        mgr = shortcuts.ShortcutManager()
        self.assertFalse(mgr._suspended)
        mgr.suspend()
        mgr.suspend()
        self.assertTrue(mgr._suspended)
        mgr.resume()
        self.assertTrue(mgr._suspended)
        mgr.resume()
        self.assertFalse(mgr._suspended)
        mgr.resume()  # clamps at 0
        self.assertFalse(mgr._suspended)

        # Headless fake Qt dict to verify O(1) combo compilation
        key_codes = {'A': 65, 'S': 83, 'Tab': 0x01000001, 'Return': 0x01000004}

        class _FakeSeq:
            def __init__(self, tok):
                self._k = key_codes.get(tok, 0)

            def count(self):
                return 1 if self._k else 0

            def __getitem__(self, idx):
                return self._k

        fake_qt = {
            'QKeySequence': _FakeSeq,
            'ctrl_bit': 0x04000000,
            'alt_bit': 0x08000000,
            'shift_bit': 0x02000000,
            'meta_bit': 0x10000000,
            'key_unknown': 0x01FFFFFF,
            'key_tab': 0x01000001,
            'key_backtab': 0x01000002,
            'key_return': 0x01000004,
            'key_enter': 0x01000005,
        }
        fast_map, watched, unmapped = shortcuts._compile_qt_combo_map(
            {'Alt+A': 'toggle_panel', 'Alt+S': 'quick_search', 'Shift+Tab': 'custom_tab'},
            fake_qt,
        )
        self.assertFalse(unmapped)
        self.assertIn(65, watched)
        self.assertIn(83, watched)
        self.assertIn(0x01000002, watched)  # Key_Backtab alias for Shift+Tab
        self.assertEqual(fast_map[(0x08000000, 65)][0], 'toggle_panel')
        self.assertEqual(fast_map[(0x08000000, 83)][0], 'quick_search')
        self.assertEqual(fast_map[(0x02000000, 0x01000002)][0], 'custom_tab')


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
        pane_toggle.clear_toggle_cache()

    def test_toggle_between_parm_and_asset_browser_without_stealing_search_focus(self):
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
            isVisible=lambda: pane.currentTab() is browser_tab,
            _content=SimpleNamespace(_tabs=MagicMock(), _search=search_mock),
        )

        with patch.object(hou.ui, 'curDesktop', return_value=desktop):
            # Default toggle does NOT focus search bar so user won't accidentally type in it.
            self.assertTrue(pane_toggle.toggle_asset_browser())
            self.assertIs(pane.currentTab(), browser_tab)
            search_mock.setFocus.assert_not_called()

            self.assertFalse(pane_toggle.toggle_asset_browser())
            self.assertIs(pane.currentTab(), other_tab)

            # Fallback to Parm when previous tab is gone.
            self.assertTrue(pane_toggle.toggle_asset_browser())
            pane._tabs.remove(other_tab)
            self.assertFalse(pane_toggle.toggle_asset_browser())
            self.assertIs(pane.currentTab(), parm_tab)

    def test_toggle_switches_to_asset_browser_on_first_press_when_panel_not_visible(self):
        import hou
        pane = _MockPane(99)
        parm_tab = _MockTab(hou.paneTabType.Parm, 'parm1', pane=pane)
        browser_tab = _MockTab(hou.paneTabType.PythonPanel, 'sal1', iface_name='SoulAssetBrowser', pane=pane)
        pane._tabs = [parm_tab, browser_tab]
        # Simulate stale state where Houdini reports browser_tab as current, yet widget is hidden.
        pane._current = browser_tab

        desktop = SimpleNamespace(
            paneTabs=lambda: pane._tabs,
            floatingPanels=lambda: [],
        )
        hou.session.soul_asset_browser_panel = SimpleNamespace(
            isVisible=lambda: False,
            _content=SimpleNamespace(_tabs=MagicMock(), _search=MagicMock()),
        )

        with patch.object(hou.ui, 'curDesktop', return_value=desktop):
            self.assertTrue(pane_toggle.toggle_asset_browser())
            self.assertEqual(browser_tab.activated_count, 1)

    def test_focus_asset_browser_activates_browse_tab_and_optional_search(self):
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
            isVisible=lambda: pane.currentTab() is browser_tab,
            _content=SimpleNamespace(_tabs=tabs_mock, _search=search_mock),
        )

        with patch.object(hou.ui, 'curDesktop', return_value=desktop):
            # Empty search (e.g. clicking 'Open in Browser' with blank query): switches tab without focusing search.
            self.assertTrue(pane_toggle.focus_asset_browser(search_text=None))
            self.assertIs(pane.currentTab(), browser_tab)
            tabs_mock.setCurrentIndex.assert_called_with(0)
            search_mock.setPlainText.assert_not_called()

            # Non-empty search query fills and focuses search bar.
            pane._current = parm_tab
            self.assertTrue(pane_toggle.focus_asset_browser(search_text='brick wall'))
            self.assertIs(pane.currentTab(), browser_tab)
            search_mock.setPlainText.assert_called_with('brick wall')
            search_mock.selectAll.assert_called_once()

    def test_find_browser_tab_caches_on_named_desktop_and_handles_deleted_prev_tab(self):
        import hou
        pane = _MockPane(77)
        parm_tab = _MockTab(hou.paneTabType.Parm, 'parm1', pane=pane)
        browser_tab = _MockTab(hou.paneTabType.PythonPanel, 'sal1', iface_name='SoulAssetBrowser', pane=pane)
        pane._tabs = [parm_tab, browser_tab]
        pane._current = parm_tab

        pane_tabs_calls = {'n': 0}

        def _pane_tabs():
            pane_tabs_calls['n'] += 1
            return list(pane._tabs)

        desktop = SimpleNamespace(
            name=lambda: 'Build',
            paneTabs=_pane_tabs,
            floatingPanels=lambda: [],
        )
        tabs_mock = MagicMock()
        hou.session.soul_asset_browser_panel = SimpleNamespace(
            isVisible=lambda: pane.currentTab() is browser_tab,
            _content=SimpleNamespace(_tabs=tabs_mock, _search=MagicMock()),
        )

        with patch.object(hou.ui, 'curDesktop', return_value=desktop):
            # Repeated toggles should reuse the cached browser tab without re-scanning desktop.paneTabs()
            self.assertTrue(pane_toggle.toggle_asset_browser())
            self.assertFalse(pane_toggle.toggle_asset_browser())
            self.assertTrue(pane_toggle.toggle_asset_browser())
            self.assertEqual(pane_tabs_calls['n'], 1)
            # Plain Alt+A toggle should not yank the user off their current sub-tab.
            tabs_mock.setCurrentIndex.assert_not_called()

            # Simulate Houdini ObjectWasDeleted on remembered previous tab
            class _DeadTab:
                def __eq__(self, _other):
                    raise RuntimeError('ObjectWasDeleted')

                def name(self):
                    raise RuntimeError('ObjectWasDeleted')

            key = pane_toggle._pane_key(pane, browser_tab)
            pane_toggle._PREV_TAB_BY_PANE[key] = (_DeadTab(), 'deleted_tab')
            self.assertFalse(pane_toggle.toggle_asset_browser())
            self.assertIs(pane.currentTab(), parm_tab)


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
        quick_search._PLACING = False
        quick_search.clear_search_caches()

    def test_parse_query_prefixes_and_tokens(self):
        self.assertEqual(quick_search.parse_query('m: Red Brick'), ('m', ['red', 'brick']))
        self.assertEqual(quick_search.parse_query('h:studio'), ('h', ['studio']))
        self.assertEqual(quick_search.parse_query('c:blur'), ('c', ['blur']))
        self.assertEqual(quick_search.parse_query('f:'), ('f', []))
        self.assertEqual(quick_search.parse_query('oak tree'), (None, ['oak', 'tree']))

    def test_opencl_prefix_and_lazy_subtitles_and_incremental_narrowing(self):
        ocl = _make_entry('Blur_Kernel', 'opencl', folder='COPs/Filters')
        mat = _make_entry('Brick_Material', 'material', folder='Walls')
        brick2 = _make_entry('Brick_Wall_Damaged', 'model', folder='Walls')
        brick3 = _make_entry('Bridge_Stone', 'model', folder='Props')
        favs = {quick_search.favorite_entry_key(brick3)}

        idx = quick_search.SearchIndex([mat, brick2, brick3, ocl])
        # Subtitles are computed lazily on demand rather than eagerly for every entry.
        self.assertEqual(idx._subtitles, {})
        sub = idx.subtitle_for(ocl)
        self.assertIn('OPENCL', sub)
        self.assertEqual(len(idx._subtitles), 1)

        # c: prefix filters OpenCL entries.
        self.assertEqual([e.name for e in idx.search('c: blur')], ['Blur_Kernel'])

        # Empty-query fast path respects recents > favorites > alphabetical.
        quick_search.record_recent_entry(mat)
        empty_res = idx.search('', favorites=favs, limit=4)
        self.assertEqual(empty_res[0].name, 'Brick_Material')
        self.assertEqual(empty_res[1].name, 'Bridge_Stone')

        # Incremental narrowing ('br' -> 'bri' -> 'brick') and widening ('brick' -> 'br')
        self.assertEqual(
            [e.name for e in idx.search('br', limit=10)],
            ['Brick_Material', 'Brick_Wall_Damaged', 'Bridge_Stone'],
        )
        self.assertEqual(
            [e.name for e in idx.search('bri', limit=10)],
            ['Brick_Material', 'Brick_Wall_Damaged', 'Bridge_Stone'],
        )
        self.assertEqual(
            [e.name for e in idx.search('brick', limit=10)],
            ['Brick_Material', 'Brick_Wall_Damaged'],
        )
        self.assertEqual(
            [e.name for e in idx.search('br', limit=10)],
            ['Brick_Material', 'Brick_Wall_Damaged', 'Bridge_Stone'],
        )

    def test_ranking_prefers_exact_and_prefix_and_recent(self):
        exact = _make_entry('Brick', 'material', folder='Walls')
        prefix = _make_entry('BrickWall', 'material', folder='Walls')
        substr = _make_entry('Old_Brick_01', 'material', folder='Walls')
        tagged = _make_entry('Wall_02', 'material', folder='Walls', tags=['brick'])
        folder_only = _make_entry('Mortar', 'material', folder='Bricks/Old')

        entries = [folder_only, tagged, substr, prefix, exact]
        res = quick_search.search_entries(entries, 'brick')
        self.assertEqual([e.name for e in res], ['Brick', 'BrickWall', 'Old_Brick_01', 'Wall_02', 'Mortar'])

        geo = _make_entry('Brick_Pillar', 'model')
        mat_only = quick_search.search_entries([exact, geo], 'g: brick')
        self.assertEqual([e.name for e in mat_only], ['Brick_Pillar'])

        favs = {quick_search.favorite_entry_key(tagged)}
        fav_res = quick_search.search_entries(entries, 'f: brick', favorites=favs)
        self.assertEqual([e.name for e in fav_res], ['Wall_02'])

        quick_search.record_recent_entry(substr)
        boosted = quick_search.search_entries([prefix, substr], 'rick')
        self.assertEqual(boosted[0].name, 'Old_Brick_01')

    def test_import_entry_interactive_focuses_pane_and_handles_cancel(self):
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
        mock_pane.setIsCurrentTab.assert_called_once()
        mock_pane.selectPosition.assert_called_once()
        mock_loader.set_drop_net_pos.assert_any_call(mock_pane, (12.5, -4.0))
        mock_loader.load.assert_called_once_with(entry, 'Karma', use_absolute=False)
        mock_loader.set_drop_net_pos.assert_called_with(None, None)

        mock_loader.reset_mock()
        mock_pane.selectPosition.side_effect = hou.OperationInterrupted('cancelled')
        with patch.object(hou.ui, 'curDesktop', return_value=desktop):
            ok_cancel = quick_search.import_entry_interactive(entry, panel_content=panel_content)
        self.assertFalse(ok_cancel)
        mock_loader.load.assert_not_called()

        mock_loader.reset_mock()
        mock_pane.selectPosition.side_effect = None
        mock_pane.selectPosition.return_value = None
        with patch.object(hou.ui, 'curDesktop', return_value=desktop):
            ok_none = quick_search.import_entry_interactive(entry, panel_content=panel_content)
        self.assertFalse(ok_none)
        mock_loader.load.assert_not_called()

    def test_search_index_caching_and_large_catalog_performance(self):
        import time

        entries = [
            _make_entry(f'Asset_{i:04d}', 'material' if i % 2 == 0 else 'model', folder=f'Cat{i % 20}/Sub')
            for i in range(10000)
        ]
        target = _make_entry('Hero_Brick_Wall', 'material', folder='Architecture/Bricks', tags=['weathered'])
        entries.append(target)
        entries.append(_make_entry('IgnoreFolder', 'folder'))

        idx1 = quick_search.get_search_index(entries)
        idx2 = quick_search.get_search_index(entries)
        self.assertIs(idx1, idx2)
        self.assertEqual(len(idx1), 10001)  # folder excluded

        t0 = time.perf_counter()
        for q in ('brick', 'm: hero brick', 'weathered', 'asset_1234', ''):
            res = idx1.search(q, limit=30)
            self.assertLessEqual(len(res), 30)
        elapsed = time.perf_counter() - t0
        self.assertLess(elapsed, 0.3)
        self.assertEqual(idx1.search('m: hero brick', limit=5)[0].name, 'Hero_Brick_Wall')

    def test_extract_panel_tags_prefers_in_memory_tag_index_without_sqlite(self):
        store_mock = MagicMock()
        panel_content = SimpleNamespace(
            _tag_index=SimpleNamespace(custom={'k1': {'stone'}}),
            _tag_store=store_mock,
        )
        tags = quick_search._extract_panel_tags(panel_content)
        self.assertEqual(tags, {'k1': {'stone'}})
        store_mock.assignments.assert_not_called()

    def test_icon_cache_bounded_lru(self):
        quick_search.clear_search_caches()
        with patch.object(quick_search, '_MAX_ICON_CACHE', 3):
            quick_search._put_icon_cache('a', 'icon_a')
            quick_search._put_icon_cache('b', 'icon_b')
            quick_search._put_icon_cache('c', 'icon_c')
            self.assertEqual(quick_search._get_icon_cache('a'), 'icon_a')
            quick_search._put_icon_cache('d', 'icon_d')
            self.assertIsNone(quick_search._get_icon_cache('b'))
            self.assertEqual(quick_search._get_icon_cache('a'), 'icon_a')
            self.assertEqual(quick_search._get_icon_cache('d'), 'icon_d')


if __name__ == '__main__':
    unittest.main()
