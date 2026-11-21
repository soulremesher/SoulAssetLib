import os
import sys
from pathlib import Path
import tempfile
import types
import unittest
from unittest.mock import MagicMock, patch

pkg_root = Path(__file__).resolve().parents[1]
python_libs = pkg_root / 'python3.11libs'
if str(python_libs) not in sys.path:
    sys.path.insert(0, str(python_libs))

hbin = Path(sys.executable).parent.parent / 'bin'
if hasattr(os, 'add_dll_directory') and hbin.is_dir():
    try:
        os.add_dll_directory(str(hbin))
    except Exception:
        pass
forced = Path(sys.executable).parent / 'lib' / 'site-packages-forced'
if forced.is_dir():
    sys.path.insert(0, str(forced))
try:
    import PySide6
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication(sys.argv[:1])
except ImportError:
    pass

# Ensure hou exists if running standalone
if 'hou' not in sys.modules or not hasattr(sys.modules['hou'], 'ui'):
    mock_hou = types.SimpleNamespace(
        ui=types.SimpleNamespace(
            displayMessage=MagicMock(return_value=0),
            setStatusMessage=MagicMock(),
        ),
        objNodeTypeCategory=MagicMock(return_value=MagicMock(name=lambda: 'Object')),
        sopNodeTypeCategory=MagicMock(return_value=MagicMock(name=lambda: 'Sop')),
        lopNodeTypeCategory=MagicMock(return_value=MagicMock(name=lambda: 'Lop')),
        vopNodeTypeCategory=MagicMock(return_value=MagicMock(name=lambda: 'Vop')),
        severityType=types.SimpleNamespace(Message=0, Warning=1, Error=2),
        undos=types.SimpleNamespace(group=MagicMock()),
        node=MagicMock(return_value=MagicMock()),
        selectedNodes=MagicMock(return_value=[]),
        isUIAvailable=MagicMock(return_value=True),
        session=types.SimpleNamespace(),
        getenv=MagicMock(return_value=''),
        putenv=MagicMock(),
    )
    sys.modules['hou'] = mock_hou

from soul_asset_browser.libraries.user import UserLibraryProvider, _sequence_signature, _collapse_numbered_families
from soul_asset_browser.asset_loader import AssetLoader, AssetEntry, _safe_node_name
from soul_pipeline import revisions


class NumberedVdbAndContextTests(unittest.TestCase):

    def test_safe_node_name_handles_leading_digits(self):
        self.assertEqual(_safe_node_name('1001'), '_1001')
        self.assertEqual(_safe_node_name('1'), '_1')
        self.assertEqual(_safe_node_name('2001_cloud'), '_2001_cloud')
        self.assertEqual(_safe_node_name('cloud_1001'), 'cloud_1001')
        self.assertEqual(_safe_node_name('Smoke Volume'), 'Smoke_Volume')

    def test_numbered_model_files_without_base_not_collapsed_into_sequence(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            vdb_dir = os.path.join(tmp_dir, '1')
            os.makedirs(vdb_dir, exist_ok=True)
            files = ['1001.vdb', '1002.vdb', '1003.vdb', '1004.vdb']
            for f in files:
                with open(os.path.join(vdb_dir, f), 'w') as fh:
                    fh.write('vdb-data')

            lib = UserLibraryProvider(name='TestLib', root=tmp_dir)
            entries = lib.scan()
            model_entries = [e for e in entries if e.asset_type == 'model']
            self.assertEqual(len(model_entries), 4)
            names = sorted([e.name for e in model_entries])
            self.assertEqual(names, ['1001', '1002', '1003', '1004'])
            # Verify each file path
            for e in model_entries:
                self.assertTrue(e.metadata['file'].endswith(f"{e.name}.vdb"))
                self.assertFalse(e.metadata.get('is_sequence', False))

    def test_model_sequence_with_base_still_collapsed(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            vdb_dir = os.path.join(tmp_dir, 'seq')
            os.makedirs(vdb_dir, exist_ok=True)
            files = ['smoke_1001.vdb', 'smoke_1002.vdb', 'smoke_1003.vdb']
            for f in files:
                with open(os.path.join(vdb_dir, f), 'w') as fh:
                    fh.write('vdb-data')

            lib = UserLibraryProvider(name='TestLib', root=tmp_dir)
            entries = lib.scan()
            model_entries = [e for e in entries if e.asset_type == 'model']
            self.assertEqual(len(model_entries), 1)
            e = model_entries[0]
            self.assertEqual(e.name, 'smoke')
            self.assertTrue(e.metadata.get('is_sequence', False))
            self.assertEqual(e.metadata.get('pad'), 4)
            self.assertTrue(e.metadata['file'].endswith('smoke_$F4.vdb'))

    def test_vdb_dropped_in_obj_shows_warning_and_returns_without_console_error(self):
        loader = AssetLoader()
        entry = AssetEntry(
            name='1001',
            asset_type='model',
            folder_path='C:/Assets/VDBs',
            metadata={'file': 'C:/Assets/VDBs/1001.vdb', 'format': 'vdb'}
        )

        mock_hou = sys.modules['hou']
        if not hasattr(mock_hou, 'ui'):
            mock_hou.ui = MagicMock()
        mock_hou.ui.displayMessage = MagicMock()
        if not hasattr(mock_hou, 'objNodeTypeCategory'):
            mock_hou.objNodeTypeCategory = MagicMock(return_value=MagicMock(name=lambda: 'Object'))
        if not hasattr(mock_hou, 'sopNodeTypeCategory'):
            mock_hou.sopNodeTypeCategory = MagicMock(return_value=MagicMock(name=lambda: 'Sop'))
        if not hasattr(mock_hou, 'lopNodeTypeCategory'):
            mock_hou.lopNodeTypeCategory = MagicMock(return_value=MagicMock(name=lambda: 'Lop'))
        if not hasattr(mock_hou, 'severityType'):
            mock_hou.severityType = types.SimpleNamespace(Message=0, Warning=1, Error=2)

        # Mock net_pwd as /obj (Obj category)
        mock_obj_pwd = MagicMock()
        mock_obj_pwd.childTypeCategory.return_value = mock_hou.objNodeTypeCategory()

        with patch('soul_asset_browser.asset_loader._network_editor_pwd', return_value=mock_obj_pwd):
            loader.load(entry, 'Karma', False)

        mock_hou.ui.displayMessage.assert_called_once()
        args, kwargs = mock_hou.ui.displayMessage.call_args
        self.assertIn("cannot be placed directly into /obj", args[0])
        self.assertEqual(kwargs.get('title'), 'Context Mismatch')

    def test_revisions_stored_in_backup_dir_without_soulassetlib_revisions(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            asset_file = Path(tmp_dir) / 'wood.json'
            asset_file.write_text('{"nodes": [], "schema_version": 1, "revision": 1}', encoding='utf-8')

            h_dir = revisions.history_dir(asset_file)
            self.assertEqual(h_dir.parent.name, 'backup')
            self.assertFalse((Path(tmp_dir) / '.soulassetlib-revisions').exists())

    def test_vdb_import_only_creates_single_file_node_without_extra_nodes_or_materials(self):
        loader = AssetLoader()
        entry = AssetEntry(
            name='1001',
            asset_type='model',
            folder_path='C:/Assets/VDBs',
            metadata={'file': 'C:/Assets/VDBs/1001.vdb', 'format': 'vdb'}
        )

        mock_hou = sys.modules['hou']
        if not hasattr(mock_hou, 'sopNodeTypeCategory'):
            mock_hou.sopNodeTypeCategory = MagicMock(return_value=MagicMock(name=lambda: 'Sop'))

        mock_parent = MagicMock()
        mock_parent.children.return_value = []
        mock_parent.childTypeCategory.return_value = mock_hou.sopNodeTypeCategory()

        mock_file_node = MagicMock()
        mock_file_parm = MagicMock()
        mock_file_node.parm.return_value = mock_file_parm
        mock_parent.createNode.return_value = mock_file_node

        with patch('soul_asset_browser.asset_loader._network_editor_pwd', return_value=mock_parent):
            res = loader._load_model(entry, 'Karma', False, parent_override=mock_parent)

        # Only one node created: the file node
        mock_parent.createNode.assert_called_once_with('file', '_1001')
        mock_file_parm.set.assert_called_once_with('C:/Assets/VDBs/1001.vdb')
        mock_file_node.setDisplayFlag.assert_called_once_with(True)
        mock_file_node.setRenderFlag.assert_called_once_with(True)
        self.assertEqual(res, mock_file_node)


if __name__ == '__main__':
    unittest.main()
