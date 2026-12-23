import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "python3.11libs"))

import hou
from soul_pipeline import shader_mix, specialized_shaders


class TestSpecializedShaders(unittest.TestCase):
    def setUp(self):
        stage = hou.node("/stage")
        self.matlib = stage.createNode("materiallibrary", "test_specialized_harness")

    def tearDown(self):
        if self.matlib is not None:
            self.matlib.destroy()

    def _assert_all_boxed(self, subnet):
        boxes = subnet.networkBoxes()
        self.assertGreaterEqual(len(boxes), 5)
        boxed = set()
        for b in boxes:
            boxed.update(b.nodes())
        unboxed = [n for n in subnet.children() if not isinstance(n, hou.NetworkBox) and n not in boxed]
        self.assertEqual(unboxed, [], f"Unboxed nodes in {subnet.name()}: {[n.name() for n in unboxed]}")

    def test_foliage_shader_structure_and_roundtrip(self):
        subnet = specialized_shaders.build_foliage_shader_subnet(self.matlib, "ShaderFoliage_Test")
        self.assertIsNotNone(subnet)
        self.assertTrue(subnet.isMaterialFlagSet())
        self._assert_all_boxed(subnet)

        self.assertEqual(subnet.evalParm("thin_walled"), 1)
        self.assertEqual(subnet.node("sp_mask_rgb").parm("geomprop").evalAsString(), "mask_rgb")
        self.assertEqual(subnet.node("normal_map").parm("karma_mikkt").eval(), 1)
        self.assertEqual(subnet.node("basecolor_tex").parm("filecolorspace").eval().casefold(), "srgb_tx")
        self.assertEqual(subnet.node("opacity_tex").parm("filecolorspace").eval().casefold(), "raw")
        self.assertIsNotNone(subnet.node("var_hsv_adjust"))
        self.assertIsNotNone(subnet.node("autumn_mix"))
        self.assertIsNotNone(subnet.node("trans_color_switch"))
        self.assertIsNotNone(subnet.node("opacity_cutout_ss"))

        loaded = specialized_shaders.load_specialized_shader_preset("foliage", self.matlib)
        self.assertEqual(len(loaded), 1)
        self.assertTrue(loaded[0].isMaterialFlagSet())
        self._assert_all_boxed(loaded[0])

        self.matlib.cook(force=True)
        self.assertEqual(self.matlib.errors(), (), f"materiallibrary errors: {self.matlib.errors()}")

    def test_universal_light_shader_structure_and_roundtrip(self):
        subnet = specialized_shaders.build_universal_light_shader_subnet(
            self.matlib, "ShaderUniversalLight_Test"
        )
        self.assertIsNotNone(subnet)
        self.assertTrue(subnet.isMaterialFlagSet())
        self._assert_all_boxed(subnet)

        self.assertIsNotNone(subnet.node("color_blackbody"))
        self.assertIsNotNone(subnet.node("time_sec"))
        self.assertEqual(subnet.node("pos_rest").parm("geomprop").evalAsString(), "rest")
        self.assertEqual(subnet.node("light_type_switch").type().name(), "mtlxswitch")

        # All 8 light types selectable (0..7)
        lt_parm = subnet.parm("light_type")
        self.assertEqual(len(lt_parm.parmTemplate().menuItems()), 8)
        for mode in range(8):
            lt_parm.set(mode)
            self.assertEqual(subnet.evalParm("light_type"), mode)

        for expected in (
            "enable_animation", "anim_speed", "flicker_amount", "min_brightness",
            "duty_cycle", "time_offset", "per_instance_phase", "fps",
            "enable_core_glow", "core_strength", "core_power", "edge_fade",
            "grid_enable", "grid_sharpness", "enable_grime", "grime_amount",
            "use_mask_texture", "use_color_primvar", "use_intensity_primvar",
        ):
            self.assertIsNotNone(subnet.parm(expected), f"Missing parm: {expected}")

        loaded = specialized_shaders.load_specialized_shader_preset("universal_light", self.matlib)
        self.assertEqual(len(loaded), 1)
        self.assertTrue(loaded[0].isMaterialFlagSet())
        self._assert_all_boxed(loaded[0])

        # Exercise active switches and cook
        loaded[0].parm("light_type").set(2)  # Faulty Fluorescent
        loaded[0].parm("enable_grime").set(1)
        loaded[0].parm("grid_enable").set(1)
        self.matlib.cook(force=True)
        self.assertEqual(self.matlib.errors(), (), f"materiallibrary errors: {self.matlib.errors()}")

    def test_builtin_registry_includes_specialized_shaders(self):
        rows = shader_mix.list_builtin_presets()
        by_name = {r["name"]: r for r in rows}
        for name in ("ShaderFoliage", "ShaderUniversalLight"):
            self.assertIn(name, by_name)
            self.assertTrue(by_name[name]["exists"], f"Preset missing or invalid: {by_name[name]}")
            self.assertEqual(by_name[name]["category"], "specialized_shader")


if __name__ == "__main__":
    unittest.main()
