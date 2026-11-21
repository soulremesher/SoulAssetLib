import contextlib
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'python3.11libs'))
from soul_pipeline import material_presets as presets


class Parm:
    def __init__(self, name, value, kind='Float', locked=False, keys=()):
        self.label, self.value, self.kind = name, value, kind
        self.locked, self.keys, self.fail = locked, keys, False
    def name(self): return self.label
    def parmTemplate(self):
        return types.SimpleNamespace(type=lambda: types.SimpleNamespace(name=lambda: self.kind),
                                     label=lambda: self.label, menuItems=lambda: ('a', 'b'))
    def eval(self): return self.value
    def unexpandedString(self): return self.value
    def evalAsRamp(self): return self.value
    def keyframes(self): return self.keys
    def isLocked(self): return self.locked
    def set(self, value, follow_parm_reference):
        assert follow_parm_reference is False
        if self.fail:
            self.fail = False
            raise RuntimeError('setter failed')
        self.value = value


class Node:
    def __init__(self, *parms, kind='uber_shader'):
        self.values, self.kind = {p.name(): p for p in parms}, kind
    def name(self): return 'shader1'
    def type(self):
        return types.SimpleNamespace(name=lambda: self.kind,
                                     category=lambda: types.SimpleNamespace(name=lambda: 'Vop'))
    def parms(self): return list(self.values.values())
    def parm(self, name): return self.values.get(name)


class PresetTests(unittest.TestCase):
    def setUp(self):
        patcher = patch.dict(sys.modules, {'hou': types.SimpleNamespace(undos=types.SimpleNamespace(group=lambda _: contextlib.nullcontext()))})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_named_subset_roundtrip_changes_existing_values_only(self):
        source = Node(Parm('roughness', .2), Parm('metalness', 1.0), Parm('texture', '$HIP/tex/a.exr', 'String'))
        data = presets.capture(source, 'Polished copper', {'roughness', 'texture'})
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as folder:
            saved = presets.save(folder, data)
            self.assertEqual(presets.list_presets(folder), [saved])
        target = Node(Parm('roughness', .8), Parm('metalness', .0), Parm('texture', '', 'String'))
        result = presets.apply(target, saved)
        self.assertEqual(target.parm('roughness').value, .2)
        self.assertEqual(target.parm('metalness').value, .0)
        self.assertEqual(target.parm('texture').value, '$HIP/tex/a.exr')
        self.assertEqual(len(result['applied']), 2)

    def test_missing_driven_and_locked_fields_are_reported(self):
        data = presets.capture(Node(Parm('a', 1), Parm('b', 2), Parm('c', 3), Parm('missing', 4)), 'Look')
        target = Node(Parm('a', 0), Parm('b', 0, locked=True), Parm('c', 0, keys=(object(),)))
        result = presets.apply(target, data)
        self.assertEqual(result['applied'], ['a'])
        self.assertEqual(len(result['skipped']), 3)
        self.assertEqual(target.parm('b').value, 0)
        self.assertEqual(target.parm('c').value, 0)

    def test_failed_apply_rolls_back_previous_values(self):
        data = presets.capture(Node(Parm('a', 1), Parm('b', 2)), 'Look')
        target = Node(Parm('a', 10), Parm('b', 20))
        target.parm('b').fail = True
        with self.assertRaises(RuntimeError): presets.apply(target, data)
        self.assertEqual([p.value for p in target.parms()], [10, 20])

    def test_cross_type_requires_explicit_name_matching(self):
        data = presets.capture(Node(Parm('roughness', .2)), 'Look')
        target = Node(Parm('roughness', .8), kind='editmaterialproperties')
        with self.assertRaises(ValueError): presets.apply(target, data)
        presets.apply(target, data, match_names=True)
        self.assertEqual(target.parm('roughness').value, .2)

    def test_buttons_and_multiparm_layouts_are_not_saved(self):
        data = presets.capture(Node(Parm('a', .2), Parm('execute', 0, 'Button'), Parm('count', 3, 'Folder')), 'Look')
        self.assertEqual(list(data['parameters']), ['a'])
        self.assertEqual(data['skipped_capture'], ['execute', 'count'])

    def test_different_parameter_kind_is_not_coerced(self):
        data = presets.capture(Node(Parm('a', .2)), 'Look')
        with self.assertRaises(ValueError): presets.apply(Node(Parm('a', 'text', 'String')), data)

    def test_ramp_roundtrip(self):
        basis = types.SimpleNamespace(name=lambda: 'Linear')
        ramp = types.SimpleNamespace(basis=lambda: [basis, basis], keys=lambda: [0., 1.], values=lambda: [.1, .8])
        data = presets.capture(Node(Parm('ramp', ramp, 'Ramp')), 'Curve')
        hou = sys.modules['hou']
        hou.rampBasis = types.SimpleNamespace(Linear='linear')
        hou.Ramp = lambda basis, keys, values: (basis, keys, values)
        target = Node(Parm('ramp', ramp, 'Ramp'))
        presets.apply(target, data)
        self.assertEqual(target.parm('ramp').value, (('linear', 'linear'), [0., 1.], [.1, .8]))

    def test_material_presets_ui_handles_none_node(self):
        import os
        if hasattr(os, 'add_dll_directory'):
            houdini_bin = r'D:\Houdini 22.0.459\bin'
            if os.path.isdir(houdini_bin):
                try:
                    os.add_dll_directory(houdini_bin)
                except Exception:
                    pass
        p = r'D:\Houdini 22.0.459\python313\lib\site-packages-forced'
        if os.path.isdir(p) and p not in sys.path:
            sys.path.insert(0, p)
        try:
            from PySide6 import QtWidgets
        except ImportError:
            from PySide2 import QtWidgets
        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        from soul_pipeline import material_presets_ui
        with tempfile.TemporaryDirectory() as folder:
            with patch.object(QtWidgets.QDialog, 'exec', return_value=0):
                material_presets_ui.show(folder, node=None)
