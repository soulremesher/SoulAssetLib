import contextlib
import json
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'python3.11libs'))

# Use Houdini's bundled PySide6 if not already in path
hbin = Path(sys.executable).parent.parent / 'bin'
if hasattr(os, 'add_dll_directory') and hbin.is_dir():
    os.add_dll_directory(str(hbin))
forced = Path(sys.executable).parent / 'lib' / 'site-packages-forced'
if forced.is_dir():
    sys.path.insert(0, str(forced))
try:
    import PySide6
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication(sys.argv[:1])
except ImportError:
    pass

# Ensure hou mock exists if running standalone outside Houdini
if 'hou' not in sys.modules or not hasattr(sys.modules['hou'], 'ui'):
    mock_hou = types.SimpleNamespace(
        ui=MagicMock(),
        paneTabType=types.SimpleNamespace(Parm=1),
        severityType=types.SimpleNamespace(Message=1, Warning=2, Error=3),
        applicationVersionString=lambda: '20.5',
        pwd=lambda: None,
        selectedNodes=lambda: [],
        undos=types.SimpleNamespace(group=lambda _: contextlib.nullcontext()),
        text=types.SimpleNamespace(expandString=lambda s: s),
    )
    if 'hou' in sys.modules:
        for k, v in mock_hou.__dict__.items():
            if not hasattr(sys.modules['hou'], k):
                setattr(sys.modules['hou'], k, v)
        mock_hou = sys.modules['hou']
    else:
        sys.modules['hou'] = mock_hou
    if not hasattr(mock_hou, 'session'):
        mock_hou.session = types.SimpleNamespace()
    if not hasattr(mock_hou, 'getenv'):
        mock_hou.getenv = lambda k: None
    if not hasattr(mock_hou, 'putenv'):
        mock_hou.putenv = lambda k, v: None
    if not hasattr(mock_hou, 'unsetenv'):
        mock_hou.unsetenv = lambda k: None
else:
    mock_hou = sys.modules['hou']

from soul_pipeline import material_presets
from soul_asset_browser.libraries.user import _node_tree_probe
from soul_asset_browser.libraries.base import AssetEntry
from soul_asset_browser.asset_loader import AssetLoader


class MockParm:
    def __init__(self, name, value, kind='Float'):
        self._name = name
        self.value = value
        self.kind = kind
    def name(self): return self._name
    def parmTemplate(self):
        return types.SimpleNamespace(
            type=lambda: types.SimpleNamespace(name=lambda: self.kind),
            label=lambda: self._name,
            menuItems=lambda: ('a', 'b')
        )
    def eval(self): return self.value
    def unexpandedString(self): return str(self.value)
    def keyframes(self): return ()
    def isLocked(self): return False
    def set(self, val, follow_parm_reference=False):
        self.value = val


class MockNode:
    def __init__(self, name='mat1', kind='standard_surface', parms=None):
        self._name = name
        self._kind = kind
        self._parms = {p.name(): p for p in (parms or [])}
        self._parent = None
    def name(self): return self._name
    def type(self):
        return types.SimpleNamespace(
            name=lambda: self._kind,
            category=lambda: types.SimpleNamespace(name=lambda: 'Vop')
        )
    def parms(self): return list(self._parms.values())
    def parm(self, name): return self._parms.get(name)
    def parent(self): return self._parent


class MaterialPresetsWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tmp_dir = self.tmp.name

    def test_preference_bindings_contain_material_directories(self):
        panel_path = ROOT / 'python3.11libs/soul_asset_browser/main_panel.py'
        source = panel_path.read_text(encoding='utf-8')
        self.assertIn("'_materials_save_dir', 'materials_save_dir'", source)
        self.assertIn("'_material_presets_save_dir', 'material_presets_save_dir'", source)
        self.assertIn("def save_material_preset(self, node=None):", source)
        self.assertIn("def save_material(self, node=None):", source)

    def test_node_tree_probe_recognizes_preset_json(self):
        preset_file = Path(self.tmp_dir) / 'test_preset.json'
        node = MockNode('test_node', 'karma_surface', [MockParm('roughness', 0.35)])
        data = material_presets.capture(node, 'My Preset')
        material_presets.save_preset_file(preset_file, data)

        is_tree, meta = _node_tree_probe(str(preset_file))
        self.assertTrue(is_tree)
        self.assertTrue(meta.get('is_material_preset'))
        self.assertEqual(meta.get('root_network_type'), 'karma_surface')
        self.assertEqual(meta.get('soul_format'), material_presets.FORMAT)

    def test_save_and_update_material_preset(self):
        preset_dir = Path(self.tmp_dir) / 'presets'
        preset_dir.mkdir()
        node = MockNode('gold_shader', 'principled_shader', [MockParm('roughness', 0.1), MockParm('metallic', 1.0)])

        # 1. Save
        preset_path = preset_dir / 'GoldLook.json'
        data1 = material_presets.capture(node, 'GoldLook')
        material_presets.save_preset_file(preset_path, data1)
        self.assertTrue(preset_path.exists())

        saved_data = json.loads(preset_path.read_text(encoding='utf-8'))
        first_id = saved_data.get('id')
        self.assertTrue(first_id)
        self.assertEqual(saved_data['parameters']['roughness']['value'], 0.1)

        # 2. Update with same name but new parm value
        node.parm('roughness').set(0.25)
        data2 = material_presets.capture(node, 'GoldLook')
        data2['id'] = first_id
        material_presets.save_preset_file(preset_path, data2)

        updated_data = json.loads(preset_path.read_text(encoding='utf-8'))
        self.assertEqual(updated_data.get('id'), first_id)
        self.assertEqual(updated_data['parameters']['roughness']['value'], 0.25)

    def test_preset_drop_mismatch_shows_error_and_does_not_apply(self):
        node = MockNode('car_paint', 'karma_surface', [MockParm('roughness', 0.15)])
        preset_data = material_presets.capture(node, 'CarPaintPreset')
        preset_file = Path(self.tmp_dir) / 'car_paint.json'
        material_presets.save_preset_file(preset_file, preset_data)

        entry = AssetEntry(
            name='CarPaintPreset',
            folder_path=str(preset_file.parent),
            asset_type='node_tree',
            metadata={
                'file': str(preset_file),
                'node_tree_meta': {
                    'is_material_preset': True,
                    'soul_format': material_presets.FORMAT,
                    'root_network_type': 'karma_surface',
                    'preset_data': preset_data,
                }
            }
        )

        loader = AssetLoader()
        mismatched_target = MockNode('brick_wall', 'principledshader', [MockParm('basecolor', 1.0)])
        loader._drop_light_target = mismatched_target

        mock_hou = sys.modules['hou']
        mock_hou.ui.displayMessage = MagicMock()

        result = loader._load_node_tree_impl(entry)
        self.assertIsNone(result)
        mock_hou.ui.displayMessage.assert_called_once()
        args, kwargs = mock_hou.ui.displayMessage.call_args
        self.assertIn("Cannot apply preset", args[0])

    def test_preset_drop_matching_applies_settings(self):
        source_node = MockNode('source', 'mtlxstandard_surface', [MockParm('specular_roughness', 0.12)])
        preset_data = material_presets.capture(source_node, 'SmoothMetal')
        preset_file = Path(self.tmp_dir) / 'smooth_metal.json'
        material_presets.save_preset_file(preset_file, preset_data)

        entry = AssetEntry(
            name='SmoothMetal',
            folder_path=str(preset_file.parent),
            asset_type='node_tree',
            metadata={
                'file': str(preset_file),
                'node_tree_meta': {
                    'is_material_preset': True,
                    'soul_format': material_presets.FORMAT,
                    'root_network_type': 'mtlxstandard_surface',
                    'preset_data': preset_data,
                }
            }
        )

        loader = AssetLoader()
        target_node = MockNode('target', 'mtlxstandard_surface', [MockParm('specular_roughness', 0.99)])
        loader._drop_light_target = target_node

        mock_hou = sys.modules['hou']
        mock_hou.ui.setStatusMessage = MagicMock()

        result = loader._load_node_tree_impl(entry)
        self.assertEqual(result, target_node)
        self.assertEqual(target_node.parm('specular_roughness').value, 0.12)
        mock_hou.ui.setStatusMessage.assert_called_once()

    def test_opmenu_contains_save_network_and_save_preset(self):
        opmenu_path = ROOT / 'OPmenu.xml'
        text = opmenu_path.read_text(encoding='utf-8')
        self.assertIn('soul_asset_browser_save_asset', text)
        self.assertIn('Save Asset [Soul]', text)
        self.assertIn('soul_update_asset', text)
        self.assertIn('Update Asset [Soul]', text)
        self.assertIn('soul_save_preset', text)
        self.assertIn('Save Preset [Soul]...', text)
        self.assertIn('panel.save_asset(', text)
        self.assertIn('panel.update_asset(', text)
        self.assertIn('save_preset_from_opmenu(', text)
        self.assertNotIn('soul_save_network', text)

    def test_panel_has_save_network_and_save_preset_and_aliases(self):
        from soul_asset_browser.main_panel import AssetBrowserPanel
        panel = AssetBrowserPanel()
        self.assertTrue(hasattr(panel, 'save_asset'))
        self.assertTrue(hasattr(panel, 'update_asset'))
        self.assertTrue(hasattr(panel, 'save_network'))
        self.assertTrue(hasattr(panel, 'save_preset'))
        self.assertTrue(hasattr(panel, 'save_material'))
        self.assertTrue(hasattr(panel, 'save_material_preset'))

    def test_per_asset_preset_crud_and_apply(self):
        asset_path = Path(self.tmp_dir) / 'Fence_Generator.hdanc'
        asset_path.write_text('dummy hda', encoding='utf-8')

        node = MockNode('fence1', 'Fence_Generator', [
            MockParm('height', 1.2),
            MockParm('posts', 5, kind='Int'),
        ])
        preset_data = material_presets.capture_for_asset([node], 'Small Fence 1')
        material_presets.save_asset_preset(asset_path, preset_data)

        presets = material_presets.list_asset_presets(asset_path)
        self.assertEqual(len(presets), 1)
        self.assertEqual(presets[0]['name'], 'Small Fence 1')

        # Apply to a newly placed HDA node
        placed = MockNode('fence2', 'Fence_Generator', [
            MockParm('height', 2.5),
            MockParm('posts', 10, kind='Int'),
        ])
        fetched = material_presets.get_asset_preset(asset_path, 'Small Fence 1')
        self.assertIsNotNone(fetched)
        material_presets.apply_to_asset_nodes([placed], fetched)
        self.assertEqual(placed.parm('height').value, 1.2)
        self.assertEqual(placed.parm('posts').value, 5)

        # Rename preset
        self.assertTrue(material_presets.rename_asset_preset(asset_path, 'Small Fence 1', 'Low Fence'))
        self.assertIsNone(material_presets.get_asset_preset(asset_path, 'Small Fence 1'))
        self.assertIsNotNone(material_presets.get_asset_preset(asset_path, 'Low Fence'))

        # Delete preset
        self.assertTrue(material_presets.delete_asset_preset(asset_path, 'Low Fence'))
        self.assertEqual(material_presets.list_asset_presets(asset_path), [])

    def test_preview_panel_hides_import_settings_and_shows_presets(self):
        from soul_asset_browser.preview_panel import PreviewPanel
        asset_path = Path(self.tmp_dir) / 'MyHDA.hda'
        asset_path.write_text('hda', encoding='utf-8')

        node = MockNode('my_hda1', 'MyHDA', [MockParm('scale', 0.5)])
        material_presets.save_asset_preset(
            asset_path,
            material_presets.capture_for_asset([node], 'Preset A')
        )

        preview = PreviewPanel()
        entry = AssetEntry(
            name='MyHDA',
            folder_path=str(asset_path.parent),
            asset_type='node_tree',
            metadata={'file': str(asset_path), 'hda_library': True}
        )
        preview.set_entry(entry)
        self.assertFalse(preview._settings_wrap.isVisibleTo(preview))
        self.assertTrue(preview._presets_wrap.isVisibleTo(preview))
        self.assertEqual(preview._presets_list.count(), 2)
        self.assertEqual(preview._presets_list.item(0).text(), 'Default')
        self.assertEqual(preview._presets_list.item(1).text(), 'Preset A')

        preview._presets_list.setCurrentRow(1)
        self.assertEqual(entry.metadata.get('selected_preset'), 'Preset A')

    def test_scanner_skips_standalone_preset_json_cards(self):
        from soul_asset_browser.libraries.user import UserLibraryProvider
        lib_dir = Path(self.tmp_dir) / 'user_lib'
        lib_dir.mkdir()
        preset_file = lib_dir / 'standalone_preset.json'
        node = MockNode('test_node', 'karma_surface', [MockParm('roughness', 0.35)])
        material_presets.save_preset_file(preset_file, material_presets.capture(node, 'Standalone'))

        provider = UserLibraryProvider('TestLib', str(lib_dir))
        entries = [e for e in provider.scan() if e.asset_type != 'folder']
        self.assertEqual(entries, [])

    def test_capture_handles_houdini_parent_multiparm_exception_and_skips_ramp_children(self):
        class _HoudiniStyleParm(MockParm):
            def __init__(self, name, value, kind='Float', parent_ramp=None):
                super().__init__(name, value, kind=kind)
                self._parent_ramp = parent_ramp

            def isMultiParmInstance(self):
                return self._parent_ramp is not None

            def parentMultiParm(self):
                if self._parent_ramp is None:
                    raise RuntimeError('This parameter is not a multiparm instance.')
                return self._parent_ramp

        ramp_parent = _HoudiniStyleParm('falloff', {'basis': ['Linear'], 'keys': [0.0], 'values': [1.0]}, kind='Ramp')
        ramp_child = _HoudiniStyleParm('falloff1pos', 0.0, kind='Float', parent_ramp=ramp_parent)
        scale_parm = _HoudiniStyleParm('scale', 2.5, kind='Float')
        hda_node = MockNode('my_hda1', 'MyHDA', [scale_parm, ramp_child])

        captured = material_presets.capture(hda_node, 'Look A')
        self.assertIn('scale', captured['parameters'])
        self.assertNotIn('falloff1pos', captured['parameters'])

        asset_captured = material_presets.capture_for_asset([hda_node], 'Look B')
        self.assertIn('scale', asset_captured['parameters'])
        self.assertNotIn('falloff1pos', asset_captured['parameters'])

    def test_resolve_asset_for_preset_supports_file_and_expanded_dir_hdas(self):
        from soul_asset_browser.main_panel import _BrowserContent

        file_hda = Path(self.tmp_dir) / 'Packed.hda'
        file_hda.write_text('hda', encoding='utf-8')
        dir_hda = Path(self.tmp_dir) / 'Expanded.hda'
        dir_hda.mkdir()
        (dir_hda / 'Sop_1Expanded').mkdir()

        def _make_hda_node(lib_path):
            n = MockNode('hda_inst', 'CustomHDA', [MockParm('scale', 1.0)])
            n.userData = lambda _k: None
            defn = types.SimpleNamespace(libraryFilePath=lambda: lib_path)
            n.type = lambda: types.SimpleNamespace(
                name=lambda: 'CustomHDA',
                category=lambda: types.SimpleNamespace(name=lambda: 'Sop'),
                definition=lambda: defn,
            )
            return n

        fake_panel = types.SimpleNamespace(
            _all_entries=[
                AssetEntry(
                    name='Packed',
                    folder_path=str(file_hda.parent),
                    asset_type='node_tree',
                    metadata={'file': str(file_hda).replace('\\', '/'), 'hda_library': True},
                ),
            ],
            _all_entries_flat=[
                AssetEntry(
                    name='Expanded',
                    folder_path=str(dir_hda.parent),
                    asset_type='node_tree',
                    metadata={'file': str(dir_hda).replace('\\', '/'), 'hda_library': True},
                ),
            ],
            _expand_path=lambda p: p,
            _is_user_lib_path=lambda _p: False,
        )

        # Packed file HDA matches _all_entries even with mixed slash style
        packed_node = _make_hda_node(str(file_hda))
        path1, nodes1 = _BrowserContent._resolve_asset_for_preset(fake_panel, [packed_node])
        self.assertEqual(os.path.normpath(path1), os.path.normpath(str(file_hda)))
        self.assertEqual(nodes1, [packed_node])

        # Expanded HDA directory matches _all_entries_flat
        expanded_node = _make_hda_node(str(dir_hda))
        path2, nodes2 = _BrowserContent._resolve_asset_for_preset(fake_panel, [expanded_node])
        self.assertEqual(os.path.normpath(path2), os.path.normpath(str(dir_hda)))
        self.assertEqual(nodes2, [expanded_node])

        # Unlisted expanded HDA inside user library resolves via _is_user_lib_path
        fake_panel._all_entries = []
        fake_panel._all_entries_flat = []
        fake_panel._is_user_lib_path = lambda _p: True
        path3, nodes3 = _BrowserContent._resolve_asset_for_preset(fake_panel, [expanded_node])
        self.assertEqual(os.path.normpath(path3), os.path.normpath(str(dir_hda)))
        self.assertEqual(nodes3, [expanded_node])

    def test_capture_for_asset_skips_internal_children_of_unlocked_custom_hda(self):
        hda_file = Path(self.tmp_dir) / 'RoofTilesGen.hdanc'
        hda_file.write_text('hda', encoding='utf-8')

        child_node = MockNode('internal_sop1', 'box', [MockParm('sizex', 1.0)])
        child_node.path = lambda: '/obj/geo1/RoofTilesGen1/internal_sop1'

        # Unlocked custom HDA (isEditable=True, non-$HFS libraryFilePath)
        hda_node = MockNode('RoofTilesGen1', 'RoofTilesGen', [MockParm('rows', 42, kind='Int')])
        hda_node.path = lambda: '/obj/geo1/RoofTilesGen1'
        hda_node.isEditable = lambda: True
        hda_node.isLockedHDA = lambda: False
        hda_node.allSubChildren = lambda: [child_node]
        defn = types.SimpleNamespace(libraryFilePath=lambda: str(hda_file))
        hda_node.type = lambda: types.SimpleNamespace(
            name=lambda: 'RoofTilesGen',
            category=lambda: types.SimpleNamespace(name=lambda: 'Sop'),
            definition=lambda: defn,
        )

        hda_payload = material_presets.capture_for_asset([hda_node], 'NES_RoofTiles')
        self.assertIn('rows', hda_payload['parameters'])
        self.assertNotIn('child_parameters', hda_payload)

        # Plain subnet / non-HDA container still captures children
        subnet = MockNode('subnet1', 'subnet', [MockParm('label', 'main', kind='String')])
        subnet.path = lambda: '/obj/geo1/subnet1'
        subnet.allSubChildren = lambda: [child_node]
        subnet.type = lambda: types.SimpleNamespace(
            name=lambda: 'subnet',
            category=lambda: types.SimpleNamespace(name=lambda: 'Sop'),
            definition=lambda: None,
        )
        child_node.path = lambda: '/obj/geo1/subnet1/internal_sop1'
        subnet_payload = material_presets.capture_for_asset([subnet], 'SubnetLook')
        self.assertIn('child_parameters', subnet_payload)
        self.assertIn('internal_sop1', subnet_payload['child_parameters'])

    def test_resolve_asset_for_preset_prefers_selected_hda_over_ancestor_userdata(self):
        from soul_asset_browser.main_panel import _BrowserContent

        hda_file = Path(self.tmp_dir) / 'FenceGen.hdanc'
        hda_file.write_text('hda', encoding='utf-8')
        parent_asset = Path(self.tmp_dir) / 'ParentAsset.json'
        parent_asset.write_text('{}', encoding='utf-8')

        parent_geo = MockNode('geo1', 'geo', [])
        parent_geo.userData = lambda k: str(parent_asset) if k == 'soul_asset_path' else None
        parent_geo.type = lambda: types.SimpleNamespace(
            name=lambda: 'geo',
            category=lambda: types.SimpleNamespace(name=lambda: 'Object'),
            definition=lambda: None,
        )

        hda_node = MockNode('FenceGen1', 'FenceGen', [MockParm('height', 2.0)])
        hda_node._parent = parent_geo
        hda_node.userData = lambda _k: None
        defn = types.SimpleNamespace(libraryFilePath=lambda: str(hda_file))
        hda_node.type = lambda: types.SimpleNamespace(
            name=lambda: 'FenceGen',
            category=lambda: types.SimpleNamespace(name=lambda: 'Sop'),
            definition=lambda: defn,
        )

        fake_panel = types.SimpleNamespace(
            _all_entries=[
                AssetEntry(
                    name='FenceGen',
                    folder_path=str(hda_file.parent),
                    asset_type='node_tree',
                    metadata={'file': str(hda_file), 'hda_library': True},
                ),
            ],
            _all_entries_flat=[],
            _expand_path=lambda p: p,
            _is_user_lib_path=lambda _p: False,
        )

        resolved_path, capture_nodes = _BrowserContent._resolve_asset_for_preset(fake_panel, [hda_node])
        self.assertEqual(os.path.normpath(resolved_path), os.path.normpath(str(hda_file)))
        self.assertEqual(capture_nodes, [hda_node])


if __name__ == '__main__':
    unittest.main()
