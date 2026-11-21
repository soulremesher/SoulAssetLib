from contextlib import nullcontext
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'python3.11libs'))
from soul_pipeline import houdini


class Parm:
    def __init__(self, name, value, fail=False):
        self.name, self.value, self.fail = name, value, fail
    def path(self):
        return self.name
    def keyframes(self):
        return []
    def isLocked(self):
        return False
    def unexpandedString(self):
        return self.value
    def set(self, value):
        if self.fail:
            raise RuntimeError('Protected node')
        self.value = value
    def parmTemplate(self):
        return SimpleNamespace(tags=lambda: {})


class AdapterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=ROOT / 'tests')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.target = self.root / 'new.exr'
        self.target.write_text('test')
        self.parms = {}
        self.hou = SimpleNamespace(parm=lambda name: self.parms.get(name),
            homeHoudiniDirectory=lambda: str(self.root), undos=SimpleNamespace(group=lambda _: nullcontext()))
        self.override = patch.dict(sys.modules, {'hou': self.hou})
        self.override.start()
        self.addCleanup(self.override.stop)

    def proposal(self, name, value='old.exr', fail=False):
        self.parms[name] = Parm(name, value, fail)
        return dict(parm=name, raw=value, proposal=self.target.as_posix())

    def test_stale_scan_rejected_before_mutation(self):
        a, b = self.proposal('/a'), self.proposal('/b')
        self.parms['/b'].value = 'changed.exr'
        with self.assertRaises(ValueError):
            houdini.apply_relinks([a, b])
        self.assertEqual(self.parms['/a'].value, 'old.exr')

    def test_failed_apply_rolls_back_prior_parameters(self):
        a, b = self.proposal('/a'), self.proposal('/b', fail=True)
        with self.assertRaises(RuntimeError):
            houdini.apply_relinks([a, b])
        self.assertEqual(self.parms['/a'].value, 'old.exr')

    def test_apply_saves_history(self):
        proposal = self.proposal('/a')
        count, report = houdini.apply_relinks([proposal])
        self.assertEqual(count, 1)
        self.assertTrue(Path(report).is_file())
        self.assertEqual(self.parms['/a'].value, self.target.as_posix())

    def test_frame_variable_survives_expansion(self):
        parm = Parm('/a', '$HIP/cache.$F4.bgeo.sc')
        self.hou.fileReferences = lambda: [(parm, parm.value)]
        self.hou.expandString = lambda value: value.replace('$HIP', self.root.as_posix()).replace('$F4', '0001')
        rows = houdini.references()
        self.assertIn('$F4', rows[0]['expanded'])
        self.assertNotIn('$HIP', rows[0]['expanded'])
