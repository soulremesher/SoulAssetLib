"""UI tests for Project Variables and File Link Manager dialog."""
import os
from pathlib import Path
import sys
import unittest

if sys.platform.startswith('win'):
    try:
        os.add_dll_directory(r'D:\Houdini 22.0.459\bin')
    except Exception:
        pass
    sys.path.insert(0, r'D:\Houdini 22.0.459\python313\lib\site-packages-forced')

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'python3.11libs'))

try:
    from PySide6.QtWidgets import QApplication
except ImportError:
    try:
        from PySide2.QtWidgets import QApplication
    except ImportError:
        QApplication = None

from soul_tools import project_vars
from soul_tools.project_vars import ProjectVariable, SceneFileReference


class ProjectVarsUITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if QApplication is not None:
            cls.app = QApplication.instance() or QApplication(sys.argv)
        else:
            cls.app = None

    def setUp(self):
        project_vars._IN_MEMORY_VARS.clear()

    def test_variable_edit_dialog(self):
        if self.app is None:
            self.skipTest("Qt not available in environment")

        from soul_tools.project_vars_ui import VariableEditDialog

        # Test creating new variable dialog
        dlg = VariableEditDialog()
        dlg.name_edit.setText('TEST_VAR')
        dlg.val_edit.setText('/workspace/test_dir')
        dlg.desc_edit.setText('Unit test variable')
        dlg._on_save()

        vars_list = project_vars.get_project_variables()
        names = [v.name for v in vars_list]
        self.assertIn('TEST_VAR', names)

        # Test editing existing variable
        var = next(v for v in vars_list if v.name == 'TEST_VAR')
        dlg_edit = VariableEditDialog(var=var)
        dlg_edit.val_edit.setText('/workspace/updated_dir')
        dlg_edit._on_save()

        updated_vars = project_vars.get_project_variables()
        updated_var = next(v for v in updated_vars if v.name == 'TEST_VAR')
        self.assertEqual(updated_var.value, '/workspace/updated_dir')

    def test_project_vars_dialog_instantiation_and_filtering(self):
        if self.app is None:
            self.skipTest("Qt not available in environment")

        from soul_tools.project_vars_ui import ProjectVarsDialog

        # Pre-seed variables
        project_vars.set_project_variable('ASSETS', 'D:/Show/Assets')
        project_vars.set_project_variable('CACHE', 'D:/Show/Cache')

        dlg = ProjectVarsDialog()
        self.assertEqual(dlg.tabs.count(), 2)

        # Inject fake scene references into dlg._all_file_refs
        dlg._all_file_refs = [
            SceneFileReference(
                node_path='/stage/char1/ref',
                node_type='reference',
                parm_name='filepath1',
                raw_path='D:/Show/Assets/Characters/Hero.usd',
                expanded_path='D:/Show/Assets/Characters/Hero.usd',
                is_absolute=True,
                exists=False,
                suggested_replacement='$ASSETS/Characters/Hero.usd',
                suggested_var='ASSETS',
                context='stage',
            ),
            SceneFileReference(
                node_path='/obj/geo1/file1',
                node_type='file',
                parm_name='file',
                raw_path='$JOB/models/chair.bgeo.sc',
                expanded_path='D:/Show/models/chair.bgeo.sc',
                is_absolute=False,
                exists=True,
                suggested_replacement=None,
                suggested_var=None,
                context='obj',
            ),
            SceneFileReference(
                node_path='/mat/wood/tex1',
                node_type='texture',
                parm_name='map',
                raw_path='D:/Show/Cache/wood.rat',
                expanded_path='D:/Show/Cache/wood.rat',
                is_absolute=True,
                exists=False,
                suggested_replacement='$CACHE/wood.rat',
                suggested_var='CACHE',
                context='mat',
            )
        ]

        # Filter: absolute paths only (default)
        dlg.chk_abs_only.setChecked(True)
        dlg._apply_table_filters()
        self.assertEqual(dlg.links_table.rowCount(), 2)

        # Filter: context = Solaris
        dlg.combo_context.setCurrentText('Solaris (/stage)')
        dlg._apply_table_filters()
        self.assertEqual(dlg.links_table.rowCount(), 1)
        self.assertEqual(dlg.links_table.item(0, 0).text(), '/stage/char1/ref')

        # Filter: all contexts + query 'wood'
        dlg.combo_context.setCurrentText('All Contexts')
        dlg.search_edit.setText('wood')
        dlg._apply_table_filters()
        self.assertEqual(dlg.links_table.rowCount(), 1)
        self.assertEqual(dlg.links_table.item(0, 0).text(), '/mat/wood/tex1')

        dlg.close()


if __name__ == '__main__':
    unittest.main()
