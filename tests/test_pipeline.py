from pathlib import Path
import sys
import tempfile
import unittest
import json

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'python3.11libs'))
from soul_pipeline import files


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=ROOT / 'tests')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def write(self, relative, text='content'):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
        return path

    def row(self, path, parm='/obj/test/file'):
        return dict(raw=str(path), expanded=str(path), parm=parm)

    def test_sequences_and_udim_preserve_pattern(self):
        for name in ('sim.0001.bgeo.sc', 'sim.0002.bgeo.sc', 'sim.01.bgeo.sc', 'diffuse.1001.exr', 'diffuse.1002.exr'):
            self.write(name)
        for token in ('$F4', '${F4}', '%04d', '####'):
            self.assertEqual(len(files.resolve_files(self.root / ('sim.' + token + '.bgeo.sc'))), 2)
        self.assertEqual(len(files.resolve_files(self.root / 'diffuse.<UDIM>.exr')), 2)
        with self.assertRaises(ValueError):
            files.resolve_files(self.root / '$F4' / 'file.exr')

    def test_ambiguous_names_require_mapping(self):
        self.write('a/texture.exr', 'a')
        self.write('b/texture.exr', 'b')
        old = self.root / 'old' / 'texture.exr'
        rows = files.scan([self.row(old)])
        proposals = files.propose(rows, self.root)
        self.assertEqual(proposals[0]['match'], 'ambiguous')
        self.assertEqual(proposals[0]['proposal'], '')
        proposals = files.propose(rows, self.root, str(self.root / 'old'), str(self.root / 'b'))
        self.assertEqual(proposals[0]['proposal'], (self.root / 'b/texture.exr').as_posix())

    def test_unique_sequence_relink_retains_token(self):
        self.write('new/sim.0001.bgeo.sc')
        old = self.root / 'old/sim.$F4.bgeo.sc'
        proposal = files.propose(files.scan([self.row(old)]), self.root)[0]
        self.assertTrue(proposal['proposal'].endswith('sim.$F4.bgeo.sc'))
        self.assertEqual(proposal['match'], 'unique exact name')

    def test_collection_deduplicates_sources_without_name_collision(self):
        a, b = self.write('a/map.exr', 'first'), self.write('b/map.exr', 'second')
        rows = files.scan([self.row(a), self.row(a, '/other'), self.row(b, '/third')])
        output = self.root / 'bundle'
        result = files.collect(rows, output)
        self.assertEqual(len(result['files']), 2)
        self.assertEqual(len({f['relative'] for f in result['files']}), 2)
        self.assertEqual(a.read_text(), 'first')
        for record in result['files']:
            self.assertEqual(files.sha256(output / record['relative']), record['sha256'])
        self.assertFalse((output / 'INCOMPLETE.txt').exists())
        self.assertTrue(Path(files.archive_folder(output)).exists())
        with self.assertRaises(ValueError):
            files.collect(rows, output)

    def test_missing_and_unsupported_block_before_any_write(self):
        for row in (self.row(self.root / 'absent'), dict(self.row('virtual'), status='unsupported')):
            with self.assertRaises(ValueError):
                files.collect(files.scan([row]), self.root / 'bundle')
            self.assertFalse((self.root / 'bundle').exists())

    def test_cancel_retains_incomplete_marker(self):
        path = self.write('input.txt')
        with self.assertRaises(RuntimeError):
            files.collect(files.scan([self.row(path)]), self.root / 'bundle', lambda: True)
        self.assertTrue((self.root / 'bundle/INCOMPLETE.txt').exists())
        self.assertFalse((self.root / 'bundle/manifest.json').exists())

    def test_sequence_remap_targets_collected_files(self):
        self.write('a/sim.0001.bgeo.sc')
        rows = files.scan([self.row(self.root / 'a/sim.$F4.bgeo.sc')])
        output = self.root / 'bundle'
        result = files.collect(rows, output)
        remap = result['remaps'][0]['new'].replace('$HIP', str(output))
        self.assertEqual(len(files.resolve_files(remap)), 1)


try:
    from pxr import Sdf
    USD_AVAILABLE = True
except ImportError:
    USD_AVAILABLE = False


@unittest.skipUnless(USD_AVAILABLE, 'USD runtime unavailable')
class UsdTests(unittest.TestCase):
    setUp = PipelineTests.setUp
    write = PipelineTests.write
    row = PipelineTests.row
    def test_nested_usd_rewrites_only_copies(self):
        from soul_pipeline import usd
        self.write('look/texture.1001.exr')
        child = self.write('look/child.usda', '#usda 1.0\ndef Xform "Child" {\n asset texture = @texture.<UDIM>.exr@\n}\n')
        root = self.write('root.usda', '#usda 1.0\n( subLayers = [@look/child.usda@] )\n')
        original = child.read_bytes()
        rows = usd.expand(files.scan([self.row(root)]))
        self.assertEqual({r['status'] for r in rows}, {'found'})
        output = self.root / 'bundle'
        result = files.collect(rows, output, rewrite_usd=usd.rewrite)
        self.assertEqual(len(result['files']), 3)
        self.assertEqual(child.read_bytes(), original)
        from pxr import UsdUtils
        copied_root = output / files.destination_for(root)
        layers, assets, missing = UsdUtils.ComputeAllDependencies(str(copied_root))
        self.assertFalse(missing)
        self.assertEqual(len(layers), 2)
        self.assertEqual(len(assets), 1)
        self.assertTrue(all(str(output).lower() in str(p).lower() for p in assets))

    def test_missing_nested_texture_blocks_collection(self):
        from soul_pipeline import usd
        root = self.write('root.usda', '#usda 1.0\ndef Xform "Thing" {\n asset texture = @missing.exr@\n}\n')
        rows = usd.expand(files.scan([self.row(root)]))
        self.assertTrue(any(r['status'] == 'missing' for r in rows))
        with self.assertRaises(ValueError):
            files.collect(rows, self.root / 'bundle', rewrite_usd=usd.rewrite)

    def test_usd_repair_preserves_original_and_repoints_root(self):
        from soul_pipeline import usd
        from pxr import UsdUtils
        replacement = self.write('new/renamed.exr')
        child = self.write('look/child.usda', '#usda 1.0\ndef Xform "Thing" {\n asset texture = @missing.exr@\n}\n')
        root = self.write('root.usda', '#usda 1.0\n( subLayers = [@look/child.usda@] )\n')
        before = child.read_bytes()
        rows = usd.expand(files.scan([self.row(root)]))
        missing = next(r for r in rows if r['status'] == 'missing')
        proposal = dict(missing, proposal=replacement.as_posix())
        output = self.root / 'repaired'
        roots = usd.repair_copies(rows, [proposal], output)
        self.assertEqual(len(roots), 1)
        self.assertEqual(child.read_bytes(), before)
        layers, assets, unresolved = UsdUtils.ComputeAllDependencies(roots[0]['proposal'])
        self.assertFalse(unresolved)
        self.assertEqual(len(layers), 2)
        self.assertIn(files.normalize(replacement), [files.normalize(p) for p in assets])
        self.assertFalse((output / 'INCOMPLETE.txt').exists())
