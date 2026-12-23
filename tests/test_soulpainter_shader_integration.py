import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "python3.11libs"))

import hou
from soul_pipeline import material_networks, universal_shaders


class TestSoulPainterShaderIntegration(unittest.TestCase):
    def setUp(self):
        self.obj = hou.node("/obj").createNode("geo", "test_sp_integration_geo")
        self.stage = hou.node("/stage")
        self.sopimport = None
        self.matlib = None
        self.assign = None

    def tearDown(self):
        for n in (self.assign, self.matlib, self.sopimport, self.obj):
            if n is not None:
                try:
                    n.destroy()
                except Exception:
                    pass

    def test_sop_attributes_to_solaris_chained_presets(self):
        # 1. Build canonical SoulPainter SOP chain
        toy = self.obj.createNode("testgeometry_rubbertoy", "toy")
        prep = self.obj.createNode("SP_GeoPrep", "sp_geoprep")
        prep.setInput(0, toy)
        zones = self.obj.createNode("SP_GeoZones", "sp_geozones")
        zones.setInput(0, prep)
        paint = self.obj.createNode("SP_Paint", "sp_paint")
        paint.setInput(0, zones)
        paint.cook(force=True)
        self.assertEqual(paint.errors(), (), f"SP_Paint cook errors: {paint.errors()}")

        # 2. Import into Solaris via sopimport and verify USD primvars
        self.sopimport = self.stage.createNode("sopimport", "si_sp_test")
        self.sopimport.parm("soppath").set(paint.path())
        self.sopimport.cook(force=True)
        usd_stage = self.sopimport.stage()

        mesh_prim = None
        for prim in usd_stage.Traverse():
            if prim.GetTypeName() == "Mesh":
                mesh_prim = prim
                break
        self.assertIsNotNone(mesh_prim, "Expected a USD Mesh prim from sopimport")

        usd_primvars = {
            a.GetName()[len("primvars:"):]
            for a in mesh_prim.GetAttributes()
            if a.GetName().startswith("primvars:") and not a.GetName().endswith(":indices")
        }
        for req in ("displayColor", "rest", "st", "tangentfield", "mask_rgb"):
            self.assertIn(req, usd_primvars, f"Missing USD primvar '{req}', found: {sorted(usd_primvars)}")

        # 3. Load all 5 exported presets into materiallibrary
        self.matlib = self.stage.createNode("materiallibrary", "ml_sp_integration")
        self.matlib.setInput(0, self.sopimport)

        tri = universal_shaders.load_universal_shader_preset("karma_hex_triplanar", self.matlib)[0]
        hx = universal_shaders.load_universal_shader_preset("karma_hex", self.matlib)[0]
        mtlx = universal_shaders.load_universal_shader_preset("mtlx_image", self.matlib)[0]
        presets_dir = ROOT / "presets"
        ew = material_networks.load(presets_dir / "ShaderMixEdgeWear.json", self.matlib)[0]
        snow = material_networks.load(presets_dir / "ShaderMixNormal.json", self.matlib)[0]

        for node in (tri, hx, mtlx, ew, snow):
            self.assertIsNotNone(node)
            self.assertTrue(node.isMaterialFlagSet(), f"{node.name()} missing material flag")

        # 4. Verify primvar defaults match actual USD primvars on the imported mesh
        for shader in (tri, hx, mtlx):
            self.assertIn(shader.evalParm("color_primvar_name"), usd_primvars)
            self.assertIn(shader.evalParm("rotation_primvar_name"), usd_primvars)
            self.assertEqual(shader.node("sp_mask_rgb").parm("geomprop").evalAsString(), "mask_rgb")
            self.assertIn("mask_rgb", usd_primvars)
            self.assertEqual(shader.parmTuple("base_color").eval(), (1.0, 1.0, 1.0))

        self.assertEqual(ew.node("pos_rest").parm("geomprop").evalAsString(), "rest")
        self.assertEqual(ew.node("sp_mask_rgb").parm("geomprop").evalAsString(), "mask_rgb")
        self.assertIn(ew.evalParm("wear_color_primvar_name"), usd_primvars)
        self.assertEqual(snow.node("pos_rest").parm("geomprop").evalAsString(), "rest")

        # 5. Chain: UniversalShaderKarmaHexTriplanar -> ShaderMixEdgeWear -> ShaderMixNormal (Snow/Salt built-in layer)
        tri.parm("use_color_primvar").set(1)
        tri.parm("use_rotation_primvar").set(1)
        tri.parm("use_sp_mask_ao").set(1)
        tri.parm("use_curvature_effect").set(1)

        ew.setInput(0, tri, 0)
        ew.parm("curvature_source").set(1)  # SP_Paint mask_rgb.b
        ew.parm("noise_space").set(1)       # Rest space
        ew.parm("wear_use_color_primvar").set(1)

        snow.setInput(0, ew, 0)
        snow.parm("top_layer_source").set(1)  # Built-in Snow / Salt layer
        snow.parm("enable_creep").set(1)
        snow.parm("enable_crevice").set(1)
        snow.parm("noise_space").set(1)

        self.matlib.cook(force=True)
        self.assertEqual(self.matlib.errors(), (), f"materiallibrary errors: {self.matlib.errors()}")

        self.assign = self.stage.createNode("assignmaterial", "assign_sp_test")
        self.assign.setInput(0, self.matlib)
        self.assign.parm("primpattern1").set(str(mesh_prim.GetPath()))
        self.assign.parm("matspecpath1").set(f"/materials/{snow.name()}")
        self.assign.cook(force=True)
        self.assertEqual(self.assign.errors(), (), f"assignmaterial errors: {self.assign.errors()}")


if __name__ == "__main__":
    unittest.main()
