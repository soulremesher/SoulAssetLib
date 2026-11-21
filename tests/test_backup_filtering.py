import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, MagicMock

# Ensure python3.11libs is on sys.path
root_dir = Path(__file__).resolve().parents[1]
libs_dir = root_dir / 'python3.11libs'
if str(libs_dir) not in sys.path:
    sys.path.insert(0, str(libs_dir))

from soul_path_utils import is_backup_dir_name, is_backup_file_name, is_backup_path
from soul_asset_browser import fs_utils, hda_registry, hda_assets
from soul_asset_browser.libraries.user import UserLibraryProvider


class TestBackupFiltering(unittest.TestCase):
    def test_backup_predicates(self):
        # Backup directories
        self.assertTrue(is_backup_dir_name('backup'))
        self.assertTrue(is_backup_dir_name('Backup'))
        self.assertTrue(is_backup_dir_name('BACKUP'))
        self.assertTrue(is_backup_dir_name('backups'))
        self.assertTrue(is_backup_dir_name('_bak'))
        self.assertTrue(is_backup_dir_name('.bak'))
        self.assertTrue(is_backup_dir_name('tools_bak'))
        self.assertTrue(is_backup_dir_name('backup_archive'))
        self.assertFalse(is_backup_dir_name('HDAs'))
        self.assertFalse(is_backup_dir_name('Materials'))
        self.assertFalse(is_backup_dir_name('bake'))
        self.assertFalse(is_backup_dir_name('baked'))

        # Backup files
        self.assertTrue(is_backup_file_name('cop_soulremesher--Brushstrokes_Tex_Gen-1.0_bak1.hdanc'))
        self.assertTrue(is_backup_file_name('cop_soulremesher--Brushstrokes_Tex_Gen-1.0_bak70.hdanc'))
        self.assertTrue(is_backup_file_name('tool_bak1.hda'))
        self.assertTrue(is_backup_file_name('tool_bak.hda'))
        self.assertTrue(is_backup_file_name('tool.bak'))
        self.assertTrue(is_backup_file_name('tool.hda.bak'))
        self.assertTrue(is_backup_file_name('backup_tool.hda'))
        self.assertTrue(is_backup_file_name('bak_tool.hda'))
        self.assertTrue(is_backup_file_name('scene_bak1.hip'))
        self.assertTrue(is_backup_file_name('tool.hda~'))

        # False positives: normal files containing 'bake' or 'baked'
        self.assertFalse(is_backup_file_name('albedo_baked.png'))
        self.assertFalse(is_backup_file_name('bread_baker.obj'))
        self.assertFalse(is_backup_file_name('baking_tool.hda'))
        self.assertFalse(is_backup_file_name('bake_diffuse.exr'))
        self.assertFalse(is_backup_file_name('tool.hda'))
        self.assertFalse(is_backup_file_name('tool.hdanc'))

        # Full paths
        self.assertTrue(is_backup_path('backup/cop_soulremesher--Brushstrokes_Tex_Gen-1.0_bak1.hdanc'))
        self.assertTrue(is_backup_path('HDAs/backup/tool.hda'))
        self.assertTrue(is_backup_path('HDAs/_bak/tool.hda'))
        self.assertTrue(is_backup_path('HDAs/tool_bak1.hdanc'))
        self.assertTrue(is_backup_path('C:/Assets/HDAs/backup/something.hda'))
        self.assertFalse(is_backup_path('HDAs/cop_soulremesher--Brushstrokes_Tex_Gen-1.0.hdanc'))
        self.assertFalse(is_backup_path('Materials/Metal_Baked/albedo_baked.png'))

    def test_user_library_scan_skips_backups(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            lib_dir = Path(tmpdir)
            # Create valid HDA
            (lib_dir / 'MyTool.hda').write_text('hda_data')
            # Create backup folder with backups
            backup_dir = lib_dir / 'backup'
            backup_dir.mkdir()
            (backup_dir / 'MyTool_bak1.hda').write_text('bak1')
            (backup_dir / 'MyTool_bak2.hda').write_text('bak2')
            # Create _bak directory
            bak_dir = lib_dir / '_bak'
            bak_dir.mkdir()
            (bak_dir / 'MyTool_bak3.hda').write_text('bak3')
            # Create loose backup in root
            (lib_dir / 'MyTool_bak4.hda').write_text('bak4')
            # Create a baked texture (should NOT be ignored)
            (lib_dir / 'albedo_baked.png').write_text('png')

            provider = UserLibraryProvider('TestLib', str(lib_dir))
            entries = provider.scan()

            entry_files = [os.path.normpath(e.metadata.get('file', '')) for e in entries]
            entry_names = [e.name for e in entries]

            # Valid tool and baked texture must be present
            self.assertTrue(any('MyTool.hda' in f for f in entry_files), "MyTool.hda should be scanned")
            self.assertTrue(any('albedo_baked.png' in f for f in entry_files), "albedo_baked.png should be scanned")

            # No backup files must be present
            for f in entry_files:
                self.assertFalse(is_backup_path(f), f"Backup path found in scanned entries: {f}")

            self.assertEqual(len(entries), 2)

    def test_hda_registry_load_index_cleanses_backups(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            index_file = Path(tmpdir) / 'hda-libraries.json'
            polluted_data = {
                "library:HDAS": [
                    "backup/cop_soulremesher--Brushstrokes_Tex_Gen-1.0_bak1.hdanc",
                    "backup/cop_soulremesher--Brushstrokes_Tex_Gen-1.0_bak2.hdanc",
                    "HDAs/valid_tool.hda",
                    "_bak/old_tool.hda",
                    "HDAs/another_tool_bak1.hda"
                ]
            }
            import json
            index_file.write_text(json.dumps(polluted_data))

            with patch('soul_asset_browser.hda_registry._index_path', return_value=str(index_file)):
                loaded = hda_registry._load_index()

            self.assertEqual(loaded, {"library:HDAS": ["HDAs/valid_tool.hda"]})
            # Verify it was saved back cleaned
            saved = json.loads(index_file.read_text())
            self.assertEqual(saved, {"library:HDAS": ["HDAs/valid_tool.hda"]})

    def test_hda_registry_allowed(self):
        self.assertFalse(hda_registry._allowed('backup/tool_bak1.hda', {}, {}))
        self.assertFalse(hda_registry._allowed('_bak/tool.hda', {}, {}))
        self.assertFalse(hda_registry._allowed('tools/tool_bak1.hdanc', {}, {}))
        self.assertTrue(hda_registry._allowed('tools/tool.hdanc', {}, {}))

    def test_hda_assets_load_rejects_backup(self):
        with self.assertRaises(ValueError) as ctx:
            hda_assets.load('C:/Assets/HDAs/backup/tool_bak1.hda', None)
        self.assertIn('Cannot load backup asset file', str(ctx.exception))

    def test_find_subfolders_skips_backup_dirs(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            (root / 'Models').mkdir()
            (root / 'Textures').mkdir()
            (root / 'backup').mkdir()
            (root / 'Backups').mkdir()
            (root / '_bak').mkdir()

            subfolders = fs_utils.find_subfolders(str(root))
            self.assertEqual(subfolders, ['Models', 'Textures'])


if __name__ == '__main__':
    unittest.main()
