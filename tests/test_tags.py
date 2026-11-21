import json
from pathlib import Path
import sys
import tempfile
import types
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'python3.11libs'))
from soul_asset_browser.tag_index import TagStore, TagIndex, normalize, vendor_tags
from soul_asset_browser.project_collections import asset_key


class TagTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=ROOT / 'tests')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = TagStore(self.root / 'tags.sqlite3')

    def entry(self, name, native=()):
        return types.SimpleNamespace(name=name, asset_type='model', folder_path=str(self.root / 'assets'),
            library=types.SimpleNamespace(name='Local', root=str(self.root)),
            metadata={'file': str(self.root / (name + '.blend'))}, _filter_tags=frozenset(native))

    def test_bulk_normalization_dedup_and_two_writers(self):
        self.store.edit(['a', 'b'], [' Wood ', 'ＷＯＯＤ', 'Painted'])
        other = TagStore(self.store.path)
        other.edit(['a'], ['hero'])
        self.assertEqual(self.store.assignments(), {'a': {'wood', 'painted', 'hero'}, 'b': {'wood', 'painted'}})
        self.store.edit(['b'], ['WOOD'], remove=True)
        self.assertEqual(self.store.assignments()['b'], {'painted'})

    def test_all_any_exclude_and_rebuild_after_delete(self):
        a, b, c = self.entry('rusty_chair', ['metal']), self.entry('wood_table'), self.entry('painted_chair')
        self.store.edit([asset_key(a), asset_key(c)], ['chair'])
        self.store.edit([asset_key(c)], ['painted'])
        index = TagIndex([a, b, c], self.store.assignments())
        self.assertEqual(index.select('chair, painted'), {asset_key(c)})
        self.assertEqual(index.select('metal, painted', 'ANY'), {asset_key(a), asset_key(c)})
        self.assertEqual(index.select('chair, -painted'), {asset_key(a)})
        self.assertEqual(index.select('format:blend'), {asset_key(a), asset_key(b), asset_key(c)})
        self.store.delete('chair')
        index = TagIndex([a, b, c], self.store.assignments())
        self.assertFalse(index.select('chair'))
        self.assertIn('rusty', index.suggestions([a]))

    def test_rename_merge_updates_dynamic_views(self):
        self.store.edit(['a'], ['wood'])
        self.store.edit(['b'], ['timber'])
        self.store.save_view('Wood props', {'tags': 'wood, -damaged', 'mode': 'ALL', 'search': 'chair'})
        self.store.rename('wood', 'timber')
        self.assertEqual(self.store.assignments(), {'a': {'timber'}, 'b': {'timber'}})
        self.assertEqual(self.store.views()[0][1]['tags'], 'timber, -damaged')
        self.store.rename('timber', 'timber')
        self.assertEqual(len(self.store.assignments()), 2)

    def test_invalid_tag_does_not_partially_write(self):
        self.store.edit(['a'], ['wood'])
        with self.assertRaises(ValueError): self.store.edit(['a'], ['valid', ''])
        self.assertEqual(self.store.assignments(), {'a': {'wood'}})
        with self.assertRaises(ValueError): normalize('a,b')

    def test_relative_identity_survives_root_move(self):
        entry = self.entry('hero')
        self.store.edit([asset_key(entry)], ['scene 3'])
        entry.folder_path = 'Z:/relocated/assets'
        entry.library.root = 'Z:/relocated'
        index = TagIndex([entry], self.store.assignments())
        self.assertEqual(index.select('scene 3'), {asset_key(entry)})

    def test_polyhaven_metadata_is_authoritative_and_local(self):
        (self.root / 'info.json').write_text(json.dumps({'type': 2, 'name': 'Chair',
            'tags': ['wood', ' Vintage '], 'categories': ['seating']}))
        self.assertEqual(vendor_tags(self.root), ['seating', 'vintage', 'wood'])

    def test_index_matches_bruteforce_for_large_library(self):
        entries = [self.entry('asset_' + str(i), ['wood' if i % 2 else 'metal', 'hero' if i % 5 else 'background']) for i in range(10000)]
        index = TagIndex(entries, {})
        wanted = {asset_key(e) for e in entries if {'metal', 'hero'} <= e._filter_tags}
        self.assertEqual(index.select('metal, hero'), wanted)

    def test_checkable_tag_filtering_without_input_field(self):
        from soul_asset_browser.tagging_ui import TaggingMixin
        a = self.entry('rusty_chair', ['metal', 'furniture'])
        b = self.entry('wood_table', ['wood', 'furniture'])
        c = self.entry('wood_chair', ['wood', 'furniture', 'chair'])
        entries = [a, b, c]

        class DummyBrowser(TaggingMixin):
            def __init__(self, index):
                self._tag_index = index
                self._checked_filter_tags = set()
                self._tag_input = None
            def _apply_filter(self):
                pass

        browser = DummyBrowser(TagIndex(entries, {}))
        self.assertFalse(browser._tags_active())
        self.assertEqual(browser._tags_filter_entries(entries), entries)

        # Filter by checked tag 'wood'
        browser._checked_filter_tags = {'wood'}
        self.assertTrue(browser._tags_active())
        filtered = browser._tags_filter_entries(entries)
        self.assertEqual({e.name for e in filtered}, {'wood_table', 'wood_chair'})

        # Filter by multiple checked tags 'wood' and 'chair' (AND logic)
        browser._checked_filter_tags = {'wood', 'chair'}
        filtered = browser._tags_filter_entries(entries)
        self.assertEqual({e.name for e in filtered}, {'wood_chair'})

        # Clear filters
        browser._clear_all_tag_filters()
        self.assertFalse(browser._tags_active())
        self.assertEqual(browser._tags_filter_entries(entries), entries)

