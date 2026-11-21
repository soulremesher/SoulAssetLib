"""Tests for Explorer-style folder drill-down and subfolder save location."""
import os
from pathlib import Path
import tempfile
import types
import unittest

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'python3.11libs'))

from soul_asset_browser.libraries.base import AssetEntry
from soul_asset_browser.libraries.generic import GenericLibraryProvider
from soul_asset_browser import fs_utils


class FolderDrilldownTests(unittest.TestCase):
    def test_immediate_subfolders_returns_only_subfolders_no_dotdot(self):
        """Verify _immediate_subfolders returns only real child folders (e.g. clouds, overlays, paper) without '..'."""
        import ast
        panel_path = Path(__file__).resolve().parents[1] / 'python3.11libs/soul_asset_browser/main_panel.py'
        source = ast.parse(panel_path.read_text(encoding='utf-8'))
        method = next(n for cls in source.body if isinstance(cls, ast.ClassDef)
                      for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == '_immediate_subfolders')
        def under(path, root):
            return path == root or path.startswith(root + __import__('os').sep)
        namespace = {
            '__package__': 'soul_asset_browser',
            'os': __import__('os'),
            '_path_under': under,
            'AssetEntry': AssetEntry,
            '_folder_in_library_view': lambda lib, p, name: True,
        }
        exec(compile(ast.Module(body=[method], type_ignores=[]), '<subfolders>', 'exec'), namespace)
        fn = namespace['_immediate_subfolders']

        with tempfile.TemporaryDirectory() as tmp_dir:
            lib_root = Path(tmp_dir) / 'AssetLib'
            textures_dir = lib_root / 'Textures'
            (textures_dir / 'clouds').mkdir(parents=True)
            (textures_dir / 'overlays').mkdir(parents=True)
            (textures_dir / 'paper').mkdir(parents=True)

            provider = GenericLibraryProvider('AssetLib', str(lib_root))

            panel = types.SimpleNamespace(
                _provider_for_path=lambda path: provider,
                _session_folder_override=None,
                _session_restored=False,
                _folder_asset_count={},
                _is_lib_root=lambda p: os.path.normcase(os.path.normpath(p)) == os.path.normcase(os.path.normpath(str(lib_root))),
            )

            subfolders = fn(panel, str(textures_dir))

            names = [sf.name for sf in subfolders]
            self.assertEqual(names, ['clouds', 'overlays', 'paper'])
            self.assertNotIn('..', names)
            self.assertTrue(all(sf.asset_type == 'folder' for sf in subfolders))

    def test_browse_mode_defaults_to_true(self):
        """Verify _browse_mode is enabled by default in main_panel."""
        import ast
        panel_path = Path(__file__).resolve().parents[1] / 'python3.11libs/soul_asset_browser/main_panel.py'
        source = panel_path.read_text(encoding='utf-8')
        self.assertIn('self._browse_mode: bool = True', source)

    def test_fs_utils_find_subfolders(self):
        """Verify finding nested subfolders for download location."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            lib_root = Path(tmp_dir) / 'AssetLib'
            (lib_root / 'Textures' / 'Pavement').mkdir(parents=True)
            (lib_root / 'Textures' / 'Ground').mkdir(parents=True)
            (lib_root / 'Models' / 'Furniture').mkdir(parents=True)
            (lib_root / 'HDRIs' / 'Outdoor').mkdir(parents=True)

            subfolders = fs_utils.find_subfolders(str(lib_root))
            self.assertIn('HDRIs', subfolders)
            self.assertIn('HDRIs/Outdoor', subfolders)
            self.assertIn('Models', subfolders)
            self.assertIn('Models/Furniture', subfolders)
            self.assertIn('Textures', subfolders)
            self.assertIn('Textures/Ground', subfolders)
            self.assertIn('Textures/Pavement', subfolders)

    def test_subfolder_provider_lookup_and_isolation(self):
        """Verify _provider_for_path and immediate item isolation on nested subfolders."""
        from PySide6 import QtWidgets
        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        import soul_asset_browser.main_panel as mp
        panel = mp.AssetBrowserPanel()
        content = panel._content
        try:
            with tempfile.TemporaryDirectory() as tmp_dir:
                lib_root = os.path.join(tmp_dir, 'MyLib')
                sub1 = os.path.join(lib_root, 'Sub1')
                nested = os.path.join(sub1, 'Nested')
                sub2 = os.path.join(lib_root, 'Sub2')
                os.makedirs(nested, exist_ok=True)
                os.makedirs(sub2, exist_ok=True)

                content._user_libs = [{'path': lib_root, 'label': 'MyLib'}]
                content._rebuild_provider_index()

                prov_root = content._provider_for_path(lib_root)
                self.assertIsNotNone(prov_root)
                prov_sub1 = content._provider_for_path(sub1)
                self.assertIsNotNone(prov_sub1)
                prov_nested = content._provider_for_path(nested)
                self.assertIsNotNone(prov_nested)

                # Asset entries
                e_root = AssetEntry('asset_root', 'model', lib_root, library=prov_root)
                e_sub1 = AssetEntry('asset_sub1', 'model', sub1, library=prov_sub1)
                e_nested = AssetEntry('asset_nested', 'model', nested, library=prov_nested)
                content._all_entries = [e_root, e_sub1, e_nested]
                content._nav_entries = content._all_entries

                # Root: only sub1 and sub2 immediate subfolders, only asset_root immediate asset
                subfolders_root = [s.name for s in content._immediate_subfolders(lib_root)]
                self.assertIn('Sub1', subfolders_root)
                self.assertIn('Sub2', subfolders_root)
                self.assertNotIn('Nested', subfolders_root)
                assets_root = [a.name for a in content._immediate_assets(lib_root)]
                self.assertEqual(assets_root, ['asset_root'])

                # Sub1: only Nested immediate subfolder, only asset_sub1 immediate asset
                subfolders_sub1 = [s.name for s in content._immediate_subfolders(sub1)]
                self.assertEqual(subfolders_sub1, ['Nested'])
                assets_sub1 = [a.name for a in content._immediate_assets(sub1)]
                self.assertEqual(assets_sub1, ['asset_sub1'])

                # Nested: no subfolders, only asset_nested
                subfolders_nested = [s.name for s in content._immediate_subfolders(nested)]
                self.assertEqual(len(subfolders_nested), 0)
                assets_nested = [a.name for a in content._immediate_assets(nested)]
                self.assertEqual(assets_nested, ['asset_nested'])
        finally:
            panel.cleanup_workers()


if __name__ == '__main__':
    unittest.main()
