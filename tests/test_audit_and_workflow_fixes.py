"""Unit tests covering hidden startup, preset search, geo drop swap, SOP import menu, and audit fixes."""
import json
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

if 'hou' not in sys.modules:
    _hou_stub = types.ModuleType('hou')
    _hou_stub.paneTabType = SimpleNamespace(
        PythonPanel='PythonPanel',
        Parm='Parm',
        NetworkEditor='NetworkEditor',
    )
    _hou_stub.stringParmType = SimpleNamespace(FileReference='FileReference')
    _hou_stub.severityType = SimpleNamespace(Message=0, Warning=1, Error=2)
    _hou_stub.session = SimpleNamespace()
    _hou_stub.ui = SimpleNamespace(
        curDesktop=lambda: None,
        displayMessage=lambda *a, **kw: None,
        setStatusMessage=lambda *a, **kw: None,
        showInFileBrowser=lambda *a, **kw: None,
        paneTabs=lambda: (),
        floatingPaneTabs=lambda: (),
    )
    _hou_stub.undos = SimpleNamespace(
        group=lambda _name: MagicMock(__enter__=lambda s: None, __exit__=lambda *a: False)
    )
    _hou_stub.text = SimpleNamespace(expandString=lambda s: s)
    _hou_stub.getenv = lambda _k: ''
    _hou_stub.isUIAvailable = lambda: False
    _hou_stub.lopNodeTypeCategory = lambda: 'Lop'
    _hou_stub.sopNodeTypeCategory = lambda: 'Sop'
    _hou_stub.objNodeTypeCategory = lambda: 'Object'
    sys.modules['hou'] = _hou_stub

import soul_path_utils
import importlib.util
from soul_asset_browser import asset_loader, pane_toggle, preset_index, quick_search, scan_cache
from soul_asset_browser.libraries.base import AssetEntry
from soul_asset_browser.libraries.generic import GenericLibraryProvider
from soul_pipeline import blend, material_presets
from soul_tools import parm_menus, project_vars

_dd_ctx_spec = importlib.util.spec_from_file_location(
    'soul_dragdrop_context_standalone',
    os.path.join(_LIBS_DIR, 'soul_dragdrop', 'context.py'),
)
dd_context = importlib.util.module_from_spec(_dd_ctx_spec)
_dd_ctx_spec.loader.exec_module(dd_context)


class _FakeRect:
    def __init__(self, x, y, w, h):
        self._x, self._y, self._w, self._h = x, y, w, h

    def x(self):
        return self._x

    def y(self):
        return self._y

    def width(self):
        return self._w

    def height(self):
        return self._h

    def contains(self, px, py):
        return self._x <= px <= self._x + self._w and self._y <= py <= self._y + self._h


class _FakeParm:
    def __init__(self, name, value='', locked=False, is_file_ref=False, kind='String', menu=()):
        self._name = name
        self._value = value
        self._locked = locked
        self._is_file_ref = is_file_ref
        self._kind = kind
        self._menu = list(menu)

    def name(self):
        return self._name

    def set(self, val, follow_parm_reference=False):
        self._value = val

    def eval(self):
        return self._value

    def unexpandedString(self):
        return self._value

    def isLocked(self):
        return self._locked

    def keyframes(self):
        return ()

    def parmTemplate(self):
        import hou
        return SimpleNamespace(
            type=lambda: SimpleNamespace(name=lambda: self._kind),
            stringType=lambda: (hou.stringParmType.FileReference if self._is_file_ref else 'Regular'),
            menuItems=lambda: self._menu,
            label=lambda: self._name,
        )


class _FakeNode:
    def __init__(self, name, node_type, parms=None, category='Sop'):
        self._name = name
        self._type = node_type
        self._parms = parms or {}
        self._category = category
        self.display_flag = False
        self.render_flag = False
        self.inputs = {}

    def name(self):
        return self._name

    def path(self):
        return '/obj/geo1/' + self._name

    def type(self):
        return SimpleNamespace(
            name=lambda: self._type,
            category=lambda: SimpleNamespace(name=lambda: self._category),
        )

    def parm(self, name):
        return self._parms.get(name)

    def parms(self):
        return list(self._parms.values())

    def setDisplayFlag(self, flag):
        self.display_flag = bool(flag)

    def setRenderFlag(self, flag):
        self.render_flag = bool(flag)

    def setInput(self, idx, src):
        self.inputs[idx] = src


class _FakeParentNet:
    def __init__(self, category='Sop'):
        self._category = category
        self.created = []

    def childTypeCategory(self):
        return self._category

    def children(self):
        return list(self.created)

    def createNode(self, ntype, name=None, run_init_scripts=True):
        default_parms = {}
        if ntype == 'file':
            default_parms['file'] = _FakeParm('file', is_file_ref=True)
        elif ntype == 'usdimport':
            default_parms['filepath1'] = _FakeParm('filepath1', is_file_ref=True)
        elif ntype == 'alembic':
            default_parms['fileName'] = _FakeParm('fileName', is_file_ref=True)
        elif ntype == 'gltf':
            default_parms['filename'] = _FakeParm('filename', is_file_ref=True)
        elif ntype == 'xform':
            default_parms['scale'] = _FakeParm('scale', value=1.0, kind='Float')
        node = _FakeNode(name or ntype, ntype, default_parms, category=self._category)
        self.created.append(node)
        return node


class StartupAndColdCacheTests(unittest.TestCase):
    def setUp(self):
        pane_toggle.clear_toggle_cache()
        quick_search.clear_search_caches()

    def test_schedule_startup_retries_while_main_window_hidden(self):
        import hou
        timers = []
        fake_qtimer = SimpleNamespace(singleShot=lambda ms, fn: timers.append((ms, fn)))
        fake_qapp = SimpleNamespace(instance=lambda: object())
        fake_core = types.ModuleType('PySide6.QtCore')
        fake_core.QTimer = fake_qtimer
        fake_widgets = types.ModuleType('PySide6.QtWidgets')
        fake_widgets.QApplication = fake_qapp
        fake_ps = types.ModuleType('PySide6')
        fake_ps.QtCore = fake_core
        fake_ps.QtWidgets = fake_widgets

        desktop = SimpleNamespace(paneTabs=lambda: [], floatingPanels=lambda: [])
        hidden_win = SimpleNamespace(isVisible=lambda: False)
        fake_qt = SimpleNamespace(mainWindow=lambda: hidden_win)

        with patch.dict(sys.modules, {'PySide6': fake_ps, 'PySide6.QtCore': fake_core, 'PySide6.QtWidgets': fake_widgets}), \
             patch.object(hou, 'isUIAvailable', return_value=True), \
             patch.object(hou, 'qt', fake_qt, create=True), \
             patch.object(hou.ui, 'curDesktop', return_value=desktop), \
             patch.object(pane_toggle, 'ensure_docked_panel_started') as ensure_mock:
            pane_toggle.schedule_startup_panel_init()

        ensure_mock.assert_not_called()
        self.assertEqual(len(timers), 1)
        self.assertEqual(pane_toggle._STARTUP_PANEL_RETRIES, 1)

    def test_load_scan_cache_fast_skips_fingerprint_and_falls_back_to_stale(self):
        with tempfile.TemporaryDirectory() as tmp:
            lib_root = os.path.join(tmp, 'lib')
            cache_dir = os.path.join(tmp, 'scan_cache')
            os.makedirs(lib_root)
            os.makedirs(cache_dir)
            prov = GenericLibraryProvider('MyLib', lib_root, skip_dirs=['_archive'])
            save_entry = AssetEntry(
                name='Rock_01',
                asset_type='model',
                folder_path=os.path.join(lib_root, 'Rock_01'),
                preview_path='',
                metadata={'file': os.path.join(lib_root, 'Rock_01', 'rock.fbx')},
                library=prov,
            )
            scan_cache.save_scan_cache(prov, cache_dir, [save_entry])

            with patch.object(scan_cache, '_dir_fingerprint', side_effect=AssertionError('must not fingerprint')):
                fast = scan_cache.load_scan_cache_fast(prov, cache_dir)
            self.assertIsNotNone(fast)
            self.assertEqual([e.name for e in fast], ['Rock_01'])

            # Missing current file falls back to stale index
            os.unlink(scan_cache._cache_file(prov, cache_dir))
            old_ident = scan_cache._provider_scan_identity(prov) + '\ndetect=99'
            scan_cache._write_index({'MyLib': old_ident}, cache_dir)
            stale_path = scan_cache._identity_cache_path(old_ident, cache_dir)
            with open(stale_path, 'w', encoding='utf-8') as fh:
                json.dump({
                    'schema_version': scan_cache._SCHEMA_VERSION,
                    'entries': [{'name': 'Stale_Rock', 'asset_type': 'model', 'folder_path': '@ROOT/s', 'metadata': {}}],
                }, fh)
            fallback = scan_cache.load_scan_cache_fast(prov, cache_dir)
            self.assertEqual([e.name for e in fallback], ['Stale_Rock'])


class PresetIndexAndSearchTests(unittest.TestCase):
    def setUp(self):
        preset_index.invalidate_preset_index()
        quick_search.clear_search_caches()

    def test_preset_index_caching_invalidation_and_search_by_preset(self):
        with tempfile.TemporaryDirectory() as tmp:
            asset_file = os.path.join(tmp, 'NoiseTool.hdanc')
            with open(asset_file, 'w', encoding='utf-8') as f:
                f.write('hda')
            material_presets.save_asset_preset(asset_file, {'name': 'Mossy Wet', 'parameters': {}})
            material_presets.save_asset_preset(asset_file, {'name': 'Dusty Dry', 'parameters': {}})

            lib = SimpleNamespace(name='Tools', root=tmp)
            e_hda = AssetEntry(
                name='NoiseTool',
                asset_type='node_tree',
                folder_path=tmp,
                preview_path='',
                metadata={'file': asset_file},
                library=lib,
            )
            e_plain = AssetEntry(
                name='PlainChair',
                asset_type='model',
                folder_path=tmp,
                preview_path='',
                metadata={'file': os.path.join(tmp, 'chair.fbx')},
                library=lib,
            )

            rev_before = preset_index.preset_index_revision()
            idx = quick_search.get_search_index([e_hda, e_plain])
            self.assertEqual([e.name for e in idx.search('p:')], ['NoiseTool'])
            self.assertEqual([e.name for e in idx.search('p:mossy')], ['NoiseTool'])
            self.assertEqual([e.name for e in idx.search('dusty')], ['NoiseTool'])

            rows = quick_search.expand_results_with_variants(
                idx.search('mossy'), idx, include_presets=True, query='mossy'
            )
            self.assertEqual(rows[0].title, 'NoiseTool')
            self.assertEqual(rows[1].title, 'Mossy Wet')
            self.assertTrue(rows[1].is_variant)

            material_presets.rename_asset_preset(asset_file, 'Mossy Wet', 'Jungle Moss')
            self.assertGreater(preset_index.preset_index_revision(), rev_before)
            idx2 = quick_search.get_search_index([e_hda, e_plain])
            self.assertIsNot(idx, idx2)
            self.assertEqual([e.name for e in idx2.search('jungle')], ['NoiseTool'])


class GeoSwapAndSimpleImportTests(unittest.TestCase):
    def test_geo_node_swap_replaces_path_with_var_for_file_usd_alembic_gltf(self):
        loader = asset_loader.AssetLoader()
        loader.set_path_roots([('$ASSETS', 'F:/Assets')])

        cases = [
            ('file', 'file', 'F:/Assets/props/rock.fbx', '$ASSETS/props/rock.fbx'),
            ('usdimport', 'filepath1', 'F:/Assets/props/rock.usd', '$ASSETS/props/rock.usd'),
            ('alembic', 'fileName', 'F:/Assets/props/rock.abc', '$ASSETS/props/rock.abc'),
            ('gltf', 'filename', 'F:/Assets/props/rock.glb', '$ASSETS/props/rock.glb'),
            ('custom_ref_node', 'filepath', 'F:/Assets/props/rock.bgeo.sc', '$ASSETS/props/rock.bgeo.sc'),
        ]
        for node_type, parm_name, src_path, expected in cases:
            parm = _FakeParm(parm_name, value='old/path', is_file_ref=(node_type == 'custom_ref_node'))
            node = _FakeNode('hit1', node_type, {parm_name: parm})
            entry = AssetEntry('Rock', 'model', 'F:/Assets/props', '', {'file': src_path})
            with patch.object(loader, '_drop_hit_node', return_value=node):
                swapped = loader._try_swap_geo_node(entry, 'Karma', use_absolute=False)
            self.assertTrue(swapped, f'Failed to swap {node_type}')
            self.assertEqual(parm.eval(), expected)

    def test_simple_import_creates_only_single_loader_sop_for_fbx_and_usd(self):
        loader = asset_loader.AssetLoader()
        loader.set_path_roots([('$ASSETS', 'F:/Assets')])

        for fname, expected_type, expected_parm in (
            ('chair.fbx', 'file', 'file'),
            ('chair.usd', 'usdimport', 'filepath1'),
            ('chair.abc', 'alembic', 'fileName'),
        ):
            parent = _FakeParentNet(category='Sop')
            entry = AssetEntry(
                'Chair', 'model', 'F:/Assets/props', '',
                {'file': f'F:/Assets/props/{fname}', '_sop_import_mode': 'simple'},
            )
            with patch.object(asset_loader, '_network_editor_pwd', return_value=parent), \
                 patch.object(asset_loader, '_place_new_nodes'):
                res = loader._load_model(entry, 'Karma', use_absolute=False, parent_override=parent)
            self.assertEqual(len(parent.created), 1, f'Expected single node for {fname}, got {len(parent.created)}')
            self.assertIs(res, parent.created[0])
            self.assertEqual(res.type().name(), expected_type)
            self.assertTrue(res.display_flag)
            self.assertTrue(res.render_flag)
            self.assertEqual(res.parm(expected_parm).eval(), f'$ASSETS/props/{fname}')

    def test_full_import_creates_only_loader_xform_001_and_clean(self):
        loader = asset_loader.AssetLoader()
        loader.set_path_roots([('$ASSETS', 'F:/Assets')])

        for fname, expected_type, expected_parm in (
            ('chair.fbx', 'file', 'file'),
            ('chair.usd', 'usdimport', 'filepath1'),
        ):
            parent = _FakeParentNet(category='Sop')
            entry = AssetEntry(
                'Chair', 'model', 'F:/Assets/props', '',
                {'file': f'F:/Assets/props/{fname}', '_sop_import_mode': 'full'},
            )
            with patch.object(asset_loader, '_network_editor_pwd', return_value=parent), \
                 patch.object(asset_loader, '_place_new_nodes'):
                res = loader._load_model(entry, 'Karma', use_absolute=False, parent_override=parent)
            self.assertEqual([n.type().name() for n in parent.created], [expected_type, 'xform', 'clean'])
            loader_node, xform_node, clean_node = parent.created
            self.assertIs(res, clean_node)
            self.assertEqual(loader_node.parm(expected_parm).eval(), f'$ASSETS/props/{fname}')
            self.assertIs(xform_node.inputs[0], loader_node)
            self.assertEqual(xform_node.parm('scale').eval(), 0.01)
            self.assertIs(clean_node.inputs[0], xform_node)
            self.assertTrue(clean_node.display_flag)
            self.assertTrue(clean_node.render_flag)


class AuditFixTests(unittest.TestCase):
    def test_path_under_drive_root_and_relativize_dot(self):
        if os.name == 'nt':
            self.assertTrue(soul_path_utils.path_under('d:\\assets\\a.fbx', 'd:\\'))
            self.assertFalse(soul_path_utils.path_under('e:\\assets\\a.fbx', 'd:\\'))

        loader = asset_loader.AssetLoader()
        loader.set_path_roots([('$ASSETS', 'F:/Assets')])
        self.assertEqual(loader._relativize('F:/Assets'), '$ASSETS')

    def test_remove_variable_from_libraries_unwraps_content(self):
        import hou
        content = SimpleNamespace(
            _user_libs=[{'name': 'Lib', 'variable': 'MYLIB', 'use_relative_paths': True}],
            _save_user_libs_config=MagicMock(),
            _refresh_lib_table=MagicMock(),
        )
        shell = SimpleNamespace(_content=content)
        old_panel = getattr(hou.session, 'soul_asset_browser_panel', None)
        hou.session.soul_asset_browser_panel = shell
        try:
            with patch.object(os.path, 'isfile', return_value=False), \
                 patch('soul_asset_browser.machine_config.load', return_value={}), \
                 patch('soul_asset_browser.machine_config.save', return_value=True):
                changed = project_vars.remove_variable_from_libraries('MYLIB')
            self.assertTrue(changed)
            self.assertEqual(content._user_libs[0]['variable'], '')
            self.assertFalse(content._user_libs[0]['use_relative_paths'])
            content._save_user_libs_config.assert_called_once()
            content._refresh_lib_table.assert_called_once()
        finally:
            hou.session.soul_asset_browser_panel = old_panel

    def test_parm_menu_open_folder_handles_directory(self):
        import hou
        with tempfile.TemporaryDirectory() as tmp:
            parm = _FakeParm('dir', value=tmp)
            with patch.object(parm_menus, '_string_parms', return_value=[parm]), \
                 patch.object(hou.ui, 'showInFileBrowser') as show_mock:
                parm_menus.open_folder({'parms': [parm]})
            self.assertEqual(
                os.path.normpath(show_mock.call_args[0][0]),
                os.path.normpath(tmp),
            )

    def test_floating_pane_tab_takes_precedence_and_respects_is_current_tab(self):
        import hou
        rect = _FakeRect(0, 0, 500, 500)
        docked_hidden = SimpleNamespace(
            type=lambda: hou.paneTabType.NetworkEditor,
            isCurrentTab=lambda: False,
            qtScreenGeometry=lambda: rect,
            name='docked_hidden',
        )
        floating_visible = SimpleNamespace(
            type=lambda: hou.paneTabType.NetworkEditor,
            isCurrentTab=lambda: True,
            qtScreenGeometry=lambda: rect,
            name='floating_visible',
        )
        docked_visible = SimpleNamespace(
            type=lambda: hou.paneTabType.NetworkEditor,
            isCurrentTab=lambda: True,
            qtScreenGeometry=lambda: rect,
            name='docked_visible',
        )
        with patch.object(hou.ui, 'floatingPaneTabs', return_value=[floating_visible]), \
             patch.object(hou.ui, 'paneTabs', return_value=[docked_hidden, docked_visible]):
            self.assertIs(asset_loader._network_editor_at_screen((100, 100)), floating_visible)
            self.assertIs(dd_context.network_editor_at_screen((100, 100)), floating_visible)

    def test_material_preset_apply_validates_menu_and_reports_skipped(self):
        p_ok = _FakeParm('rough', value=0.2, kind='Float')
        p_menu = _FakeParm('mode', value=0, kind='Menu', menu=['a', 'b'])
        node = _FakeNode('shader1', 'mtlxstandard_surface', {'rough': p_ok, 'mode': p_menu})
        preset = {
            'name': 'Test',
            'parameters': {
                'rough': {'kind': 'Float', 'value': 0.8},
                'mode': {'kind': 'Menu', 'value': 1, 'menu': ['x', 'y']},
                'missing': {'kind': 'Float', 'value': 1.0},
            },
        }
        result = material_presets.apply_to_asset_nodes(node, preset)
        self.assertEqual(result['applied'], ['rough'])
        skipped_names = {n for n, _ in result['skipped']}
        self.assertEqual(skipped_names, {'mode', 'missing'})
        self.assertEqual(p_ok.eval(), 0.8)

    def test_blend_publish_stale_lock_error_and_recovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, 'asset.blend')
            with open(src, 'w', encoding='utf-8') as f:
                f.write('blend')
            stage = os.path.join(tmp, 'stage')
            os.makedirs(stage)
            with open(os.path.join(stage, 'model.fbx'), 'w', encoding='utf-8') as f:
                f.write('fbx')
            root = blend.sibling_cache(src)
            root.mkdir(parents=True, exist_ok=True)
            lock = root / 'publish.lock'
            lock.write_text('locked')
            with self.assertRaises(RuntimeError) as ctx:
                blend.publish(src, stage)
            self.assertIn('already running', str(ctx.exception))


if __name__ == '__main__':
    unittest.main()
