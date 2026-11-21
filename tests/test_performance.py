import ast
import json
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'python3.11libs'))
from soul_asset_browser.scan_session import scan_scope, read_json
from soul_asset_browser.libraries.readers import kb3d_cargo, kb3d_cargo_bridge, kb3d_cargo_houdini
from soul_asset_browser.renderers.base import MaterialBuilder


class PerformanceTests(unittest.TestCase):
    def test_non_blender_import_never_walks_library_for_listing_refresh(self):
        path = Path(__file__).resolve().parents[1] / 'python3.11libs/soul_asset_browser/main_panel.py'
        source = ast.parse(path.read_text(encoding='utf-8'))
        method = next(n for cls in source.body if isinstance(cls, ast.ClassDef)
                      for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == '_queue_blend_listing_refresh')
        namespace = {}
        exec(compile(ast.Module(body=[method], type_ignores=[]), '<production refresh>', 'exec'), namespace)
        class UnreadableListing:
            def __iter__(self):
                raise AssertionError('HDRI import must not traverse the library')
        panel = types.SimpleNamespace(_all_entries=UnreadableListing())
        namespace[method.name](panel, [types.SimpleNamespace(metadata={'file':'studio.exr'})])

    def test_metadata_is_shared_within_scan_and_fresh_on_next_scan(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as folder:
            file = Path(folder) / 'info.json'
            file.write_text('{"type":2}')
            @scan_scope
            def scan():
                first = read_json(file)
                second = read_json(str(file))
                self.assertIs(first, second)
                return first['type']
            self.assertEqual(scan(), 2)
            file.write_text('{"type":0}')
            self.assertEqual(scan(), 0)

    def test_vendor_detection_does_not_stat_unrelated_texture_files(self):
        for reader in (kb3d_cargo, kb3d_cargo_bridge, kb3d_cargo_houdini):
            with patch('os.path.isdir', side_effect=AssertionError('Unnecessary directory probe')):
                self.assertFalse(reader.sniff('unused', ['a.exr'] * 10000, []))

    def test_cargo_version_layout_still_detected(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as folder:
            root = Path(folder)
            (root / 'version' / 'primaries').mkdir(parents=True)
            (root / 'version' / 'geometries').mkdir()
            self.assertTrue(kb3d_cargo.sniff(str(root), ['thumbnail.jpg'], ['version']))

    def test_hdri_update_suspension_restores_user_mode_on_failure(self):
        modes = []
        hou = types.SimpleNamespace(updateModeSetting=lambda: 'auto', setUpdateMode=modes.append,
                                    updateMode=types.SimpleNamespace(Manual='manual'))
        @MaterialBuilder.suspend_viewport_updates
        def failed_import():
            self.assertEqual(modes, ['manual'])
            raise ValueError('node creation failed')
        with patch.dict(sys.modules, {'hou':hou}):
            with self.assertRaises(ValueError): failed_import()
        self.assertEqual(modes, ['manual', 'auto'])

    def test_scan_exception_does_not_leak_metadata_cache(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as folder:
            file = Path(folder) / 'info.json'
            file.write_text('{"type":2}')
            @scan_scope
            def failed_scan():
                read_json(file)
                raise RuntimeError('cancel')
            with self.assertRaises(RuntimeError): failed_scan()
            file.write_text('{"type":0}')
            self.assertEqual(read_json(file)['type'], 0)

    def test_no_jelib_leftovers_in_codebase_or_hdas(self):
        import re
        root = Path(__file__).resolve().parents[1]
        pattern = re.compile(
            r'\b(je_atlas_splitter|je_karma_preview|je_octane_preview|je_octane_usd_preview'
            r'|je_redshift_preview|je_redshift_usd_preview|je_asset_browser|JE_ASSET_BROWSER'
            r'|jelib|Studio and Destroy)\b',
            re.IGNORECASE,
        )
        for p in (root / 'python3.11libs').rglob('*.py'):
            txt = p.read_text(encoding='utf-8', errors='ignore')
            self.assertIsNone(pattern.search(txt), f'Leftover JE reference in {p.relative_to(root)}')
        for hda in (root / 'otls').glob('*.hda'):
            data = hda.read_bytes()
            self.assertNotIn(b'je_atlas_splitter', data)
            self.assertNotIn(b'je_karma_preview', data)
            self.assertNotIn(b'je_octane_preview', data)
            self.assertNotIn(b'je_redshift_preview', data)

    def test_compiled_glob_matcher_and_backup_fast_path(self):
        from soul_asset_browser.libraries.user import _matches_any, _BUILTIN_IGNORE_GLOBS
        from soul_path_utils import is_backup_file_name, is_backup_dir_name

        self.assertFalse(_matches_any('Brick_Wall_4K_BaseColor.jpg', _BUILTIN_IGNORE_GLOBS))
        self.assertTrue(_matches_any('desktop.ini', _BUILTIN_IGNORE_GLOBS))
        self.assertTrue(_matches_any('~$temp_doc.hip', _BUILTIN_IGNORE_GLOBS))
        self.assertTrue(_matches_any('asset (conflicted copy).fbx', _BUILTIN_IGNORE_GLOBS))

        self.assertFalse(is_backup_file_name('Brick_Wall_4K_BaseColor.jpg'))
        self.assertTrue(is_backup_file_name('tool_bak1.hdanc'))
        self.assertTrue(is_backup_file_name('scene.hip.bak'))
        self.assertFalse(is_backup_dir_name('models'))
        self.assertTrue(is_backup_dir_name('backup'))

