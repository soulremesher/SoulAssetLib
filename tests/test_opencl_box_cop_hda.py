import os
import sys
import tempfile
import types
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_LIBS_DIR = os.path.join(_REPO_ROOT, 'python3.11libs')
if _LIBS_DIR not in sys.path or sys.path[0] != _LIBS_DIR:
    sys.path.insert(0, _LIBS_DIR)

# Ensure worktree modules win even if Houdini's installed package pre-loaded soul_asset_browser.
_norm_worktree = os.path.normcase(os.path.abspath(_LIBS_DIR))
for _mod_name in list(sys.modules):
    if _mod_name == 'soul_asset_browser' or _mod_name.startswith('soul_asset_browser.'):
        _mod_file = getattr(sys.modules[_mod_name], '__file__', None) or ''
        if _mod_file and not os.path.normcase(os.path.abspath(_mod_file)).startswith(_norm_worktree):
            del sys.modules[_mod_name]


def _install_hou_stub():
    if 'hou' in sys.modules:
        hou_mod = sys.modules['hou']
        if not hasattr(hou_mod, 'ui'):
            hou_mod.ui = SimpleNamespace(
                curDesktop=lambda: None,
                displayMessage=lambda *a, **kw: 0,
                readInput=lambda *a, **kw: (0, ''),
                setStatusMessage=lambda *a, **kw: None,
            )
        return hou_mod
    hou_mod = types.ModuleType('hou')
    hou_mod.paneTabType = SimpleNamespace(
        PythonPanel='PythonPanel',
        Parm='Parm',
        NetworkEditor='NetworkEditor',
    )
    hou_mod.parmData = SimpleNamespace(Int='Int', Toggle='Toggle', String='String', Float='Float')
    hou_mod.OperationInterrupted = type('OperationInterrupted', (Exception,), {})
    hou_mod.OperationFailed = type('OperationFailed', (Exception,), {})
    hou_mod.severityType = SimpleNamespace(Message=0, Warning=1, Error=2)
    hou_mod.rampParmType = SimpleNamespace(Float='Float', Color='Color')
    hou_mod.session = SimpleNamespace()
    hou_mod.ui = SimpleNamespace(
        curDesktop=lambda: None,
        displayMessage=lambda *a, **kw: 0,
        readInput=lambda *a, **kw: (0, ''),
        setStatusMessage=lambda *a, **kw: None,
    )
    hou_mod.undos = SimpleNamespace(
        group=lambda _name: MagicMock(__enter__=lambda s: None, __exit__=lambda *a: False)
    )
    hou_mod.isUIAvailable = lambda: False
    hou_mod.lopNodeTypeCategory = lambda: 'Lop'
    hou_mod.sopNodeTypeCategory = lambda: 'Sop'
    hou_mod.objNodeTypeCategory = lambda: 'Object'
    hou_mod.copNodeTypeCategory = lambda: 'Cop'
    hou_mod.chopNodeTypeCategory = lambda: 'Chop'
    hou_mod.chopNetNodeTypeCategory = lambda: 'ChopNet'
    hou_mod.text = SimpleNamespace()
    hou_mod.Vector2 = lambda x, y=0.0: (x, y)
    hou_mod.pwd = lambda: None
    sys.modules['hou'] = hou_mod
    return hou_mod


_install_hou_stub()

from soul_asset_browser import asset_loader, viewport_thumbs
from soul_asset_browser.libraries.base import AssetEntry


class _FakeParm:
    def __init__(self, name, value='', data_type='String'):
        self._name = name
        self._val = value
        self._data_type = data_type

    def name(self):
        return self._name

    def description(self):
        return self._name

    def parmTemplate(self):
        dt = self._data_type
        return SimpleNamespace(dataType=lambda: SimpleNamespace(name=lambda: dt))

    def set(self, val):
        self._val = val

    def eval(self):
        return self._val

    def evalAsInt(self):
        return int(self._val or 0)

    def evalAsString(self):
        return str(self._val or '')

    def deleteAllKeyframes(self):
        pass


class _FakeNode:
    def __init__(self, node_type, category='Cop', name='node1', parent=None,
                 parms=None, is_subnet=False):
        self._type_name = node_type
        self._cat_name = category
        self._name = name
        self._parent = parent
        self._children = []
        self._parms = parms or {}
        self._is_subnet = is_subnet
        self._selected = False

    def type(self):
        return SimpleNamespace(
            name=lambda: self._type_name,
            category=lambda: SimpleNamespace(name=lambda: self._cat_name),
        )

    def childTypeCategory(self):
        return SimpleNamespace(name=lambda: self._cat_name)

    def name(self):
        return self._name

    def path(self):
        return f'/img/copnet1/{self._name}'

    def parent(self):
        return self._parent

    def children(self):
        return list(self._children)

    def isSubNetwork(self):
        return self._is_subnet

    def parms(self):
        return list(self._parms.values())

    def parm(self, name):
        return self._parms.get(name)

    def setSelected(self, sel, clear_all_selected=False):
        self._selected = sel


class _FakeNetwork(_FakeNode):
    def __init__(self, category='Cop', node_type='copnet', name='copnet1', boxes=()):
        super().__init__(node_type=node_type, category=category, name=name)
        self._boxes = list(boxes)

    def networkBoxes(self):
        return list(self._boxes)

    def createNode(self, node_type, node_name=None):
        child = _FakeNode(node_type=node_type, category=self._cat_name,
                          name=node_name or node_type, parent=self)
        self._children.append(child)
        return child


class _FakeBox:
    def __init__(self, pos, size, minimized=False, parent=None):
        self._pos = pos
        self._size = size
        self._minimized = minimized
        self._parent = parent
        self._items = []

    def position(self):
        return self._pos

    def size(self):
        return self._size

    def isMinimized(self):
        return self._minimized

    def nodes(self):
        return list(self._items)

    def addItem(self, item):
        self._items.append(item)

    def parent(self):
        return self._parent


class OpenCLSaveTests(unittest.TestCase):
    def test_save_dragged_opencl_nodes_writes_cl_files(self):
        from soul_asset_browser import main_panel

        browser = main_panel._BrowserContent.__new__(main_panel._BrowserContent)
        browser._loader = SimpleNamespace(
            palette_from_nodes=lambda nodes: None,
            _ramp_parm_for=lambda n: None,
        )
        browser._is_user_lib_path = lambda p: True
        browser._is_under_readonly_lib = lambda p: False
        browser._confirm_overwrite = lambda p: True
        browser._reserve_cap_saves = lambda paths: True
        browser._provider_for_path = lambda p: None
        browser._load_libraries = MagicMock()

        cl_code = '#runover firstlayer\n@KERNEL\n{\n}\n'
        ocl_node = _FakeNode(
            node_type='opencl',
            category='Cop',
            name='edge_detect',
            parms={'kernelcode': _FakeParm('kernelcode', cl_code)},
        )
        # Ensure children() is empty (typical opencl node), which previously fell into flat-group JSON
        self.assertEqual(ocl_node.children(), [])

        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(main_panel.session_snapshot, 'invalidate_paths'), \
                 patch.object(main_panel.usd_catalog, 'release_failed_cap_saves'), \
                 patch('hou.ui.readInput', return_value=(0, 'edge_detect.cl')), \
                 patch('hou.ui.setStatusMessage') as status_mock:
                browser._save_dragged_networks([ocl_node], tmp)

            saved_cl = os.path.join(tmp, 'edge_detect.cl')
            self.assertTrue(os.path.isfile(saved_cl))
            self.assertFalse(os.path.exists(os.path.join(tmp, 'edge_detect.json')))
            self.assertFalse(os.path.exists(os.path.join(tmp, 'edge_detect.cl.cl')))
            with open(saved_cl, 'r', encoding='utf-8') as fh:
                self.assertEqual(fh.read(), cl_code)
            status_mock.assert_called_once()

    def test_save_dragged_multiple_opencl_nodes_and_empty_code_warning(self):
        from soul_asset_browser import main_panel

        browser = main_panel._BrowserContent.__new__(main_panel._BrowserContent)
        browser._loader = SimpleNamespace(
            palette_from_nodes=lambda nodes: None,
            _ramp_parm_for=lambda n: None,
        )
        browser._is_user_lib_path = lambda p: True
        browser._is_under_readonly_lib = lambda p: False
        browser._confirm_overwrite = lambda p: True
        browser._reserve_cap_saves = lambda paths: True
        browser._provider_for_path = lambda p: None
        browser._load_libraries = MagicMock()

        ocl_a = _FakeNode(
            node_type='opencl', category='Cop', name='blur_a',
            parms={'kernelcode': _FakeParm('kernelcode', '@KERNEL { }\n')},
        )
        ocl_empty = _FakeNode(
            node_type='opencl', category='Cop', name='empty_b',
            parms={'kernelcode': _FakeParm('kernelcode', '   ')},
        )

        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(main_panel.session_snapshot, 'invalidate_paths'), \
                 patch.object(main_panel.usd_catalog, 'release_failed_cap_saves'), \
                 patch('hou.ui.readInput', return_value=(0, '')), \
                 patch('hou.ui.displayMessage') as warn_mock:
                browser._save_dragged_networks([ocl_a, ocl_empty], tmp)

            self.assertTrue(os.path.isfile(os.path.join(tmp, 'blur_a.cl')))
            self.assertFalse(os.path.exists(os.path.join(tmp, 'empty_b.cl')))
            warn_mock.assert_called_once()


class NetworkBoxContainmentTests(unittest.TestCase):
    def test_network_box_contains_pos_rejects_below_and_minimized(self):
        # Houdini box position is bottom-left (0, 0), size is (10, 5) => y in [0, 5].
        box = _FakeBox(pos=(0.0, 0.0), size=(10.0, 5.0), minimized=False)
        self.assertTrue(asset_loader._network_box_contains_pos(box, (5.0, 2.5)))
        self.assertTrue(asset_loader._network_box_contains_pos(box, (0.0, 0.0)))
        self.assertTrue(asset_loader._network_box_contains_pos(box, (10.0, 5.0)))
        # Previously y_down = bpos[1] - bsize[1] erroneously matched y in [-5, 0)!
        self.assertFalse(asset_loader._network_box_contains_pos(box, (5.0, -2.5)))
        self.assertFalse(asset_loader._network_box_contains_pos(box, (5.0, -0.1)))
        self.assertFalse(asset_loader._network_box_contains_pos(box, (5.0, 5.1)))

        minimized_box = _FakeBox(pos=(0.0, 0.0), size=(10.0, 5.0), minimized=True)
        self.assertFalse(asset_loader._network_box_contains_pos(minimized_box, (5.0, 2.5)))

    def test_network_box_at_cursor_ignores_neighbor_and_minimized(self):
        box_above = _FakeBox(pos=(0.0, 0.0), size=(10.0, 5.0), minimized=False)
        net = _FakeNetwork(boxes=[box_above])
        pane = SimpleNamespace(
            pwd=lambda: net,
            posToScreen=lambda p: p,
            networkItemsInBox=lambda p1, p2: [],
        )
        self.assertIsNone(asset_loader._network_box_at_cursor(pane, (5.0, -2.5)))
        self.assertIs(asset_loader._network_box_at_cursor(pane, (5.0, 2.5)), box_above)

        min_box = _FakeBox(pos=(0.0, 0.0), size=(10.0, 5.0), minimized=True)
        pane_min = SimpleNamespace(
            pwd=lambda: _FakeNetwork(boxes=[min_box]),
            posToScreen=lambda p: p,
            networkItemsInBox=lambda p1, p2: [(min_box, 'box', -1)],
        )
        self.assertIsNone(asset_loader._network_box_at_cursor(pane_min, (5.0, 2.5)))

    def test_end_batch_clears_drop_box_state(self):
        loader = asset_loader.AssetLoader()
        loader._drop_box_parent = object()
        loader._drop_box_before = set()
        with patch.object(viewport_thumbs, 'resume'):
            loader.end_batch()
        self.assertIsNone(loader._drop_box_parent)
        self.assertIsNone(loader._drop_box_before)


class CopPbrHdaDropTests(unittest.TestCase):
    def _make_hda(self, base_prefix='basecolor'):
        parms = {
            f'map_{base_prefix}': _FakeParm(f'map_{base_prefix}', 'old/base.png', 'String'),
            f'use_{base_prefix}': _FakeParm(f'use_{base_prefix}', 0, 'Int'),
            'map_normal': _FakeParm('map_normal', 'old/norm.png', 'String'),
            'use_normal': _FakeParm('use_normal', 1, 'Int'),
            'map_roughness': _FakeParm('map_roughness', '', 'String'),
            'use_roughness': _FakeParm('use_roughness', 0, 'Int'),
            'map_metalness': _FakeParm('map_metalness', 'old/metal.png', 'String'),
            'use_metalness': _FakeParm('use_metalness', 1, 'Int'),
            'map_height': _FakeParm('map_height', 'old/height.png', 'String'),
            'use_height': _FakeParm('use_height', 1, 'Int'),
        }
        return _FakeNode(
            node_type='soul_pbr_cop_hda',
            category='Cop',
            name='pbr_hda1',
            parms=parms,
            is_subnet=True,
        )

    def _make_pbr_entry(self, channels, map_choice=None):
        md = {'channels': channels}
        if map_choice is not None:
            md['_pbr_map_choice'] = map_choice
        return AssetEntry(
            name='stone_pbr',
            asset_type='pbr',
            folder_path='/tmp/stone',
            metadata=md,
        )

    def test_cop_pbr_drop_all_maps_sets_present_and_disables_missing(self):
        cop_net = _FakeNetwork(category='Cop', node_type='copnet', name='copnet1')
        hda = self._make_hda(base_prefix='basecolor')
        hda._parent = cop_net

        entry = self._make_pbr_entry({
            'basecolor': 'C:/tex/stone_basecolor.png',
            'normal': 'C:/tex/stone_normal.png',
            'roughness': 'C:/tex/stone_roughness.png',
            # metalness and height intentionally missing
        }, map_choice='All')

        loader = asset_loader.AssetLoader()
        loader._drop_light_target = hda
        with patch.object(asset_loader, '_network_editor_pwd', return_value=cop_net):
            res = loader._load_pbr(entry, 'Karma', use_absolute=True)

        self.assertIs(res, hda)
        self.assertEqual(hda.parm('map_basecolor').evalAsString(), 'C:/tex/stone_basecolor.png')
        self.assertEqual(hda.parm('use_basecolor').evalAsInt(), 1)
        self.assertEqual(hda.parm('map_normal').evalAsString(), 'C:/tex/stone_normal.png')
        self.assertEqual(hda.parm('use_normal').evalAsInt(), 1)
        self.assertEqual(hda.parm('map_roughness').evalAsString(), 'C:/tex/stone_roughness.png')
        self.assertEqual(hda.parm('use_roughness').evalAsInt(), 1)

        # Missing maps should be cleared and toggled off
        self.assertEqual(hda.parm('map_metalness').evalAsString(), '')
        self.assertEqual(hda.parm('use_metalness').evalAsInt(), 0)
        self.assertEqual(hda.parm('map_height').evalAsString(), '')
        self.assertEqual(hda.parm('use_height').evalAsInt(), 0)
        # No loose file COPs created
        self.assertEqual(cop_net.children(), [])

    def test_cop_pbr_drop_single_map_updates_only_selected_map(self):
        cop_net = _FakeNetwork(category='Cop', node_type='copnet', name='copnet1')
        hda = self._make_hda(base_prefix='basecolo')
        hda._parent = cop_net

        entry = self._make_pbr_entry({
            'basecolor': 'C:/tex/stone_basecolor.png',
            'normal': 'C:/tex/stone_normal.png',
            'roughness': 'C:/tex/stone_roughness.png',
        }, map_choice='roughness')

        loader = asset_loader.AssetLoader()
        loader._drop_light_target = hda
        with patch.object(asset_loader, '_network_editor_pwd', return_value=cop_net):
            res = loader._load_pbr(entry, 'Karma', use_absolute=True)

        self.assertIs(res, hda)
        # Selected map updated and toggled on
        self.assertEqual(hda.parm('map_roughness').evalAsString(), 'C:/tex/stone_roughness.png')
        self.assertEqual(hda.parm('use_roughness').evalAsInt(), 1)
        # Other maps and toggles preserved untouched
        self.assertEqual(hda.parm('map_basecolo').evalAsString(), 'old/base.png')
        self.assertEqual(hda.parm('use_basecolo').evalAsInt(), 0)
        self.assertEqual(hda.parm('map_metalness').evalAsString(), 'old/metal.png')
        self.assertEqual(hda.parm('use_metalness').evalAsInt(), 1)
        self.assertEqual(hda.parm('map_height').evalAsString(), 'old/height.png')
        self.assertEqual(hda.parm('use_height').evalAsInt(), 1)

    def test_cop_pbr_drop_plain_file_cop_still_updates_filename(self):
        cop_net = _FakeNetwork(category='Cop', node_type='copnet', name='copnet1')
        file_cop = _FakeNode(
            node_type='file',
            category='Cop',
            name='file1',
            parent=cop_net,
            parms={
                'filename': _FakeParm('filename', '', 'String'),
                'singleimage': _FakeParm('singleimage', 0, 'Int'),
            },
        )
        entry = self._make_pbr_entry({
            'basecolor': 'C:/tex/stone_basecolor.png',
            'normal': 'C:/tex/stone_normal.png',
        }, map_choice='normal')

        loader = asset_loader.AssetLoader()
        loader._drop_light_target = file_cop
        with patch.object(asset_loader, '_network_editor_pwd', return_value=cop_net):
            res = loader._load_pbr(entry, 'Karma', use_absolute=True)

        self.assertIs(res, file_cop)
        self.assertEqual(file_cop.parm('filename').evalAsString(), 'C:/tex/stone_normal.png')
        self.assertEqual(file_cop.parm('singleimage').evalAsInt(), 1)


if __name__ == '__main__':
    unittest.main()
