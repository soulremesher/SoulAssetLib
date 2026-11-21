import unittest
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'python3.11libs'))

import hou
from soul_asset_browser.renderers.karma import KarmaBuilder
from soul_asset_browser.asset_loader import AssetLoader


class ShaderGraphOrganizationTests(unittest.TestCase):

    def setUp(self):
        self.stage = hou.node('/obj')
        self.matnet = self.stage.createNode('matnet', 'test_matnet')

    def tearDown(self):
        if self.matnet is not None:
            self.matnet.destroy()

    def test_pbr_shader_node_options_kept_only_three(self):
        opts = [opt for opt in AssetLoader._PBR_SHADER_NODE_OPTIONS if opt[2] != 'separator']
        node_types = [opt[0] for opt in opts]
        self.assertEqual(node_types, ['mtlximage', 'kma_hextiled_texture', 'kma_hextiled_triplanar'])

    def test_shader_network_has_color_coded_boxes(self):
        builder = KarmaBuilder()
        subnet = builder.build_material(
            'test_uber_mat',
            {
                'basecolor': 'C:/textures/basecolor.png',
                'roughness': 'C:/textures/roughness.png',
                'metalness': 'C:/textures/metalness.png',
                'normal': 'C:/textures/normal.png',
                'displacement': 'C:/textures/displacement.png',
                'ao': 'C:/textures/ao.png',
            },
            parent=self.matnet
        )

        boxes = subnet.networkBoxes()
        self.assertGreaterEqual(len(boxes), 13)

        box_by_name = {b.name(): b for b in boxes}
        expected_boxes = [
            'netbox_uv',
            'netbox_basecolor',
            'netbox_roughness',
            'netbox_metalness',
            'netbox_normal',
            'netbox_displacement',
            'netbox_ao',
            'netbox_opacity',
            'netbox_specular',
            'netbox_transmission',
            'netbox_subsurface',
            'netbox_coat',
            'netbox_emission',
            'netbox_output',
        ]
        for name in expected_boxes:
            self.assertIn(name, box_by_name, f"Missing network box: {name}")
            box = box_by_name[name]
            self.assertTrue(bool(box.comment()), f"Box {name} should have a comment title")
            color = box.color()
            self.assertTrue(any(c > 0.0 for c in color.rgb()), f"Box {name} should have a color")
            self.assertGreater(len(box.nodes()), 0, f"Box {name} should contain nodes")

        # Verify no unboxed children in subnet
        boxed = set()
        for b in boxes:
            boxed.update(b.nodes())
        unboxed = [n for n in subnet.children() if n not in boxed and not isinstance(n, hou.NetworkBox)]
        self.assertEqual(unboxed, [], f"All nodes should be enclosed in network boxes, found unboxed: {[n.name() for n in unboxed]}")

        # Verify clean naming of normal map node
        normal_map_node = subnet.node('normal_map')
        self.assertIsNotNone(normal_map_node, "Normal map node should be named 'normal_map'")
        self.assertTrue(normal_map_node.type().name().startswith('mtlxnormalmap'))

        # Verify basecolor kma_rampconst setup (Karma XPU compatible color ramp fed via luminance)
        bc_rp = subnet.node('basecolor_rampc')
        self.assertIsNotNone(bc_rp, "Base color ramp node should be named 'basecolor_rampc'")
        self.assertEqual(bc_rp.type().name(), 'kma_rampconst')
        self.assertEqual(bc_rp.input(0).name(), 'basecolor_lum_sep')
        self.assertIsNotNone(subnet.node('basecolor_lum'), "basecolor_lum node should exist")
        bc_sw = subnet.node('basecolor_ramp_switch')
        self.assertEqual(bc_sw.input(0).name(), 'basecolor')
        self.assertEqual(bc_sw.input(1).name(), 'basecolor_rampc')

        # Verify spacious horizontal layout between columns (>= 6.0)
        uv_box = box_by_name['netbox_uv']
        bc_box = box_by_name['netbox_basecolor']
        ao_box = box_by_name['netbox_ao']
        out_box = box_by_name['netbox_output']

        self.assertGreaterEqual(bc_box.position().x() - (uv_box.position().x() + uv_box.size().x()), 6.0)
        self.assertGreaterEqual(ao_box.position().x() - (bc_box.position().x() + bc_box.size().x()), 6.0)
        self.assertGreaterEqual(out_box.position().x() - (ao_box.position().x() + ao_box.size().x()), 6.0)

        # Verify spacious vertical layout between boxes in Col 1 (>= 4.5)
        r_box = box_by_name['netbox_roughness']
        m_box = box_by_name['netbox_metalness']
        self.assertGreaterEqual((bc_box.position().y() - bc_box.size().y()) - r_box.position().y(), 4.5)
        self.assertGreaterEqual((r_box.position().y() - r_box.size().y()) - m_box.position().y(), 4.5)

    def test_hextiled_triplanar_shared_parms(self):
        builder = KarmaBuilder()
        subnet = builder.build_material(
            'test_triplanar_mat',
            {
                'basecolor': 'C:/textures/basecolor.png',
                'roughness': 'C:/textures/roughness.png',
                'metalness': 'C:/textures/metalness.png',
                'normal': 'C:/textures/normal.png',
                'ao': 'C:/textures/ao.png',
            },
            params={'tex_node_type': 'kma_hextiled_triplanar'},
            parent=self.matnet
        )

        # Check subnet has triplanar and hex parameters
        p_blend = subnet.parm('triplanar_blend')
        p_falloff = subnet.parm('hextile_falloff')
        p_size = subnet.parm('hextile_size')
        self.assertIsNotNone(p_blend, "Subnet should have triplanar_blend parm")
        self.assertIsNotNone(p_falloff, "Subnet should have hextile_falloff parm")
        self.assertIsNotNone(p_size, "Subnet should have hextile_size parm")

        # Check that texture nodes are kma_hextiled_triplanar
        bc_node = subnet.node('basecolor')
        r_node = subnet.node('roughness')
        m_node = subnet.node('metalness')
        self.assertEqual(bc_node.type().name(), 'kma_hextiled_triplanar')
        self.assertEqual(r_node.type().name(), 'kma_hextiled_triplanar')
        self.assertEqual(m_node.type().name(), 'kma_hextiled_triplanar')

        # Check that changing the blend on subnet changes it for ALL maps
        p_blend.set(0.35)
        self.assertAlmostEqual(bc_node.parm('blend').eval(), 0.35, places=3)
        self.assertAlmostEqual(r_node.parm('blend').eval(), 0.35, places=3)
        self.assertAlmostEqual(m_node.parm('blend').eval(), 0.35, places=3)

        # Check that changing falloff on subnet changes it for ALL maps
        p_falloff.set(0.85)
        self.assertAlmostEqual(bc_node.parm('contrast_falloff').eval(), 0.85, places=3)
        self.assertAlmostEqual(r_node.parm('contrast_falloff').eval(), 0.85, places=3)
        self.assertAlmostEqual(m_node.parm('contrast_falloff').eval(), 0.85, places=3)

        # Check Triplanar Settings frame exists in Column 0
        tri_box = next((b for b in subnet.networkBoxes() if b.name() == 'netbox_triplanar'), None)
        self.assertIsNotNone(tri_box)
        self.assertEqual(tri_box.comment(), 'Triplanar Settings')

        # Check normal map node and scale parm are NOT created; driven by height parm
        self.assertIsNone(subnet.node('normal_map'), "kma_hextiled_triplanar should not create normal_map node")
        self.assertIsNone(subnet.node('normal_scale_parm'), "kma_hextiled_triplanar should not create normal_scale_parm")
        self.assertIsNone(subnet.parm('normal_scale'), "kma_hextiled_triplanar should not have normal_scale parm")
        self.assertIsNotNone(subnet.parm('normal_height'), "kma_hextiled_triplanar should have normal_height parm")
        self.assertEqual(subnet.node('normal_switch').input(1).name(), 'normal')

        p_height = subnet.parm('normal_height')
        p_height.set(0.25)
        self.assertAlmostEqual(subnet.node('normal').parm('height').eval(), 0.25, places=3)

    def test_hextiled_texture_normal_driven_by_height(self):
        builder = KarmaBuilder()
        subnet = builder.build_material(
            'test_hex_normal_mat',
            {
                'normal': 'C:/textures/normal.png',
            },
            params={'tex_node_type': 'kma_hextiled_texture'},
            parent=self.matnet
        )
        self.assertIsNone(subnet.node('normal_map'))
        self.assertIsNone(subnet.node('normal_scale_parm'))
        self.assertIsNone(subnet.parm('normal_scale'))
        self.assertIsNotNone(subnet.parm('normal_height'))
        self.assertEqual(subnet.node('normal_switch').input(1).name(), 'normal')
        subnet.parm('normal_height').set(0.35)
        self.assertAlmostEqual(subnet.node('normal').parm('height').eval(), 0.35, places=3)

    def test_packed_textures_box(self):
        builder = KarmaBuilder()
        subnet = builder.build_material(
            'test_arm_mat',
            {
                'arm': 'C:/textures/arm.png',
                'basecolor': 'C:/textures/basecolor.png',
            },
            parent=self.matnet
        )
        box = next((b for b in subnet.networkBoxes() if b.name() == 'netbox_packed'), None)
        self.assertIsNotNone(box, "Should create netbox_packed when ARM texture is provided")
        self.assertEqual(box.comment(), 'Packed Textures')
        self.assertIn('arm', [n.name() for n in box.nodes()])
        self.assertIn('arm_splitter', [n.name() for n in box.nodes()])

    def test_pure_mtlx_usd_preview_box(self):
        builder = KarmaBuilder(pure_mtlx=True)
        subnet = builder.build_material(
            'test_pure_mat',
            {
                'basecolor': 'C:/textures/basecolor.png',
                'roughness': 'C:/textures/roughness.png',
            },
            parent=self.matnet
        )
        box = next((b for b in subnet.networkBoxes() if b.name() == 'netbox_usd_preview'), None)
        self.assertIsNotNone(box, "Should create netbox_usd_preview in pure_mtlx mode")
        self.assertEqual(box.comment(), 'USD Preview Surface')

    def test_volume_material_boxes(self):
        builder = KarmaBuilder()
        subnet = builder.build_volume_material('test_vol_mat', parent=self.matnet)
        boxes = subnet.networkBoxes()
        self.assertGreaterEqual(len(boxes), 4)
        box_comments = {b.comment() for b in boxes}
        self.assertIn('Material Properties', box_comments)
        self.assertIn('Volume Shader', box_comments)
        self.assertIn('AOVs', box_comments)
        self.assertIn('Material Outputs', box_comments)


if __name__ == '__main__':
    unittest.main()
