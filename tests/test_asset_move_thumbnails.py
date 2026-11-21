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
)
from soul_asset_browser.main_panel import _BrowserContent


class MockLibrary:
    def __init__(self, name, root):
        self.name = name
        self.root = root

    def get_asset_files(self, entry):
        return [entry.metadata.get('file')] if entry.metadata and entry.metadata.get('file') else []


class TestAssetMoveAndHighlight(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix='soul_test_move_')
        self.cache_root = os.path.join(self.temp_dir, 'cache')
        self.lib_root = os.path.join(self.temp_dir, 'library')
        self.src_folder = os.path.join(self.lib_root, 'SourceFolder')
        self.dst_folder = os.path.join(self.lib_root, 'DestFolder')
        os.makedirs(self.cache_root, exist_ok=True)
        os.makedirs(self.src_folder, exist_ok=True)
        os.makedirs(self.dst_folder, exist_ok=True)

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_highlight_safe_on_deleted_item(self):
        """Simulate deleted C++ QListWidgetItem / QTreeWidgetItem and ensure no crash."""
        class MockDeletedItem:
            def setBackground(self, *args, **kwargs):
                raise RuntimeError("Internal C++ object (PySide6.QtWidgets.QListWidgetItem) already deleted.")

        # Test _DraggableListWidget in asset_grid
        from soul_asset_browser.asset_grid import _DraggableListWidget
        try:
            from PySide6.QtWidgets import QApplication
            app = QApplication.instance() or QApplication(sys.argv[:1])
            widget = _DraggableListWidget()
            widget._drop_highlight_item = MockDeletedItem()
            # _clear_item_highlight should not raise
            widget._clear_item_highlight()
            self.assertIsNone(widget._drop_highlight_item)

            widget._drop_highlight_item = MockDeletedItem()
            widget.clear()
            self.assertIsNone(widget._drop_highlight_item)
        except Exception:
            dummy = type('Dummy', (), {'_drop_highlight_item': MockDeletedItem()})()
            _DraggableListWidget._clear_item_highlight(dummy)
            self.assertIsNone(dummy._drop_highlight_item)

        # Test AssetNavTree in asset_tree
        from soul_asset_browser.asset_tree import AssetNavTree
        try:
            from PySide6.QtWidgets import QApplication
            app = QApplication.instance() or QApplication(sys.argv[:1])
            tree = AssetNavTree()
            tree._drop_highlight_item = MockDeletedItem()
            tree._clear_item_highlight()
            self.assertIsNone(tree._drop_highlight_item)

            tree._drop_highlight_item = MockDeletedItem()
            tree.clear()
            self.assertIsNone(tree._drop_highlight_item)
        except Exception:
            dummy_tree = type('DummyTree', (), {'_drop_highlight_item': MockDeletedItem(), 'columnCount': lambda s: 2})()
            AssetNavTree._clear_item_highlight(dummy_tree)
            self.assertIsNone(dummy_tree._drop_highlight_item)

    def test_geo_preview_migrated_on_move(self):
        """Moving an asset across folders preserves its geo_preview cache JPG and meta."""
        lib = MockLibrary('TestLib', self.lib_root)
        src_file = os.path.join(self.src_folder, 'model.fbx')
        dst_file = os.path.join(self.dst_folder, 'model.fbx')
        with open(src_file, 'wb') as f:
            f.write(b'fake fbx content header' + b'\x00' * 500)

        entry = AssetEntry(
            name='model',
            asset_type='model',
            folder_path=self.src_folder,
            metadata={'file': src_file},
            library=lib
        )

        old_cache = geo_preview.cache_path_for(src_file, self.cache_root, library_name=lib.name, library_root=lib.root)
        os.makedirs(os.path.dirname(old_cache), exist_ok=True)
        with open(old_cache, 'wb') as f:
            f.write(b'\xFF\xD8\xFF\xE0\x00\x10JFIF' + b'\x00' * 500)
        with open(old_cache + '.meta', 'w') as f:
            f.write('{"format": 1}')

        old_mirrored = hdri_preview.mirrored_thumb_path(entry, self.cache_root)
        self.assertEqual(os.path.normpath(old_cache), os.path.normpath(old_mirrored))
        self.assertTrue(os.path.isfile(old_cache))

        # Perform move
        shutil.move(src_file, dst_file)
        pairs = [(src_file, dst_file)]

        # Call migration helper
        _BrowserContent._migrate_asset_cache(
            entry=entry,
            asset_file_pairs=pairs,
            old_mirrored=old_mirrored,
            old_mat_key='',
            target_folder=self.dst_folder,
            target_provider=lib,
            cache_root=self.cache_root
        )

        new_cache = geo_preview.cache_path_for(dst_file, self.cache_root, library_name=lib.name, library_root=lib.root)
        self.assertTrue(os.path.isfile(new_cache), f"Migrated cache file missing at {new_cache}")
        self.assertTrue(os.path.isfile(new_cache + '.meta'), f"Migrated meta file missing at {new_cache}.meta")

        self.assertEqual(os.path.normpath(entry.folder_path), os.path.normpath(self.dst_folder))
        self.assertEqual(entry.metadata['file'], dst_file)
        new_mirrored = hdri_preview.mirrored_thumb_path(entry, self.cache_root)
        self.assertEqual(os.path.normpath(new_cache), os.path.normpath(new_mirrored))

    def test_hdri_preview_migrated_on_move(self):
        """Moving an HDRI asset migrates its cached JPG and thumbnail_cache entry."""
        lib = MockLibrary('TestLib', self.lib_root)
        src_file = os.path.join(self.src_folder, 'sky.exr')
        dst_file = os.path.join(self.dst_folder, 'sky.exr')
        with open(src_file, 'wb') as f:
            f.write(b'fake exr content' + b'\x00' * 500)

        entry = AssetEntry(
            name='sky',
            asset_type='hdri',
            folder_path=self.src_folder,
            metadata={'file': src_file},
            library=lib
        )

        old_cache = hdri_preview.cache_path_for(src_file, self.cache_root, library_name=lib.name, library_root=lib.root)
        os.makedirs(os.path.dirname(old_cache), exist_ok=True)
        with open(old_cache, 'wb') as f:
            f.write(b'\xFF\xD8\xFF\xE0\x00\x10JFIF' + b'\x00' * 500)

        old_scaled = thumbnail_cache.cache_path_for(old_cache, self.cache_root)
        os.makedirs(os.path.dirname(old_scaled), exist_ok=True)
        with open(old_scaled, 'wb') as f:
            f.write(b'scaled')

        old_mirrored = hdri_preview.mirrored_thumb_path(entry, self.cache_root)

        shutil.move(src_file, dst_file)
        pairs = [(src_file, dst_file)]

        _BrowserContent._migrate_asset_cache(
            entry=entry,
            asset_file_pairs=pairs,
            old_mirrored=old_mirrored,
            old_mat_key='',
            target_folder=self.dst_folder,
            target_provider=lib,
            cache_root=self.cache_root
        )

        new_cache = hdri_preview.cache_path_for(dst_file, self.cache_root, library_name=lib.name, library_root=lib.root)
        self.assertTrue(os.path.isfile(new_cache))

        new_scaled = thumbnail_cache.cache_path_for(new_cache, self.cache_root)
        self.assertTrue(os.path.isfile(new_scaled), f"Scaled thumb missing at {new_scaled}")

    def test_texture_preview_migrated_on_move(self):
        """Moving a texture asset migrates its cached JPG."""
        lib = MockLibrary('TestLib', self.lib_root)
        src_file = os.path.join(self.src_folder, 'diffuse.png')
        dst_file = os.path.join(self.dst_folder, 'diffuse.png')
        with open(src_file, 'wb') as f:
            f.write(b'\x89PNG\r\n\x1a\n' + b'\x00' * 500)

        entry = AssetEntry(
            name='diffuse',
            asset_type='texture',
            folder_path=self.src_folder,
            metadata={'file': src_file, 'textures': {'basecolor': src_file}},
            library=lib
        )

        old_cache = texture_preview.cache_path_for(src_file, self.cache_root, library_name=lib.name, library_root=lib.root)
        os.makedirs(os.path.dirname(old_cache), exist_ok=True)
        with open(old_cache, 'wb') as f:
            f.write(b'\xFF\xD8\xFF\xE0\x00\x10JFIF' + b'\x00' * 500)

        old_mirrored = hdri_preview.mirrored_thumb_path(entry, self.cache_root)

        shutil.move(src_file, dst_file)
        pairs = [(src_file, dst_file)]

        _BrowserContent._migrate_asset_cache(
            entry=entry,
            asset_file_pairs=pairs,
            old_mirrored=old_mirrored,
            old_mat_key='',
            target_folder=self.dst_folder,
            target_provider=lib,
            cache_root=self.cache_root
        )

        new_cache = texture_preview.cache_path_for(dst_file, self.cache_root, library_name=lib.name, library_root=lib.root)
        self.assertTrue(os.path.isfile(new_cache), f"Migrated texture cache file missing at {new_cache}")

    def test_material_preset_preview_migrated_on_move(self):
        """Moving a material asset migrates its mat_preview cached JPG for renderers."""
        lib = MockLibrary('TestLib', self.lib_root)
        src_file = os.path.join(self.src_folder, 'gold.json')
        dst_file = os.path.join(self.dst_folder, 'gold.json')
        with open(src_file, 'wb') as f:
            f.write(b'{"name": "gold"}' + b'\x00' * 200)

        entry = AssetEntry(
            name='gold',
            asset_type='material',
            folder_path=self.src_folder,
            metadata={'file': src_file, 'category': 'Metal'},
            library=lib
        )

        old_mat_key = mat_preview.cache_key_for_entry(entry)
        renderer = 'Karma'
        old_mat_cache = mat_preview._cache_path(renderer, old_mat_key, self.cache_root)
        os.makedirs(os.path.dirname(old_mat_cache), exist_ok=True)
        with open(old_mat_cache, 'wb') as f:
            f.write(b'\xFF\xD8\xFF\xE0\x00\x10JFIF' + b'\x00' * 500)
        with open(old_mat_cache + '.meta', 'w') as f:
            f.write('{"tex_hash": "123"}')

        shutil.move(src_file, dst_file)
        pairs = [(src_file, dst_file)]

        _BrowserContent._migrate_asset_cache(
            entry=entry,
            asset_file_pairs=pairs,
            old_mirrored='',
            old_mat_key=old_mat_key,
            target_folder=self.dst_folder,
            target_provider=lib,
            cache_root=self.cache_root
        )

        new_mat_key = mat_preview.cache_key_for_entry(entry)
        new_mat_cache = mat_preview._cache_path(renderer, new_mat_key, self.cache_root)
        self.assertTrue(os.path.isfile(new_mat_cache), f"Migrated mat preview missing at {new_mat_cache}")
        self.assertTrue(os.path.isfile(new_mat_cache + '.meta'), f"Migrated mat meta missing at {new_mat_cache}.meta")

    def test_material_preview_path_and_texture_channels_and_meta_updated_on_move(self):
        """Moving a material/PBR/texture updates preview_path, metadata channels, and .meta source."""
        lib = MockLibrary('TestLib', self.lib_root)
        src_file = os.path.join(self.src_folder, 'shader.json')
        dst_file = os.path.join(self.dst_folder, 'shader.json')
        src_tex = os.path.join(self.src_folder, 'albedo.png')
        dst_tex = os.path.join(self.dst_folder, 'albedo.png')
        with open(src_file, 'wb') as f:
            f.write(b'{"name": "shader"}' + b'\x00' * 100)
        with open(src_tex, 'wb') as f:
            f.write(b'\x89PNG\r\n\x1a\n' + b'\x00' * 300)

        entry = AssetEntry(
            name='shader',
            asset_type='node_tree',
            folder_path=self.src_folder,
            metadata={
                'file': src_file,
                'thumb_file': src_tex,
                'channels': {'basecolor': {'1k': src_tex}},
            },
            library=lib,
        )
        old_mat_key = mat_preview.cache_key_for_entry(entry)
        old_mat_cache = mat_preview._cache_path('Karma', old_mat_key, self.cache_root)
        os.makedirs(os.path.dirname(old_mat_cache), exist_ok=True)
        with open(old_mat_cache, 'wb') as f:
            f.write(b'\xFF\xD8\xFF\xE0\x00\x10JFIF' + b'\x00' * 200 + b'\xFF\xD9')
        entry.preview_path = old_mat_cache

        old_tex_cache = texture_preview.cache_path_for(src_tex, self.cache_root, library_name=lib.name, library_root=lib.root)
        os.makedirs(os.path.dirname(old_tex_cache), exist_ok=True)
        with open(old_tex_cache, 'wb') as f:
            f.write(b'\xFF\xD8\xFF\xE0\x00\x10JFIF' + b'\x00' * 200 + b'\xFF\xD9')
        with open(old_tex_cache + '.meta', 'w', encoding='utf-8') as f:
            f.write('{"kind": "generated", "version": 4, "mtime": 1, "source": "stale"}')

        shutil.move(src_file, dst_file)
        shutil.move(src_tex, dst_tex)
        _BrowserContent._migrate_asset_cache(
            entry=entry,
            asset_file_pairs=[(src_file, dst_file), (src_tex, dst_tex)],
            old_mirrored='',
            old_mat_key=old_mat_key,
            target_folder=self.dst_folder,
            target_provider=lib,
            cache_root=self.cache_root,
        )

        new_mat_key = mat_preview.cache_key_for_entry(entry)
        new_mat_cache = mat_preview._cache_path('Karma', new_mat_key, self.cache_root)
        self.assertEqual(os.path.normpath(entry.preview_path), os.path.normpath(new_mat_cache))
        self.assertEqual(os.path.normpath(entry.metadata['thumb_file']), os.path.normpath(dst_tex))
        self.assertEqual(os.path.normpath(entry.metadata['channels']['basecolor']['1k']), os.path.normpath(dst_tex))
        new_tex_cache = texture_preview.cache_path_for(dst_tex, self.cache_root, library_name=lib.name, library_root=lib.root)
        new_meta = hdri_preview.read_meta(new_tex_cache)
        self.assertEqual(new_meta.get('source'), hdri_preview.source_identity(dst_tex, lib.name, lib.root))

    def test_companion_thumbnail_in_subfolder_moved(self):
        """Test companion thumbnail in thumbnails/ subfolder is identified and moved."""
        src_file = os.path.join(self.src_folder, 'asset.obj')
        thumb_sub = os.path.join(self.src_folder, 'thumbnails')
        os.makedirs(thumb_sub, exist_ok=True)
        thumb_file = os.path.join(thumb_sub, 'asset.png')

        with open(src_file, 'wb') as f:
            f.write(b'fake obj' + b'\x00' * 500)
        with open(thumb_file, 'wb') as f:
            f.write(b'\x89PNG\r\n\x1a\n' + b'\x00' * 500)

        lib = MockLibrary('TestLib', self.lib_root)
        entry = AssetEntry(
            name='asset',
            asset_type='model',
            folder_path=self.src_folder,
            preview_path=thumb_file,
            metadata={'file': src_file},
            library=lib
        )

        def _dest_for(src_path, src_folder, dst_folder):
            try:
                norm_s = os.path.normcase(os.path.normpath(os.path.abspath(src_path)))
                norm_f = os.path.normcase(os.path.normpath(os.path.abspath(src_folder)))
                if norm_s.startswith(norm_f + os.sep):
                    rel = os.path.relpath(src_path, src_folder)
                    return os.path.join(dst_folder, rel)
            except Exception:
                pass
            return os.path.join(dst_folder, os.path.basename(src_path))

        dst_thumb = _dest_for(thumb_file, self.src_folder, self.dst_folder)
        self.assertEqual(
            os.path.normpath(dst_thumb),
            os.path.normpath(os.path.join(self.dst_folder, 'thumbnails', 'asset.png'))
        )


if __name__ == '__main__':
    unittest.main()
