import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'python3.11libs'))
from soul_pipeline import blend


class BlendTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=ROOT / 'tests')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.source = self.root / 'asset.blend'
        self.source.write_bytes(b'blend source')
        self.exe = self.root / 'blender.exe'
        self.exe.write_bytes(b'executable')
        self.cache = blend.sibling_cache(self.source)

    def test_polyhaven_wrapper_filter(self):
        for kind in (0, 1, 2):
            (self.root / 'info.json').write_text(json.dumps({'type': kind}))
            self.assertEqual(blend.is_model(self.source), kind == 2)
        self.assertEqual(blend.discover(self.root), [self.source])

    def fake_process(self, args, **kwargs):
        request = json.loads(Path(args[-1]).read_text())
        output = Path(request['output'])
        output.write_bytes(b'USD payload')
        (output.parent / 'conversion.json').write_text(json.dumps({
            'mesh_count': 1, 'dependencies': [blend.stamp(self.source)]}))
        class Process:
            returncode = 0
            def poll(self): return 0
        return Process()

    def test_cache_reuse_and_force_preserves_old_files(self):
        with patch.object(blend.subprocess, 'Popen', side_effect=self.fake_process) as launch:
            first = blend.convert(self.source, self.exe, self.cache)
            self.assertEqual(first, blend.convert(self.source, self.exe, self.cache))
            self.assertEqual(launch.call_count, 1)
            second = blend.convert(self.source, self.exe, self.cache, force=True)
            self.assertEqual(first, second)
            self.assertEqual(Path(first), self.source.with_suffix('.usd'))
            self.assertEqual(len(list(self.cache.rglob('model.usdc'))), 2)
            self.assertTrue(Path(first).exists())
            self.assertEqual(blend.cached(self.source, self.exe, self.cache), second)
        self.source.write_bytes(b'changed source')
        self.assertIsNone(blend.cached(self.source, self.exe, self.cache))

    def test_texture_change_invalidates_cache(self):
        with patch.object(blend.subprocess, 'Popen', side_effect=self.fake_process):
            output = Path(blend.convert(self.source, self.exe, self.cache))
        texture = self.root / 'albedo.png'
        texture.write_bytes(b'old texture')
        pointer = json.loads((self.cache / (blend.key(self.source, self.exe) + '.json')).read_text())
        record = Path(pointer['folder']) / 'conversion.json'
        data = json.loads(record.read_text())
        data['dependencies'].append(blend.stamp(texture))
        record.write_text(json.dumps(data))
        self.assertIsNotNone(blend.cached(self.source, self.exe, self.cache))
        texture.write_bytes(b'new changed texture')
        self.assertIsNone(blend.cached(self.source, self.exe, self.cache))

    def test_damaged_export_invalidates_cache(self):
        with patch.object(blend.subprocess, 'Popen', side_effect=self.fake_process):
            output = Path(blend.convert(self.source, self.exe, self.cache))
        output.write_bytes(b'damaged')
        self.assertIsNone(blend.cached(self.source, self.exe, self.cache))

    def test_existing_user_usd_is_preserved(self):
        original = self.source.with_suffix('.usd')
        original.write_text('user USD')
        with patch.object(blend.subprocess, 'Popen', side_effect=self.fake_process):
            output = blend.convert(self.source, self.exe, self.cache)
        self.assertEqual(original.read_text(), 'user USD')
        self.assertEqual(Path(output).name, 'asset_soul.usd')

    def test_edited_publication_is_not_overwritten(self):
        with patch.object(blend.subprocess, 'Popen', side_effect=self.fake_process):
            output = Path(blend.convert(self.source, self.exe, self.cache))
            output.write_text('manual edit')
            with self.assertRaisesRegex(ValueError, 'edited externally'):
                blend.convert(self.source, self.exe, self.cache, force=True)
        self.assertEqual(output.read_text(), 'manual edit')

    def test_library_shows_source_usd_and_material(self):
        from soul_asset_browser.libraries.generic import GenericLibraryProvider
        (self.root / 'asset_diff_1k.jpg').write_bytes(b'image')
        (self.root / 'asset_rough_1k.jpg').write_bytes(b'image')
        with patch.object(blend.subprocess, 'Popen', side_effect=self.fake_process):
            blend.convert(self.source, self.exe, self.cache)
        entries = GenericLibraryProvider(name='test', root=str(self.root)).scan()
        names = {e.name for e in entries}
        self.assertIn('asset (.blend)', names)
        self.assertIn('asset (.usd)', names)
        self.assertTrue(any(e.asset_type == 'pbr' for e in entries))
        self.assertFalse(any('model.usdc' in e.metadata.get('file', '') for e in entries))

    def test_published_usd_resolves_hidden_geometry(self):
        try:
            from pxr import Usd, UsdGeom
        except ImportError:
            self.skipTest('OpenUSD runtime unavailable')
        folder = self.cache / 'generation'
        folder.mkdir(parents=True)
        stage = Usd.Stage.CreateNew(str(folder / 'model.usdc'))
        UsdGeom.Xform.Define(stage, '/Asset')
        UsdGeom.Mesh.Define(stage, '/Asset/Mesh')
        stage.GetRootLayer().Save()
        public = blend.publish(self.source, folder)
        composed = Usd.Stage.Open(public)
        self.assertTrue(composed.GetPrimAtPath('/Asset/Mesh').IsA(UsdGeom.Mesh))

    def test_failure_does_not_publish_cache(self):
        class Process:
            returncode = 1
            def poll(self): return 1
        with patch.object(blend.subprocess, 'Popen', return_value=Process()):
            with self.assertRaises(RuntimeError):
                blend.convert(self.source, self.exe, self.cache)
        self.assertIsNone(blend.cached(self.source, self.exe, self.cache))
        self.assertEqual(len(list(self.cache.rglob('INCOMPLETE.txt'))), 1)

    def test_cancel_terminates_blender(self):
        class Process:
            returncode = None
            stopped = False
            def poll(self): return 1 if self.stopped else None
            def terminate(self): self.stopped = True
            def wait(self, timeout=None): return 1
        process = Process()
        with patch.object(blend.subprocess, 'Popen', return_value=process):
            with self.assertRaisesRegex(RuntimeError, 'cancelled'):
                blend.convert(self.source, self.exe, self.cache, cancel=lambda: True)
        self.assertTrue(process.stopped)
        self.assertIsNone(blend.cached(self.source, self.exe, self.cache))
