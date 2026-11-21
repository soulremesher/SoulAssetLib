import test_pipeline
import unittest
import json
from soul_pipeline import files, companions


class FormatTests(unittest.TestCase):
    setUp = test_pipeline.PipelineTests.setUp
    write = test_pipeline.PipelineTests.write
    row = test_pipeline.PipelineTests.row

    def test_binary_formats_and_vdb_sequence_are_preserved(self):
        paths = [self.write('asset.' + ext) for ext in ('fbx', 'abc', 'glb', 'bgeo.sc', 'rs')]
        for path in paths:
            path.write_bytes(bytes(range(256)))
        self.write('smoke.0001.vdb')
        self.write('smoke.0002.vdb')
        rows = files.scan([self.row(p) for p in paths] + [self.row(self.root / 'smoke.$F4.vdb')])
        output = self.root / 'bundle'
        result = files.collect(rows, output)
        self.assertEqual(len(result['files']), 7)
        for item in result['files']:
            self.assertEqual(files.sha256(item['source']), files.sha256(output / item['relative']))

    def test_obj_material_texture_graph_is_portable(self):
        texture = self.write('textures/base color.png')
        material = self.write('materials/look.mtl', 'newmtl Look\nmap_Kd -s 1 1 1 ../textures/base color.png\n')
        obj = self.write('mesh.obj', 'mtllib materials/look.mtl\nv 0 0 0\n')
        originals = {p: p.read_bytes() for p in (texture, material, obj)}
        rows = companions.expand(files.scan([self.row(obj)]))
        output = self.root / 'bundle'
        result = files.collect(rows, output, rewrite_usd=companions.rewrite)
        self.assertEqual(len(result['files']), 3)
        copied = companions.expand(files.scan([self.row(output / files.destination_for(obj))]))
        self.assertTrue(all(r['status'] == 'found' for r in copied))
        self.assertTrue(all(str(output).lower() in p.lower() for r in copied for p in r['files']))
        for p, content in originals.items():
            self.assertEqual(p.read_bytes(), content)
        for item in result['files']:
            self.assertEqual(files.sha256(output / item['relative']), item['sha256'])

    def test_gltf_external_and_embedded_resources(self):
        self.write('mesh.bin')
        self.write('base color.png')
        asset = self.write('mesh.gltf', json.dumps({'buffers': [{'uri': 'mesh.bin'}],
            'images': [{'uri': 'base%20color.png'}, {'uri': 'data:image/png;base64,AA=='}]}))
        rows = companions.expand(files.scan([self.row(asset)]))
        output = self.root / 'bundle'
        result = files.collect(rows, output, rewrite_usd=companions.rewrite)
        self.assertEqual(len(result['files']), 3)
        copied = output / files.destination_for(asset)
        self.assertEqual(json.loads(copied.read_text())['images'][1]['uri'], 'data:image/png;base64,AA==')
        self.assertTrue(all(r['status'] == 'found' for r in companions.expand(files.scan([self.row(copied)]))))

    def test_missing_sidecar_blocks_collection(self):
        obj = self.write('mesh.obj', 'mtllib missing.mtl\n')
        rows = companions.expand(files.scan([self.row(obj)]))
        self.assertEqual(rows[-1]['status'], 'missing')
        with self.assertRaises(ValueError):
            files.collect(rows, self.root / 'bundle', rewrite_usd=companions.rewrite)
        self.assertFalse((self.root / 'bundle').exists())
