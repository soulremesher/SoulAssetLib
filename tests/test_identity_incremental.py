import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'python3.11libs'))
from soul_asset_browser.asset_identity import IdentityStore
from soul_asset_browser.project_collections import asset_key, legacy_asset_key, CollectionStore
from soul_asset_browser.tag_index import TagStore
from soul_asset_browser.libraries.base import AssetEntry
from soul_asset_browser.libraries.generic import GenericLibraryProvider
from soul_asset_browser.incremental import scoped_provider


class IdentityTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=ROOT / 'tests')
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.store = IdentityStore(self.root / 'ids.sqlite3')
        self.provider = GenericLibraryProvider('Local', str(self.root))

    def entry(self, path):
        return AssetEntry(Path(path).stem, 'model', str(Path(path).parent),
                          metadata={'file': str(path)}, library=self.provider)

    def test_reusing_old_path_does_not_merge_with_moved_asset(self):
        first = self.root / 'old.obj'
        first.write_text('original')
        old = self.entry(first)
        self.store.assign([old])
        moved = self.root / 'moved.obj'
        first.rename(moved)
        moved_entry = self.entry(moved)
        self.store.assign([moved_entry])
        first.write_text('new unrelated asset')
        replacement = self.entry(first)
        self.store.assign([replacement, moved_entry])
        self.assertNotEqual(replacement.metadata['soul_asset_id'], moved_entry.metadata['soul_asset_id'])

    def test_move_and_rename_preserve_id_and_migrate_metadata(self):
        source = self.root / 'old.obj'
        source.write_text('mesh')
        entry = self.entry(source)
        legacy = legacy_asset_key(entry)
        tags = TagStore(self.root / 'tags.sqlite3')
        tags.edit([legacy], ['hero'])
        collections = CollectionStore(self.root / 'collections.json')
        collection = collections.create('Scene', [legacy])
        self.store.assign([entry])
        stable = asset_key(entry)
        tags.migrate_keys(self.store.aliases())
        collections.migrate_keys(self.store.aliases())
        source.rename(self.root / 'new.obj')
        renamed = self.entry(self.root / 'new.obj')
        self.store.assign([renamed])
        self.assertEqual(asset_key(renamed), stable)
        self.assertEqual(tags.assignments()[stable], {'hero'})
        self.assertEqual(collections.list()[0]['members'], [stable])

    def test_duplicate_files_remain_distinct(self):
        a, b = self.root / 'a.obj', self.root / 'b.obj'
        a.write_text('identical')
        shutil.copy2(a, b)
        entries = [self.entry(a), self.entry(b)]
        self.store.assign(entries)
        self.assertNotEqual(asset_key(entries[0]), asset_key(entries[1]))

    def test_atomic_asset_replacement_preserves_id(self):
        source = self.root / 'asset.obj'
        source.write_text('old')
        first = self.entry(source)
        self.store.assign([first])
        replacement = self.root / 'new.tmp'
        replacement.write_text('new')
        os.replace(replacement, source)
        second = self.entry(source)
        self.store.assign([second])
        self.assertEqual(asset_key(first), asset_key(second))

    def test_scoped_scan_matches_full_scan_and_keeps_other_objects(self):
        for name in ('one', 'two'):
            folder = self.root / name
            folder.mkdir()
            (folder / (name + '.obj')).write_text('v 0 0 0')
        with patch.dict(os.environ, {'SOUL_ASSET_ID_DB': str(self.root / 'scan_ids.sqlite3')}):
            before = self.provider.scan()
            unaffected = next(e for e in before if e.name == 'two')
            newfile = self.root / 'one/added.obj'
            newfile.write_text('v 0 1 0')
            scoped = scoped_provider(self.provider, before, [str(newfile)])
            self.assertIsNotNone(scoped)
            partial = scoped.scan()
            complete = self.provider.scan()
            self.assertEqual({(e.name,e.asset_type,e.folder_path) for e in partial},
                             {(e.name,e.asset_type,e.folder_path) for e in complete})
            self.assertIn(unaffected, partial)
            self.assertTrue(all(e.library is self.provider for e in partial))
            self.assertIs(next(e for e in partial if e.name == 'two'), unaffected)
