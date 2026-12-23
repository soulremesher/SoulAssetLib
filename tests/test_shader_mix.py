import sys
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "python3.11libs"))

import hou
from soul_pipeline import shader_mix
from soul_pipeline import material_networks


class TestShaderMixers(unittest.TestCase):
    def setUp(self):
        stage = hou.node("/stage")
        self.matlib = stage.createNode("materiallibrary", "test_mixers_harness")

    def tearDown(self):
        if self.matlib:
            self.matlib.destroy()

    def test_shadermix_normal_structure_and_dual_noise(self):
        subnet = shader_mix.build_shadermix_normal_subnet(self.matlib, "ShaderMixNormal_Test")
        self.assertIsNotNone(subnet)
        self.assertEqual(subnet.type().name(), "subnet")
        self.assertTrue(subnet.isMaterialFlagSet())

        # Required inputs
        input_names = subnet.inputNames()
        self.assertIn("shader1", input_names)
        self.assertIn("shader2", input_names)
        self.assertIn("disp1", input_names)
        self.assertIn("disp2", input_names)

        # Outputs
        output_names = subnet.outputNames()
        self.assertIn("surface", output_names)
        self.assertIn("displacement", output_names)
        self.assertIn("mask_out", output_names)

        # Dual Noise Parameters (Macro + Micro)
        parms = [p.name() for p in subnet.parms()]
        self.assertIn("noise_low_freq", parms)
        self.assertIn("noise_low_amount", parms)
        self.assertIn("noise_high_freq", parms)
        self.assertIn("noise_high_amount", parms)

        # Salt / Snow Layer enhancements & Karma XPU preview
        for expected in (
            "enable_creep", "creep_height", "creep_strength",
            "enable_crevice", "crevice_radius", "crevice_strength", "crevice_samples",
            "enable_exclude_mask", "exclude_mask_name",
            "top_layer_source", "layer_colorr", "layer_roughness",
            "layer_sss_weight", "layer_coat_weight", "layer_bump_strength", "layer_disp_amount",
        ):
            self.assertIn(expected, parms, f"Missing ShaderMixNormal parm: {expected}")
        self.assertEqual(subnet.node("pos_rest").parm("geomprop").evalAsString(), "rest")
        self.assertEqual(subnet.node("preview_unlit").type().name(), "mtlxopen_pbr_surface")
        self.assertIsNotNone(subnet.node("builtin_layer_surface"))
        self.assertIsNotNone(subnet.node("builtin_layer_disp"))

        # Check Network Boxes
        boxes = subnet.networkBoxes()
        self.assertEqual(len(boxes), 9)
        boxed = set()
        for b in boxes:
            boxed.update(b.nodes())
        unboxed = [c for c in subnet.children() if not isinstance(c, hou.NetworkBox) and c not in boxed]
        self.assertEqual(unboxed, [])

    def test_shadermix_edgewear_structure_and_curvature(self):
        subnet = shader_mix.build_shadermix_edgewear_subnet(self.matlib, "ShaderMixEdgeWear_Test")
        self.assertIsNotNone(subnet)
        self.assertEqual(subnet.type().name(), "subnet")
        self.assertTrue(subnet.isMaterialFlagSet())

        # Restricted Inputs: ONLY shader1 and disp1 (ignoring Houdini's built-in 'next' slot)
        input_names = [n for n in subnet.inputNames() if n != "next"]
        self.assertEqual(input_names, ["shader1", "disp1"])

        # Outputs & explicit suboutput node
        out_node = subnet.node("output")
        self.assertIsNotNone(out_node)
        self.assertEqual(out_node.type().name(), "suboutput")
        output_names = list(subnet.outputNames())
        self.assertEqual(output_names, ["surface", "displacement", "mask_out"])

        # Curvature & Adjusted / Diffuse Wear Parameters
        parms = [p.name() for p in subnet.parms()]
        self.assertIn("curvature_mode", parms)
        self.assertIn("wear_radius", parms)
        self.assertIn("wear_scale", parms)
        self.assertIn("wear_mode", parms)
        self.assertIn("wear_saturation", parms)
        self.assertIn("wear_brightness", parms)
        self.assertIn("wear_metalness_mode", parms)
        self.assertIn("wear_metalness_offset", parms)
        self.assertIn("wear_metalness", parms)
        self.assertIn("wear_roughness_mode", parms)
        self.assertIn("wear_roughness_offset", parms)
        self.assertIn("wear_roughness", parms)
        self.assertIn("diffuse_colorr", parms)
        self.assertIn("diffuse_unlit", parms)
        self.assertIn("diffuse_roughness", parms)
        self.assertNotIn("wear_preset", parms)
        self.assertNotIn("wear_source", parms)

        # Dual Noise Parameters
        self.assertIn("noise_low_freq", parms)
        self.assertIn("noise_high_freq", parms)

        # EdgeWear enhancements: curvature_source, dir_bias, displayColor, edge bump, rest space
        for expected in (
            "curvature_source", "curv_primvar_name",
            "enable_dir_bias", "dir_bias_vecx", "dir_bias_angle", "dir_bias_strength",
            "wear_use_color_primvar", "wear_color_primvar_name", "wear_edge_bump",
        ):
            self.assertIn(expected, parms, f"Missing ShaderMixEdgeWear parm: {expected}")
        self.assertEqual(subnet.node("pos_rest").parm("geomprop").evalAsString(), "rest")
        self.assertEqual(subnet.node("sp_mask_rgb").parm("geomprop").evalAsString(), "mask_rgb")
        self.assertIsNotNone(subnet.node("wear_edge_bump"))
        self.assertIsNotNone(subnet.node("wear_color_primvar"))

        # Upstream shader inspection (OpenPBR fallback & connected shader)
        fallback_col = (
            subnet.node("wear_basecolor_const").evalParm("value_color3r"),
            subnet.node("wear_basecolor_const").evalParm("value_color3g"),
            subnet.node("wear_basecolor_const").evalParm("value_color3b"),
        )
        self.assertAlmostEqual(fallback_col[0], 0.35, places=3)

        base_pbr = self.matlib.createNode("mtlxopen_pbr_surface", "base_pbr_test")
        base_pbr.parmTuple("base_color").set((0.8, 0.2, 0.1))
        base_pbr.parm("specular_roughness").set(0.65)
        base_pbr.parm("base_metalness").set(0.25)
        subnet.setInput(0, base_pbr, 0)

        self.assertAlmostEqual(subnet.node("wear_basecolor_const").evalParm("value_color3r"), 0.8, places=3)
        self.assertAlmostEqual(subnet.node("wear_rough_const").evalParm("value"), 0.65, places=3)
        self.assertAlmostEqual(subnet.node("wear_metal_const").evalParm("value"), 0.25, places=3)

        # Check Network Boxes
        boxes = subnet.networkBoxes()
        self.assertEqual(len(boxes), 7)
        boxed = set()
        for b in boxes:
            boxed.update(b.nodes())
        unboxed = [c for c in subnet.children() if not isinstance(c, hou.NetworkBox) and c not in boxed]
        self.assertEqual(unboxed, [])

    def test_preset_files_roundtrip(self):
        presets_dir = ROOT / "presets"

        # 1. Normal
        normal_json = presets_dir / "ShaderMixNormal.json"
        self.assertTrue(normal_json.exists())
        loaded_n = material_networks.load(normal_json, self.matlib)
        self.assertEqual(len(loaded_n), 1)
        self.assertEqual(len(loaded_n[0].networkBoxes()), 9)
        self.assertTrue(loaded_n[0].isMaterialFlagSet())

        # 2. EdgeWear
        edge_json = presets_dir / "ShaderMixEdgeWear.json"
        self.assertTrue(edge_json.exists())
        loaded_e = material_networks.load(edge_json, self.matlib)
        self.assertEqual(len(loaded_e), 1)
        self.assertEqual(len(loaded_e[0].networkBoxes()), 7)
        self.assertTrue(loaded_e[0].isMaterialFlagSet())


if __name__ == "__main__":
    unittest.main()
