import hashlib
import os
import shutil
import tempfile
import unittest
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'python3.11libs'))

from soul_asset_browser.libraries.base import AssetEntry
from soul_asset_browser import (
    geo_preview,
    hdri_preview,
    texture_preview,
    mat_preview,
    thumbnail_cache,
    asset_grid,
)
from soul_asset_browser.main_panel import _BrowserContent


class MockLibrary:
    def __init__(self, name, root):
        self.name = name
        self.root = root

    def get_asset_files(self, entry):
        return [entry.metadata.get('file')] if entry.metadata and entry.metadata.get('file') else []


class TestAssetDeleteCache(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix='soul_test_delete_')
        self.cache_root = os.path.join(self.temp_dir, 'cache')
        self.lib_root = os.path.join(self.temp_dir, 'library')
        self.folder_path = os.path.join(self.lib_root, 'Models')
        os.makedirs(self.cache_root, exist_ok=True)
        os.makedirs(self.folder_path, exist_ok=True)
        self.lib = MockLibrary('TestLib', self.lib_root)

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_purge_asset_cache_model(self):
        src_file = os.path.join(self.folder_path, 'Table.fbx')
        with open(src_file, 'wb') as f:
            f.write(b'FBX_DUMMY_HEADER_BYTES_OVER_128_' + b'x' * 200)

        entry = AssetEntry(
            name='Table',
            asset_type='model',
            folder_path=self.folder_path,
            library=self.lib,
            metadata={'file': src_file}
        )

        # 1. Mirrored preview path in geo_previews
        preview_p = geo_preview.cache_path_for(src_file, self.cache_root,
                                              library_name=self.lib.name, library_root=self.lib.root)
        os.makedirs(os.path.dirname(preview_p), exist_ok=True)
        with open(preview_p, 'wb') as f:
            f.write(b'PREVIEW_BYTES')
        with open(preview_p + '.meta', 'w', encoding='utf-8') as f:
            f.write('{"kind": "generated"}')
        with open(preview_p + '.fail', 'w', encoding='utf-8') as f:
            f.write('fail')

        entry.preview_path = preview_p

        # 2. Pre-scaled cache in thumbnail_cache (<cache_root>/<hash>.jpg)
        key = hashlib.md5(preview_p.encode('utf-8')).hexdigest()
        scaled_cache = os.path.join(self.cache_root, key + '.jpg')
        with open(scaled_cache, 'wb') as f:
            f.write(b'SCALED_PIXMAP_BYTES')
        thumbnail_cache._VALID_CACHED_MTIMES[scaled_cache] = 12345
        asset_grid._icon_cache[(scaled_cache, 12345)] = 'dummy_icon'

        # 3. USD bake directory in cache_root/usd/Table
        usd_bake_dir = os.path.join(self.cache_root, 'usd', 'Table')
        os.makedirs(usd_bake_dir, exist_ok=True)
        bake_file = os.path.join(usd_bake_dir, 'Table.usd')
        with open(bake_file, 'w') as f:
            f.write('#usda 1.0')

        # Verify files exist before purge
        self.assertTrue(os.path.isfile(preview_p))
        self.assertTrue(os.path.isfile(preview_p + '.meta'))
        self.assertTrue(os.path.isfile(preview_p + '.fail'))
        self.assertTrue(os.path.isfile(scaled_cache))
        self.assertTrue(os.path.isdir(usd_bake_dir))

        # Perform purge
        _BrowserContent._purge_asset_cache(entry, self.cache_root, delete_bakes=True)

        # Verify cache files are deleted
        self.assertFalse(os.path.exists(preview_p))
        self.assertFalse(os.path.exists(preview_p + '.meta'))
        self.assertFalse(os.path.exists(preview_p + '.fail'))
        self.assertFalse(os.path.exists(scaled_cache))
        self.assertNotIn(scaled_cache, thumbnail_cache._VALID_CACHED_MTIMES)
        self.assertNotIn((scaled_cache, 12345), asset_grid._icon_cache)
        self.assertFalse(os.path.exists(usd_bake_dir))

        # Verify original source asset file is intact!
        self.assertTrue(os.path.isfile(src_file))

    def test_purge_asset_cache_material(self):
        mat_file = os.path.join(self.folder_path, 'Gold.json')
        with open(mat_file, 'w', encoding='utf-8') as f:
            f.write('{"type": "material"}')

        entry = AssetEntry(
            name='Gold',
            asset_type='material',
            folder_path=self.folder_path,
            library=self.lib,
            metadata={'file': mat_file}
        )

        mat_key = mat_preview.cache_key_for_entry(entry)
        mat_preview_dir = os.path.join(self.cache_root, 'mat_previews', 'v2', 'karma')
        os.makedirs(mat_preview_dir, exist_ok=True)
        mat_jpg = os.path.join(mat_preview_dir, mat_key + '.jpg')
        with open(mat_jpg, 'wb') as f:
            f.write(b'MAT_JPG_BYTES')
        with open(mat_jpg + '.meta', 'w', encoding='utf-8') as f:
            f.write('{"tex_hash": "abc"}')

        entry.preview_path = mat_jpg

        # Pre-scaled cache
        scaled_cache = os.path.join(self.cache_root, hashlib.md5(mat_jpg.encode('utf-8')).hexdigest() + '.jpg')
        with open(scaled_cache, 'wb') as f:
            f.write(b'SCALED_MAT_BYTES')

        self.assertTrue(os.path.isfile(mat_jpg))
        self.assertTrue(os.path.isfile(mat_jpg + '.meta'))
        self.assertTrue(os.path.isfile(scaled_cache))

        # Purge
        _BrowserContent._purge_asset_cache(entry, self.cache_root, delete_bakes=True)

        self.assertFalse(os.path.exists(mat_jpg))
        self.assertFalse(os.path.exists(mat_jpg + '.meta'))
        self.assertFalse(os.path.exists(scaled_cache))
        self.assertTrue(os.path.isfile(mat_file))

    def test_purge_asset_cache_hdri_mirrored(self):
        hdri_file = os.path.join(self.folder_path, 'Sunset.hdr')
        with open(hdri_file, 'wb') as f:
            f.write(b'#?RADIANCE\n' + b'x' * 200)

        entry = AssetEntry(
            name='Sunset',
            asset_type='hdri',
            folder_path=self.folder_path,
            library=self.lib,
            metadata={'file': hdri_file}
        )

        mirrored = hdri_preview.mirrored_thumb_path(entry, self.cache_root)
        self.assertTrue(bool(mirrored))
        os.makedirs(os.path.dirname(mirrored), exist_ok=True)
        with open(mirrored, 'wb') as f:
            f.write(b'HDRI_THUMB')

        scaled_cache = os.path.join(self.cache_root, hashlib.md5(mirrored.encode('utf-8')).hexdigest() + '.jpg')
        with open(scaled_cache, 'wb') as f:
            f.write(b'SCALED_HDRI')

        # Purge
        _BrowserContent._purge_asset_cache(entry, self.cache_root, delete_bakes=True)

        self.assertFalse(os.path.exists(mirrored))
        self.assertFalse(os.path.exists(scaled_cache))
        self.assertTrue(os.path.isfile(hdri_file))

    def test_purge_asset_cache_usd_pack_cards(self):
        usd_file = os.path.join(self.folder_path, 'Plants.usd')
        with open(usd_file, 'wb') as f:
            f.write(b'#usda 1.0\n' + b'x' * 200)

        entry = AssetEntry(
            name='Plants',
            asset_type='model',
            folder_path=self.folder_path,
            library=self.lib,
            metadata={'file': usd_file}
        )

        sample = geo_preview.prim_preview_path(usd_file, '/x', self.cache_root)
        card_dir = os.path.dirname(sample)
        os.makedirs(card_dir, exist_ok=True)
        with open(os.path.join(card_dir, 'prim1.jpg'), 'wb') as f:
            f.write(b'PRIM_BYTES')

        self.assertTrue(os.path.isdir(card_dir))

        _BrowserContent._purge_asset_cache(entry, self.cache_root, delete_bakes=True)

        self.assertFalse(os.path.exists(card_dir))
        self.assertTrue(os.path.isfile(usd_file))

    def test_delete_bakes_flag_respected(self):
        src_file = os.path.join(self.folder_path, 'Chair.fbx')
        with open(src_file, 'wb') as f:
            f.write(b'FBX_BYTES_' + b'x' * 200)

        entry = AssetEntry(
            name='Chair',
            asset_type='model',
            folder_path=self.folder_path,
            library=self.lib,
            metadata={'file': src_file}
        )

        mirrored = hdri_preview.mirrored_thumb_path(entry, self.cache_root)
        os.makedirs(os.path.dirname(mirrored), exist_ok=True)
        with open(mirrored, 'wb') as f:
            f.write(b'THUMB')

        usd_bake_dir = os.path.join(self.cache_root, 'usd', 'Chair')
        os.makedirs(usd_bake_dir, exist_ok=True)

        # Purge with delete_bakes=False (e.g. Delete Thumbnail menu action)
        _BrowserContent._purge_asset_cache(entry, self.cache_root, delete_bakes=False)

        # Thumbnail deleted, bake preserved!
        self.assertFalse(os.path.exists(mirrored))
        self.assertTrue(os.path.isdir(usd_bake_dir))

    def test_on_delete_directory_requested_purges_cache(self):
        # Create subfolder and asset inside it
        sub_dir = os.path.join(self.folder_path, 'SubCategory')
        os.makedirs(sub_dir, exist_ok=True)
        sub_file = os.path.join(sub_dir, 'Prop.fbx')
        with open(sub_file, 'wb') as f:
            f.write(b'PROP_BYTES_' + b'x' * 200)

        entry = AssetEntry(
            name='Prop',
            asset_type='model',
            folder_path=sub_dir,
            library=self.lib,
            metadata={'file': sub_file}
        )

        # Create cached thumbnail
        mirrored = hdri_preview.mirrored_thumb_path(entry, self.cache_root)
        os.makedirs(os.path.dirname(mirrored), exist_ok=True)
        with open(mirrored, 'wb') as f:
            f.write(b'PROP_THUMB')

        scaled = os.path.join(self.cache_root, hashlib.md5(mirrored.encode('utf-8')).hexdigest() + '.jpg')
        with open(scaled, 'wb') as f:
            f.write(b'PROP_SCALED')

        self.assertTrue(os.path.isfile(mirrored))
        self.assertTrue(os.path.isfile(scaled))

        # Setup mock content
        class MockContent:
            def __init__(self, cache_root, entries):
                self._cache_root_val = cache_root
                self._all_entries = entries
                self._purge_asset_cache = staticmethod(_BrowserContent._purge_asset_cache)
            def _cache_root(self):
                return self._cache_root_val

        content = MockContent(self.cache_root, [entry])

        # Simulate the directory deletion logic
        norm_folder = os.path.normcase(os.path.normpath(sub_dir))
        for e in content._all_entries:
            fp = getattr(e, 'folder_path', None)
            if fp:
                n_fp = os.path.normcase(os.path.normpath(fp))
                if n_fp == norm_folder or n_fp.startswith(norm_folder + os.sep):
                    content._purge_asset_cache(e, content._cache_root(), delete_bakes=True)

        self.assertFalse(os.path.exists(mirrored))
        self.assertFalse(os.path.exists(scaled))


if __name__ == '__main__':
    unittest.main()
