import base64
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "python3.11libs"))

import hou
from soul_pipeline import material_networks, shader_mix, universal_shaders


class TestUniversalShaderPresets(unittest.TestCase):
    def setUp(self):
        stage = hou.node("/stage")
        self.matlib = stage.createNode("materiallibrary", "test_universal_presets_harness")

    def tearDown(self):
        if self.matlib is not None:
            self.matlib.destroy()

    def test_preset_files_exist_and_match_schema(self):
        presets_root = ROOT / "presets"
        expected_files = [
            ("UniversalShaderKarmaHex", "UniversalShaderKarmaHex.json", "UniversalShaderKarmaHex.cpio"),
            (
                "UniversalShaderKarmaHexTriplanar",
                "UniversalShaderKarmaHexTriplanar.json",
                "UniversalShaderKarmaHexTriplanar.cpio",
            ),
            ("UniversalShaderMtlxImage", "UniversalShaderMtlxImage.json", "UniversalShaderMtlxImage.cpio"),
        ]
        for node_name, json_name, cpio_name in expected_files:
            json_path = presets_root / json_name
            cpio_path = presets_root / cpio_name
            self.assertTrue(json_path.is_file(), f"Missing preset JSON: {json_path}")
            self.assertTrue(cpio_path.is_file(), f"Missing preset CPIO: {cpio_path}")
            self.assertGreater(cpio_path.stat().st_size, 0)

            data = json.loads(json_path.read_text(encoding="utf-8"))
            self.assertEqual(data.get("schema_version"), 3)
            self.assertEqual(data.get("soul_format"), material_networks.FORMAT)
            self.assertEqual(data.get("mode"), "flat")
            self.assertEqual(data.get("source_parent_category"), "Vop")
            self.assertEqual(data.get("source_parent_type"), "materiallibrary")
            self.assertTrue(data.get("root_material_flag"))
            self.assertEqual(data.get("renderer"), "karma")
            self.assertEqual(data.get("nodes"), [{"name": node_name, "type": "subnet"}])

            payload = base64.b64decode(data["payload_base64"], validate=True)
            self.assertEqual(hashlib.sha256(payload).hexdigest(), data["payload_sha256"])

    def test_registry_discovery_and_lookup(self):
        discovered = universal_shaders.list_universal_shader_presets()
        self.assertEqual(len(discovered), 3)
        for row in discovered:
            self.assertTrue(row["exists"], f"Preset not found or invalid: {row}")

        # Look up by key, texture node type, and preset name
        self.assertEqual(
            universal_shaders.get_universal_shader_preset("karma_hex")["tex_node_type"],
            "kma_hextiled_texture",
        )
        self.assertEqual(
            universal_shaders.get_universal_shader_preset("kma_hextiled_triplanar")["name"],
            "UniversalShaderKarmaHexTriplanar",
        )
        self.assertEqual(
            universal_shaders.get_universal_shader_preset("UniversalShaderMtlxImage")["tex_node_type"],
            "mtlximage",
        )

        # Built-in preset listing includes both ShaderMix and Universal Shader presets
        builtin = shader_mix.list_builtin_presets()
        names = {r["name"] for r in builtin}
        self.assertTrue(
            {
                "ShaderMixNormal",
                "ShaderMixEdgeWear",
                "UniversalShaderKarmaHex",
                "UniversalShaderKarmaHexTriplanar",
                "UniversalShaderMtlxImage",
            }.issubset(names)
        )
        for r in builtin:
            self.assertTrue(r["exists"], f"Built-in preset missing: {r}")

    def _assert_all_nodes_boxed(self, subnet):
        boxes = subnet.networkBoxes()
        self.assertGreaterEqual(len(boxes), 13)
        boxed = set()
        for box in boxes:
            boxed.update(box.nodes())
        unboxed = [
            n for n in subnet.children() if n not in boxed and not isinstance(n, hou.NetworkBox)
        ]
        self.assertEqual(unboxed, [], f"Found unboxed nodes: {[n.name() for n in unboxed]}")

    def test_roundtrip_karma_hex_preset(self):
        loaded = universal_shaders.load_universal_shader_preset("karma_hex", self.matlib)
        self.assertEqual(len(loaded), 1)
        subnet = loaded[0]
        self.assertEqual(subnet.type().name(), "subnet")
        self.assertTrue(subnet.isMaterialFlagSet())
        self.assertIsNotNone(subnet.node("mtlxopen_pbr_surface"))
        self._assert_all_nodes_boxed(subnet)

        box_names = {b.name() for b in subnet.networkBoxes()}
        self.assertIn("netbox_hextile", box_names)

        for ch in ("basecolor", "roughness", "metalness", "normal", "opacity", "displacement", "ao"):
            node = subnet.node(ch)
            self.assertIsNotNone(node, f"Missing texture node: {ch}")
            self.assertEqual(node.type().name(), "kma_hextiled_texture")

        self.assertEqual(subnet.node("basecolor").parm("sourceColorSpace").eval(), "sRGB")
        self.assertEqual(subnet.node("roughness").parm("sourceColorSpace").eval(), "raw")
        self.assertEqual(subnet.node("normal").parm("sourceColorSpace").eval(), "raw")
        self.assertEqual(subnet.node("normal").parm("signature").eval(), "normals")

        # Hex-tiled computes normal internally via height (no mtlxnormalmap)
        self.assertIsNone(subnet.node("normal_map"))
        self.assertIsNotNone(subnet.parm("normal_height"))
        self.assertIsNotNone(subnet.parm("hextile_size"))
        self.assertEqual(subnet.evalParm("rotation_primvar_name"), "tangentfield")
        self.assertEqual(subnet.parmTuple("base_color").eval(), (1.0, 1.0, 1.0))
        self.assertIsNotNone(subnet.node("ao_tex_switch"))
        self.assertIn(subnet.node("ao_tex_switch").input(1).name(), ("ao", "ao_float"))

    def test_roundtrip_karma_hex_triplanar_preset(self):
        loaded = universal_shaders.load_universal_shader_preset("kma_hextiled_triplanar", self.matlib)
        self.assertEqual(len(loaded), 1)
        subnet = loaded[0]
        self.assertEqual(subnet.type().name(), "subnet")
        self.assertTrue(subnet.isMaterialFlagSet())
        self.assertIsNotNone(subnet.node("mtlxopen_pbr_surface"))
        self._assert_all_nodes_boxed(subnet)

        box_names = {b.name() for b in subnet.networkBoxes()}
        self.assertIn("netbox_triplanar", box_names)

        for ch in ("basecolor", "roughness", "metalness", "normal", "opacity", "displacement", "ao"):
            node = subnet.node(ch)
            self.assertIsNotNone(node, f"Missing texture node: {ch}")
            self.assertEqual(node.type().name(), "kma_hextiled_triplanar")

        self.assertEqual(subnet.node("basecolor").parm("sourceColorSpace").eval(), "sRGB")
        self.assertEqual(subnet.node("roughness").parm("sourceColorSpace").eval(), "raw")
        self.assertEqual(subnet.node("normal").parm("sourceColorSpace").eval(), "raw")
        self.assertEqual(subnet.node("normal").parm("signature").eval(), "normals")

        self.assertIsNotNone(subnet.parm("triplanar_blend"))
        self.assertIsNotNone(subnet.node("rest_position"))
        self.assertIsNotNone(subnet.node("rest_normal"))
        self.assertIsNone(subnet.node("normal_map"))
        self.assertIsNotNone(subnet.parm("normal_height"))
        self.assertEqual(subnet.evalParm("rotation_primvar_name"), "tangentfield")
        self.assertEqual(subnet.parmTuple("base_color").eval(), (1.0, 1.0, 1.0))
        self.assertIsNotNone(subnet.node("ao_tex_switch"))
        self.assertIn(subnet.node("ao_tex_switch").input(1).name(), ("ao", "ao_float"))

    def test_roundtrip_mtlx_image_preset_and_mikkt_normal_branch(self):
        loaded = universal_shaders.load_universal_shader_preset("mtlximage", self.matlib)
        self.assertEqual(len(loaded), 1)
        subnet = loaded[0]
        self.assertEqual(subnet.type().name(), "subnet")
        self.assertTrue(subnet.isMaterialFlagSet())
        self.assertIsNotNone(subnet.node("mtlxopen_pbr_surface"))
        self._assert_all_nodes_boxed(subnet)

        box_names = {b.name() for b in subnet.networkBoxes()}
        self.assertIn("netbox_uv", box_names)

        for ch in ("basecolor", "roughness", "metalness", "normal", "opacity", "displacement", "ao"):
            node = subnet.node(ch)
            self.assertIsNotNone(node, f"Missing texture node: {ch}")
            self.assertEqual(node.type().name(), "mtlximage")

        # Color vs scalar signatures and colorspaces
        self.assertEqual(subnet.node("basecolor").parm("signature").eval(), "color3")
        for scalar_ch in ("roughness", "metalness", "opacity", "displacement", "ao"):
            s_node = subnet.node(scalar_ch)
            self.assertEqual(s_node.parm("signature").eval(), "default")
            self.assertEqual(s_node.parm("filecolorspace").eval().casefold(), "raw")

        # Normal map branch: vector3 + raw colorspace -> mtlxnormalmap with MikkT preset ON
        normal_tex = subnet.node("normal")
        self.assertEqual(normal_tex.parm("signature").eval(), "vector3")
        self.assertEqual(normal_tex.parm("filecolorspace").eval().casefold(), "raw")

        normal_map = subnet.node("normal_map")
        self.assertIsNotNone(normal_map)
        self.assertTrue(normal_map.type().name().startswith("mtlxnormalmap"))
        self.assertEqual(normal_map.input(0), normal_tex)
        self.assertEqual(normal_map.input(1), subnet.node("normal_scale_parm"))
        self.assertEqual(subnet.node("normal_switch").input(1), normal_map)

        mikkt_parm = normal_map.parm("karma_mikkt")
        self.assertIsNotNone(mikkt_parm, "mtlxnormalmap must have karma_mikkt parm from MikkT preset")
        self.assertEqual(mikkt_parm.parmTemplate().type().name(), "Toggle")
        self.assertEqual(mikkt_parm.eval(), 1, "MikkT normal map toggle must be ON (1)")
        self.assertEqual(subnet.evalParm("rotation_primvar_name"), "tangentfield")
        self.assertEqual(subnet.parmTuple("base_color").eval(), (1.0, 1.0, 1.0))
        self.assertIsNotNone(subnet.node("ao_tex_switch"))
        self.assertEqual(subnet.node("ao_tex_switch").input(1), subnet.node("ao"))

    def test_export_universal_shader_presets_to_temp_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            exported = universal_shaders.export_universal_shader_presets(tmp)
            self.assertEqual(len(exported), 6)
            for path_str in exported.values():
                self.assertTrue(Path(path_str).is_file())
            # Verify roundtrip load from freshly exported MaterialX Image preset
            loaded = universal_shaders.load_universal_shader_preset(
                "mtlx_image", self.matlib, output_dir=tmp
            )
            self.assertEqual(len(loaded), 1)
            nm = loaded[0].node("normal_map")
            self.assertIsNotNone(nm)
            self.assertEqual(nm.parm("karma_mikkt").eval(), 1)


if __name__ == "__main__":
    unittest.main()
