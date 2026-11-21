"""Tests for Project Variables and File Link Manager."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'python3.11libs'))

try:
    import PySide6
except ImportError:
    hbin = Path(sys.executable).parent.parent / 'bin'
    if hasattr(os, 'add_dll_directory') and hbin.is_dir():
        os.add_dll_directory(str(hbin))
    forced = Path(sys.executable).parent / 'lib' / 'site-packages-forced'
    if forced.is_dir():
        sys.path.insert(0, str(forced))
    try:
        import PySide6
    except ImportError:
        pass

from soul_tools import project_vars
from soul_tools.project_vars import ProjectVariable


class ProjectVarsTests(unittest.TestCase):
    def setUp(self):
        # Reset in-memory vars
        project_vars._IN_MEMORY_VARS.clear()

    def test_is_raw_path_absolute(self):
        self.assertTrue(project_vars.is_raw_path_absolute('D:/Projects/Assets/model.usd'))
        self.assertTrue(project_vars.is_raw_path_absolute(r'C:\renders\shot01.exr'))
        self.assertTrue(project_vars.is_raw_path_absolute(r'\\server\share\file.bgeo.sc'))
        self.assertTrue(project_vars.is_raw_path_absolute('//nas/share/asset.abc'))
        self.assertTrue(project_vars.is_raw_path_absolute('/mnt/storage/show/plate.exr'))

        # Variable-based and relative paths should NOT be absolute
        self.assertFalse(project_vars.is_raw_path_absolute('$JOB/assets/model.usd'))
        self.assertFalse(project_vars.is_raw_path_absolute('$HIP/geo/sim.bgeo.sc'))
        self.assertFalse(project_vars.is_raw_path_absolute('$ASSETS/props/crate.usd'))
        self.assertFalse(project_vars.is_raw_path_absolute('models/chair.obj'))
        self.assertFalse(project_vars.is_raw_path_absolute('../textures/wood.png'))
        self.assertFalse(project_vars.is_raw_path_absolute('op:/obj/geo1/OUT'))
        self.assertFalse(project_vars.is_raw_path_absolute('`chs("../file")`'))

    def test_set_and_get_project_variables(self):
        var = project_vars.set_project_variable('MY_ASSETS', 'D:/Studio/Assets', description='Main Asset Vault')
        self.assertEqual(var.name, 'MY_ASSETS')
        self.assertEqual(var.value, 'D:/Studio/Assets')

        # Test with leading $
        var2 = project_vars.set_project_variable('$CACHE', 'D:/Studio/Caches')
        self.assertEqual(var2.name, 'CACHE')

        vars_list = project_vars.get_project_variables()
        names = [v.name for v in vars_list]
        self.assertIn('MY_ASSETS', names)
        self.assertIn('CACHE', names)

        # Test remove
        self.assertTrue(project_vars.remove_project_variable('MY_ASSETS'))
        vars_after = project_vars.get_project_variables()
        self.assertNotIn('MY_ASSETS', [v.name for v in vars_after])

    def test_suggest_variable_for_path_longest_prefix(self):
        variables = [
            ProjectVariable(name='JOB', value='D:/Projects/2026/ClientA'),
            ProjectVariable(name='ASSETS', value='D:/Projects/2026/ClientA/Assets'),
            ProjectVariable(name='TEXTURES', value='D:/Projects/2026/ClientA/Assets/Textures'),
            ProjectVariable(name='CACHE', value='D:/Projects/2026/ClientA/GeoCache'),
        ]

        # 1. Matches $TEXTURES (longest prefix)
        res1 = project_vars.suggest_variable_for_path(
            'D:/Projects/2026/ClientA/Assets/Textures/Rock_Albedo.<UDIM>.png',
            variables=variables
        )
        self.assertIsNotNone(res1)
        var_name, remainder, suggested = res1
        self.assertEqual(var_name, 'TEXTURES')
        self.assertEqual(remainder, 'Rock_Albedo.<UDIM>.png')
        self.assertEqual(suggested, '$TEXTURES/Rock_Albedo.<UDIM>.png')

        # 2. Matches $ASSETS
        res2 = project_vars.suggest_variable_for_path(
            'D:/Projects/2026/ClientA/Assets/Props/Crate.usd',
            variables=variables
        )
        self.assertIsNotNone(res2)
        self.assertEqual(res2[0], 'ASSETS')
        self.assertEqual(res2[1], 'Props/Crate.usd')
        self.assertEqual(res2[2], '$ASSETS/Props/Crate.usd')

        # 3. Matches $CACHE with $F token
        res3 = project_vars.suggest_variable_for_path(
            r'D:\Projects\2026\ClientA\GeoCache\water_sim.$F4.bgeo.sc',
            variables=variables
        )
        self.assertIsNotNone(res3)
        self.assertEqual(res3[0], 'CACHE')
        self.assertEqual(res3[2], '$CACHE/water_sim.$F4.bgeo.sc')

        # 4. Matches $JOB fallback for un-categorized project path
        res4 = project_vars.suggest_variable_for_path(
            'D:/Projects/2026/ClientA/Scripts/setup.py',
            variables=variables
        )
        self.assertIsNotNone(res4)
        self.assertEqual(res4[0], 'JOB')
        self.assertEqual(res4[2], '$JOB/Scripts/setup.py')

        # 5. Non-matching path returns None
        res5 = project_vars.suggest_variable_for_path(
            'E:/OtherProject/model.usd',
            variables=variables
        )
        self.assertIsNone(res5)

    def test_replace_path_prefix(self):
        # Exact prefix replacement
        res = project_vars.replace_path_prefix(
            raw='D:/Projects/ClientA/Assets/Characters/hero.usd',
            old_prefix='D:/Projects/ClientA/Assets',
            new_prefix='$ASSETS'
        )
        self.assertEqual(res, '$ASSETS/Characters/hero.usd')

        # Works with Windows backslashes
        res_win = project_vars.replace_path_prefix(
            raw=r'D:\Projects\ClientA\Assets\Characters\hero.usd',
            old_prefix='D:/Projects/ClientA/Assets',
            new_prefix='$ASSETS'
        )
        self.assertEqual(res_win, '$ASSETS/Characters/hero.usd')

        # Token preservation ($F4 and <UDIM>)
        res_tokens = project_vars.replace_path_prefix(
            raw='D:/Projects/ClientA/Cache/smoke.$F4.<UDIM>.bgeo.sc',
            old_prefix='D:/Projects/ClientA/Cache',
            new_prefix='$CACHE'
        )
        self.assertEqual(res_tokens, '$CACHE/smoke.$F4.<UDIM>.bgeo.sc')

    def test_save_and_load_file(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            json_file = os.path.join(tmp_dir, 'project_vars.json')
            project_vars.set_project_variable('MY_PROJ', '/workspace/show_a', description='Test')
            
            # Save manually to json_file
            import json
            with open(json_file, 'w', encoding='utf-8') as f:
                json.dump({'MY_PROJ': {'value': '/workspace/show_a', 'description': 'Test'}}, f)

            # Clear and reload
            project_vars._IN_MEMORY_VARS.clear()
            loaded = project_vars.load_project_variables_from_file(json_file)
            self.assertIn('MY_PROJ', loaded)
            self.assertEqual(loaded['MY_PROJ']['value'], '/workspace/show_a')


    def test_parse_env_file_and_custom_vars(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            env_file = os.path.join(tmp_dir, 'houdini.env')
            with open(env_file, 'w', encoding='utf-8') as f:
                f.write('# Custom project variables\n')
                f.write('CUSTOM_VAR_X = "F:/Assets/NES"\n')
                f.write('CUSTOM_VAR_Y = D:/Work/Monsters\n')
                f.write('export CUSTOM_PROJ = /shows/show_x\n')

            parsed = project_vars.parse_env_file(env_file)
            self.assertEqual(parsed.get('CUSTOM_VAR_X'), 'F:/Assets/NES')
            self.assertEqual(parsed.get('CUSTOM_VAR_Y'), 'D:/Work/Monsters')
            self.assertEqual(parsed.get('CUSTOM_PROJ'), '/shows/show_x')

            # Test register_custom_env_file & get_project_variables inclusion
            project_vars.register_custom_env_file(env_file)
            all_vars = project_vars.get_project_variables()
            var_map = {v.name: v.value for v in all_vars}
            self.assertIn('CUSTOM_VAR_X', var_map)
            self.assertEqual(var_map['CUSTOM_VAR_X'], 'F:/Assets/NES')
            self.assertIn('CUSTOM_VAR_Y', var_map)
            self.assertEqual(var_map['CUSTOM_VAR_Y'], 'D:/Work/Monsters')
            self.assertIn('CUSTOM_PROJ', var_map)
            self.assertEqual(var_map['CUSTOM_PROJ'], '/shows/show_x')


    def test_is_houdini_default_or_system(self):
        # Default Houdini built-ins and environment noise should be filtered out
        self.assertTrue(project_vars.is_houdini_default_or_system('HIP'))
        self.assertTrue(project_vars.is_houdini_default_or_system('JOB'))
        self.assertTrue(project_vars.is_houdini_default_or_system('OCIO'))
        self.assertTrue(project_vars.is_houdini_default_or_system('HFS'))
        self.assertTrue(project_vars.is_houdini_default_or_system('HH'))
        self.assertTrue(project_vars.is_houdini_default_or_system('HB'))
        self.assertTrue(project_vars.is_houdini_default_or_system('HT'))
        self.assertTrue(project_vars.is_houdini_default_or_system('HHP'))
        self.assertTrue(project_vars.is_houdini_default_or_system('FEND'))
        self.assertTrue(project_vars.is_houdini_default_or_system('HOUDINI_PATH'))
        self.assertTrue(project_vars.is_houdini_default_or_system('HOUDINI_USER_PREF_DIR'))
        self.assertTrue(project_vars.is_houdini_default_or_system('HOUDINI_DSO_PATH'))
        self.assertTrue(project_vars.is_houdini_default_or_system('HIPNAME'))
        self.assertTrue(project_vars.is_houdini_default_or_system('HIPFILE'))
        self.assertTrue(project_vars.is_houdini_default_or_system('ACTIVETAKE'))
        self.assertTrue(project_vars.is_houdini_default_or_system('WEDGE'))
        self.assertTrue(project_vars.is_houdini_default_or_system('FPS'))
        self.assertTrue(project_vars.is_houdini_default_or_system('WINDIR'))
        self.assertTrue(project_vars.is_houdini_default_or_system('TEMP'))
        self.assertTrue(project_vars.is_houdini_default_or_system('APPDATA'))
        self.assertTrue(project_vars.is_houdini_default_or_system('SOUL_ASSET_BROWSER'))
        self.assertTrue(project_vars.is_houdini_default_or_system('SOULASSETLIB_ASSETS'))

        # Custom pipeline and user variables should NOT be filtered out
        self.assertFalse(project_vars.is_houdini_default_or_system('MON'))
        self.assertFalse(project_vars.is_houdini_default_or_system('NES'))
        self.assertFalse(project_vars.is_houdini_default_or_system('ASSETS'))
        self.assertFalse(project_vars.is_houdini_default_or_system('PROJ'))
        self.assertFalse(project_vars.is_houdini_default_or_system('CACHE'))
        self.assertFalse(project_vars.is_houdini_default_or_system('MY_SHOW'))

    def test_remove_variable_from_env_file(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            env_file = os.path.join(tmp_dir, '.env')
            with open(env_file, 'w', encoding='utf-8') as f:
                f.write('VAR_A = "path_a"\n')
                f.write('export VAR_B=path_b\n')
                f.write('VAR_C = path_c\n')

            # Delete VAR_B
            deleted = project_vars.remove_variable_from_env_file(env_file, 'VAR_B')
            self.assertTrue(deleted)

            parsed = project_vars.parse_env_file(env_file)
            self.assertIn('VAR_A', parsed)
            self.assertNotIn('VAR_B', parsed)
            self.assertIn('VAR_C', parsed)

    def test_asset_loader_path_env_vars_excludes_soul_asset_browser(self):
        import types
        if 'hou' not in sys.modules:
            sys.modules['hou'] = types.ModuleType('hou')
        from soul_asset_browser import asset_loader
        self.assertNotIn('SOUL_ASSET_BROWSER', asset_loader._PATH_ENV_VARS)
        self.assertNotIn('SOULASSETLIB_ASSETS', asset_loader._PATH_ENV_VARS)

    def test_no_default_variables_and_user_configured_library_variable(self):
        # 1. By default, the clean-slate template defines no library variables
        pkg_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        template_file = os.path.join(pkg_root, 'user_libraries.template.json')
        with open(template_file, 'r', encoding='utf-8') as f:
            template_data = json.load(f)
        self.assertEqual(len(template_data.get('libraries', [])), 0, "SoulAssetLib template must not have any default library variables")

        # 2. When user configures a variable for a library, it appears with scope 'library'
        mock_user_libs = [
            {
                "name": "CustomLibrary",
                "path": "D:/Studio/Assets",
                "variable": "STUDIO_ASSETS",
                "use_relative_paths": True,
            }
        ]
        import types
        panel_mock = types.SimpleNamespace(_user_libs=mock_user_libs)
        session_mock = types.SimpleNamespace(soul_asset_browser_panel=panel_mock)
        with unittest.mock.patch.object(project_vars, 'hou', types.SimpleNamespace(session=session_mock, getenv=lambda k: None)):
            configured = project_vars.get_library_variables()
            self.assertEqual(len(configured), 1)
            self.assertEqual(configured[0].name, 'STUDIO_ASSETS')
            self.assertEqual(configured[0].scope, 'library')

    def test_current_version_packages_discovery(self):
        import json
        with tempfile.TemporaryDirectory() as tmp_pref:
            pkg_dir = os.path.join(tmp_pref, 'packages')
            os.makedirs(pkg_dir)

            # Package with list of dicts
            with open(os.path.join(pkg_dir, 'pipeline_assets.json'), 'w', encoding='utf-8') as f:
                json.dump({
                    "env": [
                        {"NES": "F:/Assets/NES"},
                        {"HOUDINI_PATH": "&"}  # Built-in should be filtered
                    ]
                }, f)

            # Package with dict containing value object
            with open(os.path.join(pkg_dir, 'monsters.json'), 'w', encoding='utf-8') as f:
                json.dump({
                    "env": {
                        "MON": {"value": "D:/Work/Monsters"}
                    }
                }, f)

            with unittest.mock.patch('soul_tools.project_vars.get_current_houdini_user_pref_dir', return_value=tmp_pref):
                found_pkgs = project_vars.find_package_env_vars()
                self.assertIn('NES', found_pkgs)
                self.assertEqual(found_pkgs['NES'][0], 'F:/Assets/NES')
                self.assertEqual(found_pkgs['NES'][1], 'pipeline_assets.json')

                self.assertIn('MON', found_pkgs)
                self.assertEqual(found_pkgs['MON'][0], 'D:/Work/Monsters')
                self.assertEqual(found_pkgs['MON'][1], 'monsters.json')

                # HOUDINI_PATH must be excluded
                self.assertNotIn('HOUDINI_PATH', found_pkgs)

                # Verify inclusion in get_project_variables
                all_vars = project_vars.get_project_variables()
                nes_entry = next((v for v in all_vars if v.name == 'NES'), None)
                self.assertIsNotNone(nes_entry)
                self.assertEqual(nes_entry.scope, 'package')
                self.assertEqual(nes_entry.description, 'From pipeline_assets.json')

    def test_current_version_houdini_env_discovery(self):
        with tempfile.TemporaryDirectory() as tmp_pref:
            env_file = os.path.join(tmp_pref, 'houdini.env')
            with open(env_file, 'w', encoding='utf-8') as f:
                f.write('STUDIO_ROOT = "F:/StudioVault" # Studio assets anchor\n')
                f.write('PROJECT_NAME = "MyShow"\n')

            with unittest.mock.patch('soul_tools.project_vars.get_current_houdini_user_pref_dir', return_value=tmp_pref):
                env_files = project_vars.find_env_files()
                self.assertIn(os.path.normpath(env_file), [os.path.normpath(f) for f in env_files])

                all_vars = project_vars.get_project_variables()
                studio_var = next((v for v in all_vars if v.name == 'STUDIO_ROOT'), None)
                self.assertIsNotNone(studio_var)
                self.assertEqual(studio_var.value, 'F:/StudioVault')
                self.assertEqual(studio_var.scope, 'env_file')
                self.assertEqual(studio_var.description, 'From houdini.env')


if __name__ == '__main__':
    unittest.main()
