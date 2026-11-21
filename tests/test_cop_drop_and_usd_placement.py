import ast
import os
from pathlib import Path
import shutil
import tempfile
import types
import unittest

import hou
from soul_asset_browser import fs_utils, usd_baker
from soul_asset_browser.asset_loader import AssetLoader
from soul_asset_browser.libraries.base import AssetEntry


class TestCopDropAndUsdPlacement(unittest.TestCase):
    def setUp(self):
        hou.hipFile.clear(suppress_save_prompt=True)
        self.temp_dir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)
        hou.hipFile.clear(suppress_save_prompt=True)

    def test_usd_cache_path_next_to_asset(self):
        """USD cache files must be placed directly in root, not in usd/<safe_stem> subfolders."""
        root = os.path.join(self.temp_dir, "models")
        os.makedirs(root, exist_ok=True)
        fbx_path = os.path.join(root, "my_asset.fbx")

        # Check cache_path_for
        usd_path = usd_baker.cache_path_for(fbx_path)
        expected_usd = os.path.join(root, "my_asset.usd").replace('\\', '/')
        self.assertEqual(usd_path, expected_usd)
        self.assertNotIn('/usd/', usd_path)

        # Check find_model_cache when usd file is next to the fbx
        with open(os.path.join(root, "my_asset.usd"), "w") as f:
            f.write("#usda 1.0\n")

        found = usd_baker.find_model_cache(fbx_path)
        self.assertEqual(found, expected_usd)

    def test_usd_cache_path_backward_compatibility(self):
        """find_model_cache should still find legacy caches in usd/<stem>/ subfolder."""
        root = os.path.join(self.temp_dir, "legacy_models")
        legacy_dir = os.path.join(root, "usd", "old_asset")
        os.makedirs(legacy_dir, exist_ok=True)
        fbx_path = os.path.join(root, "old_asset.fbx")
        legacy_usd = os.path.join(legacy_dir, "old_asset.usd").replace('\\', '/')
        with open(legacy_usd, "w") as f:
            f.write("#usda 1.0\n")

        found = usd_baker.find_model_cache(fbx_path)
        self.assertEqual(found, legacy_usd)

    def test_usd_layer_file_filtering(self):
        """Ancillary USD component layers must be detected by is_usd_layer_file."""
        self.assertTrue(fs_utils.is_usd_layer_file("chair_geo.usdc"))
        self.assertTrue(fs_utils.is_usd_layer_file("chair_payload.usdc"))
        self.assertTrue(fs_utils.is_usd_layer_file("chair_mtl.usdc"))
        self.assertTrue(fs_utils.is_usd_layer_file("chair_extra.usdc"))
        self.assertTrue(fs_utils.is_usd_layer_file("geo.usdc"))
        self.assertTrue(fs_utils.is_usd_layer_file("payload.usdc"))
        self.assertTrue(fs_utils.is_usd_layer_file("mtl.usdc"))
        self.assertTrue(fs_utils.is_usd_layer_file("chair_geo.usd"))

        self.assertFalse(fs_utils.is_usd_layer_file("chair.usd"))
        self.assertFalse(fs_utils.is_usd_layer_file("chair.usdc"))
        self.assertFalse(fs_utils.is_usd_layer_file("chair.fbx"))
        self.assertFalse(fs_utils.is_usd_layer_file("chair_diffuse.png"))

    def test_drop_image_into_cop2net(self):
        """Dropping an image into a COP2 network creates or configures a file node."""
        img_root = hou.node('/img')
        cop2 = img_root.createNode('img', 'test_cop2')
        loader = AssetLoader()

        test_img = os.path.join(self.temp_dir, "test_texture.png")
        with open(test_img, "wb") as f:
            f.write(b"\x89PNG\r\n\x1a\n")

        # 1. Drop into empty cop2 network
        created_node = loader._load_image_to_cop(cop2, None, test_img, use_absolute=True)
        self.assertIsNotNone(created_node)
        self.assertEqual(created_node.type().name(), 'file')
        self.assertTrue(created_node.parm('filename1') is not None)
        self.assertEqual(created_node.parm('filename1').evalAsString(), test_img)
        self.assertEqual(created_node.parm('singleimage').evalAsInt(), 1)

        # 2. Drop onto existing file node
        test_img2 = os.path.join(self.temp_dir, "test_texture2.png")
        with open(test_img2, "wb") as f:
            f.write(b"\x89PNG\r\n\x1a\n")

        updated_node = loader._load_image_to_cop(cop2, None, test_img2, target_node=created_node, use_absolute=True)
        self.assertEqual(updated_node, created_node)
        self.assertEqual(created_node.parm('filename1').evalAsString(), test_img2)

    def test_drop_image_into_copnet(self):
        """Dropping an image into a Copernicus copnet creates or configures a file node."""
        img_root = hou.node('/img')
        cop = img_root.createNode('copnet', 'test_copnet')
        loader = AssetLoader()

        test_img = os.path.join(self.temp_dir, "test_copernicus.png")
        with open(test_img, "wb") as f:
            f.write(b"\x89PNG\r\n\x1a\n")

        # Drop into empty copnet
        created_node = loader._load_image_to_cop(cop, None, test_img, use_absolute=True)
        self.assertIsNotNone(created_node)
        self.assertEqual(created_node.type().name(), 'file')
        self.assertTrue(created_node.parm('filename') is not None)
        self.assertEqual(created_node.parm('filename').evalAsString(), test_img)
        if created_node.parm('aovs') is not None:
            self.assertEqual(created_node.parm('aovs').evalAsInt(), 1)
            self.assertEqual(created_node.parm('aov1').evalAsString(), 'C')
            self.assertIn('C', created_node.outputNames())

        # Dropping a new image onto an existing file node without AOVs also adds C AOV
        blank_node = cop.createNode('file', 'blank_file')
        if blank_node.parm('aovs') is not None:
            self.assertEqual(blank_node.parm('aovs').evalAsInt(), 0)
            loader._load_image_to_cop(cop, None, test_img, target_node=blank_node, use_absolute=True)
            self.assertEqual(blank_node.parm('aovs').evalAsInt(), 1)
            self.assertEqual(blank_node.parm('aov1').evalAsString(), 'C')
            self.assertIn('C', blank_node.outputNames())

    def test_usd_folder_visibility(self):
        """USD folders should be returned in immediate subfolders."""
        panel_path = Path(__file__).resolve().parents[1] / 'python3.11libs/soul_asset_browser/main_panel.py'
        source = ast.parse(panel_path.read_text(encoding='utf-8'))
        method = next(n for cls in source.body if isinstance(cls, ast.ClassDef)
                      for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == '_immediate_subfolders')

        def under(path, root):
            return path == root or path.startswith(root + os.sep)

        namespace = {
            '__package__': 'soul_asset_browser',
            'os': os,
            '_path_under': under,
            'AssetEntry': AssetEntry,
            '_folder_in_library_view': lambda lib, p, name: True,
        }
        exec(compile(ast.Module(body=[method], type_ignores=[]), '<subfolders>', 'exec'), namespace)
        fn = namespace['_immediate_subfolders']

        lib_dir = os.path.join(self.temp_dir, "library")
        usd_sub = os.path.join(lib_dir, "usd")
        other_sub = os.path.join(lib_dir, "textures")
        os.makedirs(usd_sub, exist_ok=True)
        os.makedirs(other_sub, exist_ok=True)

        class DummyLib:
            path = lib_dir
            name = "TestLib"

        panel = types.SimpleNamespace(
            _provider_for_path=lambda path: DummyLib(),
            _session_folder_override=None,
            _session_restored=False,
            _folder_asset_count={},
            _is_lib_root=lambda p: False,
        )

        subfolders = fn(panel, lib_dir)
        folder_names = [f.name for f in subfolders]
        self.assertIn("usd", folder_names)
        self.assertIn("textures", folder_names)


if __name__ == '__main__':
    unittest.main()
