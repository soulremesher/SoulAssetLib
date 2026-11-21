"""Tests for LibraryFolderPickerDialog and variable path resolution."""
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import MagicMock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'python3.11libs'))

try:
    import PySide6
    from PySide6.QtWidgets import QApplication
except ImportError:
    hbin = Path(sys.executable).parent.parent / 'bin'
    if hasattr(os, 'add_dll_directory') and hbin.is_dir():
        os.add_dll_directory(str(hbin))
    forced = Path(sys.executable).parent / 'lib' / 'site-packages-forced'
    if forced.is_dir():
        sys.path.insert(0, str(forced))
    import PySide6
    from PySide6.QtWidgets import QApplication

app = QApplication.instance() or QApplication(sys.argv[:1])

if 'hou' not in sys.modules:
    mock_hou = types.SimpleNamespace(
        ui=MagicMock(),
        paneTabType=types.SimpleNamespace(Parm=1),
        severityType=types.SimpleNamespace(Message=1, Warning=2, Error=3),
        applicationVersionString=lambda: '20.5',
        pwd=lambda: None,
        selectedNodes=lambda: [],
        undos=types.SimpleNamespace(group=lambda _: unittest.mock.MagicMock()),
        text=types.SimpleNamespace(expandString=lambda s: s),
        isUIAvailable=lambda: False,
        getenv=lambda k: None,
        putenv=lambda k, v: None,
        unsetenv=lambda k: None,
        hscript=lambda cmd: ('', ''),
        session=types.SimpleNamespace(),
    )
    sys.modules['hou'] = mock_hou

from soul_asset_browser.library_folder_dialog import (
    relativize_path_to_library_var,
    expand_library_var_path,
    LibraryFolderPickerDialog,
)


class LibraryFolderDialogTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.lib_root = os.path.join(self.tmp.name, 'MyAssetLib').replace('\\', '/')
        os.makedirs(os.path.join(self.lib_root, 'Materials', 'Presets'), exist_ok=True)
        os.makedirs(os.path.join(self.lib_root, 'Models'), exist_ok=True)

        self.user_libs = [
            {
                'name': 'MyAssetLib',
                'path': '$SAL',
                'variable': 'SAL',
                'use_relative_paths': True,
                'read_only': False,
            }
        ]

        # Patch machine_config to resolve SAL
        from soul_asset_browser import machine_config
        self._orig_load = machine_config.load
        machine_config.load = lambda: {
            'library_variable_roots': {'SAL': self.lib_root}
        }

    def tearDown(self):
        from soul_asset_browser import machine_config
        machine_config.load = self._orig_load
        self.tmp.cleanup()

    def test_relativize_path_to_library_var_root(self):
        var_path = relativize_path_to_library_var(self.lib_root, self.user_libs)
        self.assertEqual(var_path, '$SAL')

    def test_relativize_path_to_library_var_subfolder(self):
        sub = os.path.join(self.lib_root, 'Materials')
        var_path = relativize_path_to_library_var(sub, self.user_libs)
        self.assertEqual(var_path, '$SAL/Materials')

    def test_relativize_path_to_library_var_nested(self):
        nested = os.path.join(self.lib_root, 'Materials', 'Presets')
        var_path = relativize_path_to_library_var(nested, self.user_libs)
        self.assertEqual(var_path, '$SAL/Materials/Presets')

    def test_expand_library_var_path(self):
        expanded = expand_library_var_path('$SAL/Materials', self.user_libs)
        expected = os.path.normpath(os.path.join(self.lib_root, 'Materials')).replace('\\', '/')
        self.assertEqual(expanded.lower(), expected.lower())

    def test_dialog_population_and_selection(self):
        dlg = LibraryFolderPickerDialog(
            user_libs=self.user_libs,
            current_path='$SAL/Materials',
            title='Test Select',
        )
        self.assertEqual(dlg.selected_variable_path(), '$SAL/Materials')
        expected_abs = os.path.normpath(os.path.join(self.lib_root, 'Materials')).replace('\\', '/')
        self.assertEqual(dlg.selected_absolute_path().lower(), expected_abs.lower())

    def test_relativize_path_without_user_libs_arg(self):
        sub = os.path.join(self.lib_root, 'Materials', 'Wood_diff.jpg')
        # Call without user_libs argument
        var_path = relativize_path_to_library_var(sub)
        self.assertEqual(var_path, '$SAL/Materials/Wood_diff.jpg')

    def test_relativize_texture_map_path(self):
        tex = os.path.join(self.lib_root, 'Textures', 'Metal_01_rough_4k.png')
        var_path = relativize_path_to_library_var(tex, self.user_libs)
        self.assertEqual(var_path, '$SAL/Textures/Metal_01_rough_4k.png')

    def test_dialog_new_folder(self):
        dlg = LibraryFolderPickerDialog(
            user_libs=self.user_libs,
            current_path='$SAL',
            title='Test New Folder',
        )
        # Mock QInputDialog to return 'Shaders'
        from PySide6.QtWidgets import QInputDialog
        with unittest.mock.patch.object(QInputDialog, 'getText', return_value=('Shaders', True)):
            dlg._on_new_folder()

        self.assertEqual(dlg.selected_variable_path(), '$SAL/Shaders')
        self.assertTrue(os.path.isdir(os.path.join(self.lib_root, 'Shaders')))


if __name__ == '__main__':
    unittest.main()
