import contextlib
import json
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'python3.11libs'))
from soul_pipeline import material_networks as materials


class Node:
    def __init__(self, parent, name='shader'):
        self.owner, self.label = parent, name
    def parent(self): return self.owner
    def name(self): return self.label
    def path(self): return self.owner.path() + '/' + self.label
    def type(self):
        return types.SimpleNamespace(name=lambda: 'test_shader', category=lambda: types.SimpleNamespace(name=lambda: 'Vop'))
    def inputs(self): return ()
    def setSelected(self, *args, **kwargs): pass
    def destroy(self): self.owner.items.remove(self)


class Parent:
    def __init__(self): self.items, self.fail, self.saved = [], False, None
    def path(self): return '/mat'
    def type(self): return types.SimpleNamespace(name=lambda: 'mat')
    def childTypeCategory(self): return types.SimpleNamespace(name=lambda: 'Vop')
    def isEditable(self): return True
    def allItems(self): return tuple(self.items)
    def children(self): return tuple(self.items)
    def saveItemsToFile(self, nodes, path, save_hda_fallbacks):
        self.saved = (nodes, save_hda_fallbacks)
        if self.fail: raise RuntimeError('save failed')
        Path(path).write_bytes(b'native payload\x00\xff')
    def loadItemsFromFile(self, path, ignore_load_warnings):
        assert Path(path).read_bytes() == b'native payload\x00\xff'
        self.items.append(Node(self, 'restored'))
        if self.fail: raise RuntimeError('missing renderer')


class MaterialTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=ROOT / 'tests')
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / 'material.json'
        temp_patch = patch.object(tempfile, 'tempdir', tmp.name)
        temp_patch.start()
        self.addCleanup(temp_patch.stop)
        self.parent = Parent()
        self.nodes = [Node(self.parent, 'one'), Node(self.parent, 'two')]
        hou = types.SimpleNamespace(applicationVersionString=lambda: 'test', node=lambda _: self.parent,
                                    undos=types.SimpleNamespace(group=lambda _: contextlib.nullcontext()))
        patcher = patch.dict(sys.modules, {'hou': hou})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_native_roundtrip_preserves_group_and_avoids_hda_conversion(self):
        data = materials.save(self.nodes, self.path)
        self.assertEqual(self.parent.saved, (tuple(self.nodes), True))
        self.assertEqual(len(data['nodes']), 2)
        restored = materials.load(self.path, self.parent)
        self.assertEqual(len(restored), 1)
        self.assertEqual(restored[0].name(), 'restored')

    def test_failed_save_preserves_previous_asset(self):
        self.path.write_text('previous')
        self.parent.fail = True
        with self.assertRaises(RuntimeError): materials.save(self.nodes, self.path)
        self.assertEqual(self.path.read_text(), 'previous')

    def test_failed_load_removes_partial_import_only(self):
        materials.save(self.nodes, self.path)
        self.parent.items = list(self.nodes)
        self.parent.fail = True
        with self.assertRaises(RuntimeError): materials.load(self.path, self.parent)
        self.assertEqual(self.parent.items, self.nodes)

    def test_corruption_rejected_before_scene_mutation(self):
        data = materials.save(self.nodes, self.path)
        data['payload_sha256'] = 'invalid'
        self.path.write_text(json.dumps(data))
        with self.assertRaises(ValueError): materials.load(self.path, self.parent)
        self.assertEqual(self.parent.items, [])

    def test_different_parent_selection_rejected(self):
        with self.assertRaises(ValueError):
            materials.save([self.nodes[0], Node(Parent())], self.path)
        self.assertFalse(self.path.exists())

    def test_preview_import_cannot_fall_back_to_scene_network(self):
        materials.save(self.nodes, self.path)
        target = Parent()
        target.childTypeCategory = lambda: types.SimpleNamespace(name=lambda: 'Sop')
        with self.assertRaisesRegex(ValueError, 'compatible network'):
            materials.load(self.path, target, allow_fallback=False)
        self.assertEqual(self.parent.items, [])
        self.assertEqual(target.items, [])

    def test_update_keeps_exact_previous_version_and_same_path(self):
        materials.save(self.nodes, self.path)
        before = self.path.read_bytes()
        result, backup = materials.update(self.nodes, self.path)
        self.assertEqual(result['revision'], 2)
        self.assertEqual(Path(backup).read_bytes(), before)
        self.assertEqual(json.loads(self.path.read_text())['revision'], 2)

    def test_failed_update_keeps_current_asset(self):
        materials.save(self.nodes, self.path)
        before = self.path.read_bytes()
        self.parent.fail = True
        with self.assertRaises(RuntimeError): materials.update(self.nodes, self.path)
        self.assertEqual(self.path.read_bytes(), before)

    def test_concurrent_asset_change_is_preserved(self):
        materials.save(self.nodes, self.path)
        original_save = self.parent.saveItemsToFile
        def competing_write(*args, **kwargs):
            original_save(*args, **kwargs)
            self.path.write_bytes(b'externally updated asset')
        self.parent.saveItemsToFile = competing_write
        with self.assertRaisesRegex(ValueError, 'changed while saving'):
            materials.update(self.nodes, self.path)
        self.assertEqual(self.path.read_bytes(), b'externally updated asset')

    def test_new_snapshots_preserve_references_even_for_legacy_portable_callers(self):
        from soul_pipeline import houdini
        with patch.object(houdini, 'references', side_effect=AssertionError('Strings must not be collected/remapped')):
            result = materials.save([self.nodes[0]], self.path, portable=True)
        self.assertNotIn('packaged_references', result)
        self.assertNotIn('dependency_manifest', result)

    def test_missing_referenced_files_do_not_block_string_preserving_save(self):
        from soul_pipeline import houdini
        with patch.object(houdini, 'references', side_effect=AssertionError('Do not resolve references')):
            result = materials.save([self.nodes[0]], self.path)
        self.assertIn('payload_sha256', result)

    def test_portable_import_after_folder_move_remaps_renamed_node(self):
        from soul_pipeline import houdini
        bundle = self.path.parent / 'bundle'
        bundle.mkdir()
        asset = bundle / 'material.json'
        texture = self.path.parent / 'original.exr'
        texture.write_bytes(b'texture')
        rows = [dict(parm=self.nodes[0].path() + '/texture/file', raw=str(texture), expanded=str(texture))]
        data = materials.save([self.nodes[0]], asset)
        # Fixture representing a pre-0.8 packaged network; old files remain loadable.
        (bundle / 'legacy-texture.exr').write_bytes(b'texture')
        data['packaged_references'] = [{'top': 'one', 'parm': 'texture/file', 'path': 'legacy-texture.exr'}]
        asset.write_text(json.dumps(data))
        moved = self.path.parent / 'moved'
        bundle.rename(moved)
        texture.unlink()
        values = []
        def restore(*args, **kwargs):
            node = Node(self.parent, 'one1')
            node.parm = lambda name: types.SimpleNamespace(isLocked=lambda: False, keyframes=lambda: (), set=values.append)
            self.parent.items.append(node)
        self.parent.loadItemsFromFile = restore
        imported = materials.load(moved / 'material.json', self.parent)
        self.assertEqual(imported[0].name(), 'one1')
        self.assertEqual(Path(values[0]).read_bytes(), b'texture')
        self.assertTrue(Path(values[0]).is_relative_to(moved))
        Path(values[0]).unlink()
        before = list(self.parent.items)
        with self.assertRaisesRegex(ValueError, 'dependency is missing'):
            materials.load(moved / 'material.json', self.parent)
        self.assertEqual(self.parent.items, before)

    def test_revision_restore_preserves_current_as_another_backup(self):
        from soul_pipeline import revisions
        materials.save(self.nodes, self.path)
        result, backup = materials.update(self.nodes, self.path)
        number = revisions.restore(self.path, backup)
        self.assertEqual(number, 3)
        self.assertEqual(len(revisions.versions(self.path)), 2)
        self.assertIn('Restored from', json.loads(self.path.read_text())['revision_note'])
