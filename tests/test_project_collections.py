import importlib.util
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('project_collections', ROOT / 'python3.11libs/soul_asset_browser/project_collections.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class CollectionsTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=ROOT / 'tests')
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'collections.json'
        self.store = module.CollectionStore(self.path)

    def test_lifecycle_and_duplicate_members(self):
        identifier = self.store.create('NES — Scene 3', ['rose', 'rose'])
        other = module.CollectionStore(self.path)
        other.update_members(identifier, ['pig', 'rose'])
        self.store.rename(identifier, 'Dream')
        self.assertEqual(self.store.list()[0]['members'], ['pig', 'rose'])
        self.assertEqual(self.store.list()[0]['name'], 'Dream')
        self.store.update_members(identifier, ['rose'], remove=True)
        self.assertEqual(other.list()[0]['members'], ['pig'])
        self.store.delete(identifier)
        self.assertEqual(other.list(), [])

    def test_invalid_names_preserve_file(self):
        identifier = self.store.create('NES')
        self.store.create('Train')
        before = self.path.read_bytes()
        for name in ('nes', '', ' ' * 5, 'x' * 121):
            with self.assertRaises(ValueError):
                self.store.create(name)
            self.assertEqual(self.path.read_bytes(), before)
        with self.assertRaises(ValueError):
            self.store.rename(identifier, 'Train')
        self.assertEqual(self.path.read_bytes(), before)

    def test_corrupt_data_never_overwritten(self):
        self.path.write_text('{broken', encoding='utf-8')
        with self.assertRaises(ValueError):
            self.store.create('New')
        self.assertEqual(self.path.read_text(), '{broken')
        self.assertFalse(self.path.with_suffix('.lock').exists())

    def test_concurrent_writer_lock(self):
        self.path.with_suffix('.lock').touch()
        with self.assertRaises(ValueError):
            self.store.create('New')
        self.assertFalse(self.path.exists())
        self.assertTrue(self.path.with_suffix('.lock').exists())

    def test_failed_replace_preserves_original(self):
        self.store.create('Original')
        before = self.path.read_bytes()
        with patch.object(module.os, 'replace', side_effect=OSError('Disk error')):
            with self.assertRaises(OSError):
                self.store.create('Other')
        self.assertEqual(self.path.read_bytes(), before)
        self.assertFalse(self.path.with_suffix('.lock').exists())
        self.assertEqual(list(self.path.parent.glob('*.tmp')), [])

    def test_relative_identity_survives_root_change(self):
        def entry(root, name='Rose', kind='model'):
            return SimpleNamespace(library=SimpleNamespace(name='Props', root=root),
                folder_path=str(Path(root) / 'flowers'), name=name, asset_type=kind)
        a, b = entry(str(Path(self.temp.name) / 'desktop')), entry(str(Path(self.temp.name) / 'laptop'))
        self.assertEqual(module.asset_key(a), module.asset_key(b))
        self.assertNotEqual(module.asset_key(a), module.asset_key(entry(a.library.root, kind='material')))
        self.assertNotEqual(module.asset_key(a), module.asset_key(entry(a.library.root, name='Pig')))

    def test_missing_collection_cannot_destroy_existing_data(self):
        self.store.create('Keep')
        before = self.path.read_bytes()
        with self.assertRaises(ValueError):
            self.store.delete('missing')
        self.assertEqual(self.path.read_bytes(), before)


if __name__ == '__main__':
    unittest.main()
