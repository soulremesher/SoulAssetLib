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


def _install_hou_stub():
    if 'hou' in sys.modules:
        return sys.modules['hou']
    hou_mod = types.ModuleType('hou')
    hou_mod.paneTabType = SimpleNamespace(
        PythonPanel='PythonPanel',
        Parm='Parm',
        NetworkEditor='NetworkEditor',
    )
    hou_mod.OperationInterrupted = type('OperationInterrupted', (Exception,), {})
    hou_mod.OperationFailed = type('OperationFailed', (Exception,), {})
    hou_mod.severityType = SimpleNamespace(Message=0, Warning=1, Error=2)
    hou_mod.rampParmType = SimpleNamespace(Float='Float', Color='Color')
    hou_mod.session = SimpleNamespace()
    hou_mod.ui = SimpleNamespace(
        curDesktop=lambda: None,
        displayMessage=lambda *a, **kw: None,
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

    class _ParmTemplate:
        def __init__(self, name, label, *args, **kwargs):
            self.name = name
            self.label = label
            self.args = args
            self.kwargs = kwargs

    hou_mod.IntParmTemplate = _ParmTemplate
    hou_mod.FloatParmTemplate = _ParmTemplate
    hou_mod.RampParmTemplate = _ParmTemplate
    hou_mod.Vector2 = lambda x, y=0.0: (x, y)
    sys.modules['hou'] = hou_mod
    return hou_mod


_install_hou_stub()

from soul_asset_browser import asset_loader, external_drop
from soul_asset_browser.libraries.base import AssetEntry
from soul_asset_browser.libraries.user import UserLibraryProvider


class _FakeParm:
    def __init__(self, name, value=''):
        self._name = name
        self._val = value
        self._linked = None

    def name(self):
        return self._name

    def set(self, val):
        if isinstance(val, _FakeParm):
            self._linked = val
            self._val = val.eval()
        else:
            self._val = val

    def eval(self):
        return self._val

    def evalAsInt(self):
        return int(self._val or 0)

    def evalAsString(self):
        return str(self._val or '')


class _FakeParmTemplateGroup:
    def __init__(self):
        self._templates = {}

    def find(self, name):
        return self._templates.get(name)

    def append(self, tmpl):
        self._templates[tmpl.name] = tmpl


class _FakeNode:
    def __init__(self, node_type='opencl', category='Cop', name='opencl1', parent=None):
        self._type_name = node_type
        self._cat_name = category
        self._name = name
        self._parent = parent
        self._children = []
        self._pos = (0.0, 0.0)
        self._selected = False
        self._ptg = _FakeParmTemplateGroup()
        self._parms = {
            'kernelcode': _FakeParm('kernelcode', ''),
            'kernelname': _FakeParm('kernelname', 'kernel'),
            'options_runover': _FakeParm('options_runover', 'firstlayer'),
            'inputs': _FakeParm('inputs', 1),
            'outputs': _FakeParm('outputs', 1),
            'bindings': _FakeParm('bindings', 0),
        }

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

    def position(self):
        return self._pos

    def setPosition(self, pos):
        self._pos = pos

    def setSelected(self, sel, clear_all_selected=False):
        self._selected = sel

    def parm(self, name):
        if name not in self._parms:
            # Dynamically materialize multiparm entries when inputs/outputs/bindings are grown
            for prefix in ('input', 'output', 'bindings'):
                if name.startswith(prefix) and '_' in name:
                    self._parms[name] = _FakeParm(name, '')
                    break
        return self._parms.get(name)

    def parmTuple(self, name):
        return self._parms.get(name)

    def parmTemplateGroup(self):
        return self._ptg

    def setParmTemplateGroup(self, ptg):
        self._ptg = ptg
        for pname in ptg._templates:
            if pname not in self._parms:
                self._parms[pname] = _FakeParm(pname, 0.0)

    def createNode(self, node_type, node_name=None):
        child = _FakeNode(node_type=node_type, category='Cop', name=node_name or node_type, parent=self)
        self._children.append(child)
        return child


class _FakeNetwork(_FakeNode):
    def __init__(self, category='Cop', node_type='copnet', name='copnet1'):
        super().__init__(node_type=node_type, category=category, name=name)

    def createNode(self, node_type, node_name=None):
        child_cat = 'Cop' if (self._cat_name == 'Cop' or node_type == 'copnet') else self._cat_name
        child = _FakeNetwork(category=child_cat, node_type=node_type, name=node_name or node_type)
        child._parent = self
        self._children.append(child)
        return child


SAMPLE_CL = """#runover firstlayer
#bind layer src float4 border=clamp
#bind layer !&dst float4
#bind parm intensity float val=1.5
#bind parm tint float3 val={0.2, 0.4, 0.8}

@KERNEL
{
    float4 c = @src.sample(@P);
    @dst.set(c * (float4)(@tint * @intensity, 1.0f));
}
"""

RAW_KERNEL_CL = """kernel void custom_blur(int stride, global float *dst)
{
    int idx = get_global_id(0);
    dst[idx] = 0.0f;
}
"""


class OpenCLSupportTests(unittest.TestCase):
    def test_scan_and_external_drop_recognize_cl_files(self):
        self.assertGreaterEqual(UserLibraryProvider.DETECTION_VERSION, 13)
        with tempfile.TemporaryDirectory() as tmp:
            cl_path = os.path.join(tmp, 'edge_glow.cl')
            with open(cl_path, 'w', encoding='utf-8') as fh:
                fh.write(SAMPLE_CL)

            provider = UserLibraryProvider('TestLib', tmp)
            entries = provider.scan()
            ocl_entries = [e for e in entries if e.asset_type == 'opencl']
            self.assertEqual(len(ocl_entries), 1)
            self.assertEqual(ocl_entries[0].name, 'edge_glow')
            self.assertEqual(os.path.normpath(ocl_entries[0].metadata['file']), os.path.normpath(cl_path))

            ext_entries = external_drop.classify_external_files([cl_path])
            self.assertEqual(len(ext_entries), 1)
            self.assertEqual(ext_entries[0].asset_type, 'opencl')
            self.assertTrue(external_drop.has_recognized_files([cl_path]))

    def test_configure_cop_opencl_invokes_vexpressionmenu_when_available(self):
        node = _FakeNode()
        called = []

        fake_vexp = types.ModuleType('vexpressionmenu')

        def _fake_builder(target_node, parmname):
            called.append((target_node, parmname, target_node.parm('inputs').evalAsInt(),
                           target_node.parm('outputs').evalAsInt(), target_node.parm('bindings').evalAsInt()))

        fake_vexp.createSpareParmsFromOCLBindings = _fake_builder

        with patch.dict(sys.modules, {'vexpressionmenu': fake_vexp}):
            ok = asset_loader.configure_cop_opencl_node(node, code=SAMPLE_CL)

        self.assertTrue(ok)
        self.assertEqual(node.parm('kernelcode').evalAsString(), SAMPLE_CL)
        # Existing default ports/bindings were reset to 0 before calling createSpareParmsFromOCLBindings
        self.assertEqual(called, [(node, 'kernelcode', 0, 0, 0)])

    def test_configure_cop_opencl_fallback_parses_parms_signatures_and_bindings(self):
        node = _FakeNode()
        # Simulate missing vexpressionmenu so fallback path runs
        with patch.dict(sys.modules, {'vexpressionmenu': None}):
            ok = asset_loader.configure_cop_opencl_node(node, code=SAMPLE_CL)

        self.assertTrue(ok)
        self.assertEqual(node.parm('options_runover').evalAsString(), 'firstlayer')
        self.assertEqual(node.parm('inputs').evalAsInt(), 1)
        self.assertEqual(node.parm('input1_name').evalAsString(), 'src')
        self.assertEqual(node.parm('input1_type').evalAsString(), 'float4')
        self.assertEqual(node.parm('outputs').evalAsInt(), 1)
        self.assertEqual(node.parm('output1_name').evalAsString(), 'dst')
        self.assertEqual(node.parm('output1_type').evalAsString(), 'float4')

        self.assertEqual(node.parm('bindings').evalAsInt(), 2)
        self.assertEqual(node.parm('bindings1_name').evalAsString(), 'intensity')
        self.assertEqual(node.parm('bindings1_type').evalAsString(), 'float')
        self.assertEqual(node.parm('bindings2_name').evalAsString(), 'tint')
        self.assertEqual(node.parm('bindings2_type').evalAsString(), 'float3')

        self.assertIsNotNone(node.parmTemplateGroup().find('intensity'))
        self.assertIsNotNone(node.parmTemplateGroup().find('tint'))
        self.assertAlmostEqual(node.parm('intensity').eval(), 1.5)
        self.assertEqual(node.parm('tint').eval(), (0.2, 0.4, 0.8))

    def test_configure_cop_opencl_sets_kernelname_for_raw_kernels_and_adds_unbound_input(self):
        node = _FakeNode()
        with patch.dict(sys.modules, {'vexpressionmenu': None}):
            ok = asset_loader.configure_cop_opencl_node(node, code=RAW_KERNEL_CL)
        self.assertTrue(ok)
        self.assertEqual(node.parm('kernelname').evalAsString(), 'custom_blur')

        gen_cl = "#bind layer !&out float4\n@KERNEL\n{\n    @out.set((float4)(1, 0, 0, 1));\n}\n"
        node2 = _FakeNode()
        with patch.dict(sys.modules, {'vexpressionmenu': None}):
            asset_loader.configure_cop_opencl_node(node2, code=gen_cl)
        self.assertEqual(node2.parm('inputs').evalAsInt(), 1)
        self.assertEqual(node2.parm('input1_name').evalAsString(), '')
        self.assertTrue(node2.parm('input1_optional').eval())
        self.assertEqual(node2.parm('outputs').evalAsInt(), 1)
        self.assertEqual(node2.parm('output1_name').evalAsString(), 'out')

    def test_load_opencl_in_cop_and_copnet_and_update_in_place(self):
        with tempfile.TemporaryDirectory() as tmp:
            cl_path = os.path.join(tmp, 'fx_shader.cl')
            with open(cl_path, 'w', encoding='utf-8') as fh:
                fh.write(SAMPLE_CL)

            entry = AssetEntry(
                name='fx_shader',
                asset_type='opencl',
                folder_path=tmp,
                metadata={'file': cl_path},
            )
            loader = asset_loader.AssetLoader()

            cop_net = _FakeNetwork(category='Cop', node_type='copnet', name='copnet1')
            with patch.dict(sys.modules, {'vexpressionmenu': None}), \
                 patch.object(asset_loader, '_network_editor_pwd', return_value=cop_net), \
                 patch.object(loader, '_drop_hit_node', return_value=None):
                created = loader.load(entry, 'Karma')

            self.assertIsNotNone(created)
            self.assertEqual(created.type().name(), 'opencl')
            self.assertEqual(created.parm('inputs').evalAsInt(), 1)
            self.assertEqual(created.parm('outputs').evalAsInt(), 1)

            # Drop onto /img (CopNet) creates a copnet containing the opencl node
            img_net = _FakeNetwork(category='CopNet', node_type='img', name='img')
            with patch.dict(sys.modules, {'vexpressionmenu': None}), \
                 patch.object(asset_loader, '_network_editor_pwd', return_value=img_net), \
                 patch.object(loader, '_drop_hit_node', return_value=None):
                created_in_img = loader.load(entry, 'Karma')

            self.assertIsNotNone(created_in_img)
            self.assertEqual(created_in_img.type().name(), 'opencl')
            self.assertEqual(created_in_img.parent().type().name(), 'copnet')

            # Drop directly onto an existing opencl COP updates it in place
            with patch.dict(sys.modules, {'vexpressionmenu': None}), \
                 patch.object(loader, '_drop_hit_node', return_value=created):
                updated = loader.load(entry, 'Karma')
            self.assertIs(updated, created)

            # Unsupported network context logs an informative note and returns None
            sop_net = _FakeNetwork(category='Sop', node_type='geo', name='geo1')
            with patch.object(asset_loader, '_network_editor_pwd', return_value=sop_net), \
                 patch.object(loader, '_drop_hit_node', return_value=None):
                rejected = loader.load(entry, 'Karma')
            self.assertIsNone(rejected)
            self.assertTrue(any('COP' in n for n in loader.import_notes))


if __name__ == '__main__':
    unittest.main()
