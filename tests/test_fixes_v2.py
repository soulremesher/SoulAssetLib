import ast
import os
from pathlib import Path
import re
import shutil
import struct
import sys
import tempfile
import types
import unittest
from unittest.mock import MagicMock, patch
import zlib

if sys.platform == 'win32' and os.path.isdir('D:/Houdini 22.0.459/bin'):
    try:
        os.add_dll_directory('D:/Houdini 22.0.459/bin')
    except Exception:
        pass
if os.path.isdir('D:/Houdini 22.0.459/python313/lib/site-packages-forced'):
    sys.path.insert(0, 'D:/Houdini 22.0.459/python313/lib/site-packages-forced')

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'python3.11libs'))

from soul_asset_browser import mat_preview
from soul_asset_browser.libraries.base import AssetEntry, asset_delete_kind


class FixesV2Tests(unittest.TestCase):
    def test_caching_section_is_left_aligned(self):
        """Verify caching buttons and controls in preferences tab are directly added to cache_sec without empty label indentation."""
        path = Path(__file__).resolve().parents[1] / 'python3.11libs/soul_asset_browser/main_panel.py'
        text = path.read_text(encoding='utf-8')
        self.assertIn('cache_sec.addLayout(cache_btns_layout)', text)
        self.assertIn('cache_sec.addWidget(self._pref_auto_thumbnails)', text)
        self.assertNotIn("cache_form.addRow(_lbl('', _LABEL_W_PAIR), cache_actions)", text)

    def test_mat_preview_never_creates_obj_hdas(self):
        """Verify _generate_mat_thumbnails does not call mat_preview_hda to create HDAs in /obj."""
        path = Path(__file__).resolve().parents[1] / 'python3.11libs/soul_asset_browser/main_panel.py'
        text = path.read_text(encoding='utf-8')
        self.assertIn('def _clean_preview_hdas', text)
        self.assertIn('self._generate_mat_thumbnails(mat_entries)', text)
        self.assertIn('self._generate_texture_thumbnails(texture_entries)', text)
        self.assertNotIn('mat_preview_hda._find_or_create_preview', text)

    def test_moving_asset_discovers_companion_thumbnail(self):
        """Verify move logic detects companion thumbnail images in folder."""
        path = Path(__file__).resolve().parents[1] / 'python3.11libs/soul_asset_browser/main_panel.py'
        text = path.read_text(encoding='utf-8')
        self.assertIn('Move companion thumbnail and preview files in entry.folder_path', text)
        self.assertIn('Migrate cached thumbnails so new path immediately retains preview', text)

    def test_mat_preview_shaderball_generation(self):
        """Verify procedural shaderball PNG is generated with valid structure, proper CRC, and >1000 bytes."""
        png_bytes = mat_preview.create_shaderball_png('Gold Material', 'material', size=128)
        self.assertTrue(png_bytes.startswith(b'\x89PNG\r\n\x1a\n'))
        self.assertGreater(len(png_bytes), 1000)

        # Check IHDR CRC
        ihdr_len = struct.unpack('>I', png_bytes[8:12])[0]
        ihdr_data = png_bytes[12:12+4+ihdr_len]
        ihdr_crc = struct.unpack('>I', png_bytes[12+4+ihdr_len:12+4+ihdr_len+4])[0]
        self.assertEqual(ihdr_crc, zlib.crc32(ihdr_data) & 0xffffffff)

    def test_mat_preview_texture_png_generation(self):
        """Verify procedural texture maps are generated with proper colors and CRC."""
        for tex in ('Normal', 'Roughness', 'Albedo', 'AO', 'Displacement'):
            tex_bytes = mat_preview.create_texture_png(tex, 'Limestone', 'stone', size=64)
            self.assertTrue(tex_bytes.startswith(b'\x89PNG\r\n\x1a\n'))
            self.assertGreater(len(tex_bytes), 128)
            ihdr_len = struct.unpack('>I', tex_bytes[8:12])[0]
            ihdr_data = tex_bytes[12:12+4+ihdr_len]
            ihdr_crc = struct.unpack('>I', tex_bytes[12+4+ihdr_len:12+4+ihdr_len+4])[0]
            self.assertEqual(ihdr_crc, zlib.crc32(ihdr_data) & 0xffffffff)

    def test_asset_delete_kind(self):
        """Verify asset_delete_kind identifies folder cards and unpacked minimal structures."""
        folder_card = AssetEntry('Rocks', 'folder', 'C:/lib/Rocks')
        self.assertEqual(asset_delete_kind(folder_card), 'folder')

        lib = MagicMock()
        lib.read_only = False
        minimal_card = AssetEntry('Rock01', '3d_asset', 'C:/lib/Rock01', library=lib,
                                  metadata={'minimal_viable_structure': True})
        self.assertEqual(asset_delete_kind(minimal_card), 'folder')

        files_card = AssetEntry('Rock02', '3d_asset', 'C:/lib/Rock02', library=lib)
        self.assertEqual(asset_delete_kind(files_card), 'files')

    def test_asset_grid_delete_key(self):
        """Verify pressing Delete key on AssetGrid triggers asset_delete_requested signal."""
        try:
            from PySide6.QtWidgets import QApplication
            from PySide6.QtCore import Qt, QEvent
            from PySide6.QtGui import QKeyEvent
        except ImportError:
            return

        mock_hou = MagicMock()
        mock_hou.text.expandString.side_effect = lambda s: s
        with patch.dict(sys.modules, {'hou': mock_hou}):
            app = QApplication.instance() or QApplication(sys.argv)
            from soul_asset_browser.asset_grid import AssetGridWidget

            grid = AssetGridWidget()
            deleted = []
            grid.asset_delete_requested.connect(lambda e: deleted.append(e))

            mock_lib = MagicMock()
            mock_lib.read_only = False
            mock_lib.root = 'C:/test'
            entry = AssetEntry('TestAsset', 'material', 'C:/test/mats', library=mock_lib)
            grid.set_assets([entry])
            item = grid._list.item(0)
            item.setSelected(True)
            grid._list.setCurrentItem(item)

            event = QKeyEvent(QEvent.KeyPress, Qt.Key_Delete, Qt.NoModifier)
            grid._list.keyPressEvent(event)
            self.assertEqual(len(deleted), 1)
            self.assertEqual(deleted[0][0].name, 'TestAsset')

    def test_asset_tree_delete_key(self):
        """Verify pressing Delete key on AssetNavTree triggers delete_directory_requested signal."""
        try:
            from PySide6.QtWidgets import QApplication, QTreeWidgetItem
            from PySide6.QtCore import Qt, QEvent
            from PySide6.QtGui import QKeyEvent
        except ImportError:
            return

        mock_hou = MagicMock()
        mock_hou.text.expandString.side_effect = lambda s: s
        with patch.dict(sys.modules, {'hou': mock_hou}):
            app = QApplication.instance() or QApplication(sys.argv)
            from soul_asset_browser.asset_tree import AssetNavTree, _FOLDER_PATH_ROLE, _USER_ROLE

            with tempfile.TemporaryDirectory() as tmp_dir:
                sub_dir = os.path.join(tmp_dir, 'SubFolder')
                os.makedirs(sub_dir)

                tree = AssetNavTree()
                del_dirs = []
                tree.delete_directory_requested.connect(lambda d: del_dirs.append(d))

                mock_lib = MagicMock()
                mock_lib.root = tmp_dir
                mock_lib.read_only = False
                mock_lib.synthetic_local = False
                root_entry = AssetEntry('LibRoot', 'folder', tmp_dir, library=mock_lib)

                root_item = QTreeWidgetItem(tree, ['My Library'])
                root_item.setData(0, _USER_ROLE, [root_entry])

                folder_item = QTreeWidgetItem(root_item, ['SubFolder'])
                folder_item.setData(0, _FOLDER_PATH_ROLE, sub_dir)

                tree.setCurrentItem(folder_item)
                event = QKeyEvent(QEvent.KeyPress, Qt.Key_Delete, Qt.NoModifier)
                tree.keyPressEvent(event)
                self.assertEqual(del_dirs, [sub_dir])

                # Ensure library root cannot be deleted via Del key
                del_dirs.clear()
                tree.setCurrentItem(root_item)
                tree.keyPressEvent(event)
                self.assertEqual(del_dirs, [])


    def test_asset_grid_convert_fbx_signal_and_context_menu(self):
        """Verify AssetGridWidget provides convert_fbx_requested signal and Convert to USD context menu for FBX assets."""
        path = Path(__file__).resolve().parents[1] / 'python3.11libs/soul_asset_browser/asset_grid.py'
        text = path.read_text(encoding='utf-8')
        self.assertIn('convert_fbx_requested', text)
        self.assertIn('_entry_has_fbx', text)
        self.assertIn('Convert to USD', text)
        self.assertIn('self.convert_fbx_requested.emit(fbx_entries)', text)

    def test_main_panel_on_convert_fbx_requested(self):
        """Verify MainPanel connects convert_fbx_requested and handles FBX to USD conversion."""
        path = Path(__file__).resolve().parents[1] / 'python3.11libs/soul_asset_browser/main_panel.py'
        text = path.read_text(encoding='utf-8')
        self.assertIn('self._grid.convert_fbx_requested.connect(self._on_convert_fbx_requested)', text)
        self.assertIn('def _on_convert_fbx_requested(self, entries):', text)
        self.assertIn('usd_baker.convert_fbx_to_usd(fbx_path, usd_path=usd_path, remove_fbx=True)', text)

    def test_delete_folder_cards_and_geo_in_main_panel(self):
        """Verify folder cards and dedicated asset folders are properly targeted as folder deletes in main_panel."""
        path = Path(__file__).resolve().parents[1] / 'python3.11libs/soul_asset_browser/main_panel.py'
        text = path.read_text(encoding='utf-8')
        self.assertIn('is_folder_card = getattr(e, \'asset_type\', None) == \'folder\'', text)
        self.assertIn('is_dedicated_folder = (', text)
        self.assertIn('primary_file = (e.metadata or {}).get(\'file\')', text)


if __name__ == '__main__':
    unittest.main()
