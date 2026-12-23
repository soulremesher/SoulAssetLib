import unittest
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'python3.11libs'))

import hou
from soul_asset_browser.renderers.karma import KarmaBuilder


class KarmaPrimvarsTests(unittest.TestCase):

    def setUp(self):
        self.stage = hou.node('/obj')
        self.matnet = self.stage.createNode('matnet', 'test_matnet_primvars')

    def tearDown(self):
        if self.matnet is not None:
            self.matnet.destroy()

    def test_primvar_parameters_and_conditionals(self):
        """Verify that all 6 primvar toggle and name parms exist with proper defaults and conditionals."""
        builder = KarmaBuilder()
        subnet = builder.build_material(
            'test_primvar_parms',
            {
                'basecolor': 'C:/textures/basecolor.png',
                'roughness': 'C:/textures/roughness.png',
                'metalness': 'C:/textures/metalness.png',
                'emission': 'C:/textures/emission.png',
                'ao': 'C:/textures/ao.png',
                'opacity': 'C:/textures/opacity.png',
            },
            parent=self.matnet
        )

        expected_channels = [
            ('color', 'displayColor'),
            ('roughness', 'roughness'),
            ('metalness', 'metallic'),
            ('emission', 'emission'),
            ('ao', 'ao'),
            ('opacity', 'opacity'),
        ]

        ptg = subnet.parmTemplateGroup()

        for chan, default_name in expected_channels:
            toggle_name = f'use_{chan}_primvar'
            str_name = f'{chan}_primvar_name'

            p_toggle = subnet.parm(toggle_name)
            p_str = subnet.parm(str_name)

            self.assertIsNotNone(p_toggle, f"Missing parm: {toggle_name}")
            self.assertIsNotNone(p_str, f"Missing parm: {str_name}")

            # Check defaults
            self.assertEqual(p_toggle.eval(), 0, f"{toggle_name} default should be 0")
            self.assertEqual(p_str.eval(), default_name, f"{str_name} default should be {default_name}")

            # Check disable conditional { use_<chan>_primvar == 0 }
            tmpl = ptg.find(str_name)
            self.assertIsNotNone(tmpl, f"Missing parm template: {str_name}")
            conds = tmpl.conditionals()
            self.assertIn(
                hou.parmCondType.DisableWhen,
                conds,
                f"{str_name} should have a DisableWhen conditional"
            )
            self.assertEqual(
                conds[hou.parmCondType.DisableWhen],
                f'{{ {toggle_name} == 0 }}'
            )

    def test_primvar_graph_wiring_and_ordering(self):
        """Verify primvar node creation, connections, and signal ordering."""
        builder = KarmaBuilder()
        subnet = builder.build_material(
            'test_primvar_wiring',
            {
                'basecolor': 'C:/textures/basecolor.png',
                'roughness': 'C:/textures/roughness.png',
                'metalness': 'C:/textures/metalness.png',
                'emission': 'C:/textures/emission.png',
                'ao': 'C:/textures/ao.png',
                'opacity': 'C:/textures/opacity.png',
            },
            parent=self.matnet
        )

        # 1. Base Color: Texture -> Ramp -> Primvar mult -> Switch -> CC -> AO mult -> Shader
        bc_mult = subnet.node('basecolor_mult')
        bc_prim_sw = subnet.node('basecolor_primvar_switch')
        bc_prim_mult = subnet.node('basecolor_primvar_mult')
        bc_ramp_sw = subnet.node('basecolor_ramp_switch')
        color_pv = subnet.node('color_primvar')

        self.assertIsNotNone(bc_prim_sw)
        self.assertIsNotNone(bc_prim_mult)
        self.assertIsNotNone(color_pv)

        # color_primvar is geompropvalue color3 with fallback (1, 1, 1)
        self.assertEqual(color_pv.type().name(), 'mtlxgeompropvalue')
        self.assertEqual(color_pv.parm('signature').evalAsString(), 'color3')
        self.assertEqual(color_pv.parmTuple('default_color3').eval(), (1.0, 1.0, 1.0))

        # Check wiring: basecolor_mult input 0 comes from primvar switch
        self.assertEqual(bc_mult.input(0), bc_prim_sw)
        # primvar switch input 0 is unmultiplied ramp switch result, input 1 is multiplied by primvar
        self.assertEqual(bc_prim_sw.input(0), bc_ramp_sw)
        self.assertEqual(bc_prim_sw.input(1), bc_prim_mult)
        self.assertEqual(bc_prim_mult.input(0), bc_ramp_sw)
        self.assertEqual(bc_prim_mult.input(1), color_pv)

        # Constant base color path
        bc_const_sw = subnet.node('basecolor_const_primvar_switch')
        bc_const_mult = subnet.node('basecolor_const_primvar_mult')
        self.assertIsNotNone(bc_const_sw)
        self.assertIsNotNone(bc_const_mult)
        self.assertEqual(subnet.node('basecolor_switch').input(0), bc_const_sw)
        self.assertEqual(bc_const_mult.input(1), color_pv)

        # 2. Roughness: Primvar multiplied BEFORE the ramp
        r_prim_sw = subnet.node('roughness_primvar_switch')
        r_prim_mult = subnet.node('roughness_primvar_mult')
        r_rampf = subnet.node('roughness_rampf')
        r_ramp_sw = subnet.node('roughness_ramp_switch')
        r_pv = subnet.node('roughness_primvar')

        self.assertIsNotNone(r_prim_sw)
        self.assertIsNotNone(r_prim_mult)
        self.assertIsNotNone(r_pv)
        self.assertEqual(r_pv.type().name(), 'mtlxgeompropvalue')
        self.assertIn(r_pv.parm('signature').evalAsString(), ('default', 'float'))
        self.assertEqual(r_pv.parm('default').eval(), 1.0)

        # Primvar switch feeds into rampf input 0 (so artist can remap/adjust the primvar)
        self.assertEqual(r_rampf.input(0), r_prim_sw)
        # and unramped path also takes primvar switch
        self.assertEqual(r_ramp_sw.input(0), r_prim_sw)

        # 3. Metalness: Primvar multiplied BEFORE the ramp
        m_prim_sw = subnet.node('metalness_primvar_switch')
        m_prim_mult = subnet.node('metalness_primvar_mult')
        m_rampf = subnet.node('metalness_rampf')
        m_ramp_sw = subnet.node('metalness_ramp_switch')
        m_pv = subnet.node('metalness_primvar')

        self.assertIsNotNone(m_prim_sw)
        self.assertIsNotNone(m_prim_mult)
        self.assertIsNotNone(m_pv)
        self.assertIn(m_pv.parm('signature').evalAsString(), ('default', 'float'))
        self.assertEqual(m_pv.parm('default').eval(), 1.0)

        # Primvar switch feeds into rampf input 0
        self.assertEqual(m_rampf.input(0), m_prim_sw)
        self.assertEqual(m_ramp_sw.input(0), m_prim_sw)

        # 4. Emission: Primvar scales luminance
        em_lum_sw = subnet.node('emission_luminance_switch')
        em_lum_mult = subnet.node('emission_luminance_mult')
        em_pv = subnet.node('emission_primvar')

        self.assertIsNotNone(em_lum_sw)
        self.assertIsNotNone(em_lum_mult)
        self.assertIsNotNone(em_pv)
        self.assertIn(em_pv.parm('signature').evalAsString(), ('default', 'float'))
        self.assertEqual(em_pv.parm('default').eval(), 1.0)

        # Shader receives emission_luminance_switch
        shader = subnet.node('mtlxopen_pbr_surface') or subnet.node('mtlxstandard_surface')
        self.assertIsNotNone(shader)
        em_in_name = 'emission_luminance' if shader.type().name() == 'mtlxopen_pbr_surface' else 'emission'
        self.assertEqual(shader.input(shader.inputIndex(em_in_name)), em_lum_sw)

        # 5. Opacity: Primvar multiplied BEFORE ramp
        op_prim_sw = subnet.node('opacity_primvar_switch')
        op_rampf = subnet.node('opacity_rampf')
        op_ramp_sw = subnet.node('opacity_ramp_switch')
        op_pv = subnet.node('opacity_primvar')

        self.assertIsNotNone(op_prim_sw)
        self.assertIsNotNone(op_pv)
        self.assertIn(op_pv.parm('signature').evalAsString(), ('default', 'float'))
        self.assertEqual(op_rampf.input(0), op_prim_sw)
        self.assertEqual(op_ramp_sw.input(0), op_prim_sw)

        # 6. AO: Primvar multiplied BEFORE ramp & max switch for activation
        ao_tex_sw = subnet.node('ao_tex_switch')
        ao_prim_sw = subnet.node('ao_primvar_switch')
        ao_rampf = subnet.node('ao_rampf')
        ao_ramp_sw = subnet.node('ao_ramp_switch')
        ao_pv = subnet.node('ao_primvar')
        ao_active_max = subnet.node('ao_active_max')
        sp_mask_rgb = subnet.node('sp_mask_rgb')
        karma_ao = subnet.node('karma_ao')

        self.assertIsNotNone(ao_tex_sw)
        self.assertEqual(ao_tex_sw.input(1).name(), 'ao_float' if ao_tex_sw.input(1).name() == 'ao_float' else 'ao')
        self.assertIsNotNone(ao_prim_sw)
        self.assertIsNotNone(ao_pv)
        self.assertIsNotNone(ao_active_max)
        self.assertIsNotNone(sp_mask_rgb)
        self.assertEqual(sp_mask_rgb.parm('geomprop').evalAsString(), 'mask_rgb')
        self.assertIsNotNone(karma_ao)
        self.assertIn(ao_pv.parm('signature').evalAsString(), ('default', 'float'))
        self.assertEqual(ao_rampf.input(0), ao_prim_sw)
        self.assertEqual(ao_ramp_sw.input(0), ao_prim_sw)

        # Curvature effect nodes exist and wire through switch
        self.assertIsNotNone(subnet.parm('use_curvature_effect'))
        self.assertIsNotNone(subnet.parm('curvature_source'))
        self.assertIsNotNone(subnet.node('curv_color_switch'))
        self.assertIsNotNone(subnet.node('curv_rough_switch'))
        self.assertIsNotNone(subnet.node('karma_curvature'))

    def test_primvars_in_standard_surface_mode(self):
        """Verify primvars work seamlessly when material_type='standard' (mtlxstandard_surface)."""
        builder = KarmaBuilder()
        subnet = builder.build_material(
            'test_primvar_standard_surface',
            {
                'emission': 'C:/textures/emission.png',
            },
            params={'material_type': 'standard'},
            parent=self.matnet
        )
        shader = subnet.node('mtlxstandard_surface')
        self.assertIsNotNone(shader)
        em_lum_sw = subnet.node('emission_luminance_switch')
        self.assertIsNotNone(em_lum_sw)
        # In Standard Surface, emission luminance connects to 'emission'
        self.assertEqual(shader.input(shader.inputIndex('emission')), em_lum_sw)

    def test_primvars_without_textures(self):
        """Verify constant color/roughness/metalness/opacity are multiplied by primvars even when no textures are assigned."""
        builder = KarmaBuilder()
        subnet = builder.build_material(
            'test_primvar_no_textures',
            {},  # No texture files provided
            parent=self.matnet
        )

        # Base color switch input 0 should be basecolor_const_primvar_switch
        bc_sw = subnet.node('basecolor_switch')
        self.assertEqual(bc_sw.input(0).name(), 'basecolor_const_primvar_switch')

        # Roughness switch input 0 should be roughness_const_primvar_switch
        r_sw = subnet.node('roughness_switch')
        self.assertEqual(r_sw.input(0).name(), 'roughness_const_primvar_switch')

        # Metalness switch input 0 should be metalness_const_primvar_switch
        m_sw = subnet.node('metalness_switch')
        self.assertEqual(m_sw.input(0).name(), 'metalness_const_primvar_switch')

        # Opacity switch input 0 should be opacity_const_primvar_switch
        op_sw = subnet.node('opacity_switch')
        self.assertEqual(op_sw.input(0).name(), 'opacity_const_primvar_switch')

    def test_network_boxes_contain_all_primvar_nodes(self):
        """Verify that every new node created for primvars is enclosed within its section's network box."""
        builder = KarmaBuilder()
        subnet = builder.build_material(
            'test_primvar_boxes',
            {
                'basecolor': 'C:/textures/basecolor.png',
                'roughness': 'C:/textures/roughness.png',
                'metalness': 'C:/textures/metalness.png',
                'emission': 'C:/textures/emission.png',
                'ao': 'C:/textures/ao.png',
                'opacity': 'C:/textures/opacity.png',
            },
            parent=self.matnet
        )

        boxes = subnet.networkBoxes()
        boxed_nodes = set()
        for b in boxes:
            boxed_nodes.update(b.nodes())

        unboxed = [n for n in subnet.children() if n not in boxed_nodes and not isinstance(n, hou.NetworkBox)]
        self.assertEqual(unboxed, [], f"All nodes should be enclosed in network boxes, found unboxed: {[n.name() for n in unboxed]}")

    def test_rotation_primvar_all_modes(self):
        """Verify 0..1 rotation primvar remapped to 0..360 deg works across mtlximage, hextiled UV, and hextiled triplanar."""
        builder = KarmaBuilder()
        textures = {
            'basecolor': 'C:/textures/basecolor.png',
            'roughness': 'C:/textures/roughness.png',
            'normal': 'C:/textures/normal.png',
        }
        for mode in ('mtlximage', 'kma_hextiled_texture', 'kma_hextiled_triplanar'):
            subnet = builder.build_material(
                f'test_rot_{mode}',
                textures,
                params={'tex_node_type': mode},
                parent=self.matnet,
            )
            self.assertIsNotNone(subnet.parm('use_rotation_primvar'), mode)
            self.assertIsNotNone(subnet.parm('rotation_primvar_name'), mode)
            self.assertEqual(subnet.evalParm('use_rotation_primvar'), 0, mode)
            self.assertEqual(subnet.evalParm('rotation_primvar_name'), 'tangentfield', mode)

            remap = subnet.node('rotation_primvar_remap')
            self.assertIsNotNone(remap, mode)
            self.assertAlmostEqual(remap.evalParm('inlow'), 0.0, places=4)
            self.assertAlmostEqual(remap.evalParm('inhigh'), 1.0, places=4)
            self.assertAlmostEqual(remap.evalParm('outlow'), 0.0, places=4)
            self.assertAlmostEqual(remap.evalParm('outhigh'), 360.0, places=4)

            if mode in ('kma_hextiled_texture', 'kma_hextiled_triplanar'):
                rot_add = subnet.node('hextile_rot_add')
                self.assertIsNotNone(rot_add)
                bc_node = subnet.node('basecolor')
                self.assertEqual(bc_node.input(bc_node.inputIndex('rot')).name(), 'hextile_rot_add')
                if mode == 'kma_hextiled_texture':
                    # UV transform rotation must NOT be driven by primvar on hex-tiled UV (avoids distortion)
                    self.assertIsNone(subnet.node('uv_rot_add'))
                    self.assertEqual(subnet.node('transform').input(3).name(), 'rotate')
                else:
                    # Triplanar uses rest position and rest normal with object-space fallbacks
                    self.assertIsNotNone(subnet.node('rest_position'))
                    self.assertIsNotNone(subnet.node('rest_normal'))
                    self.assertEqual(bc_node.input(bc_node.inputIndex('position')).name(), 'rest_position')
                    self.assertEqual(bc_node.input(bc_node.inputIndex('normal')).name(), 'rest_normal')
            else:
                rot_add = subnet.node('uv_rot_add')
                self.assertIsNotNone(rot_add)
                self.assertEqual(subnet.node('transform').input(3).name(), 'uv_rot_add')

            boxed = set()
            for b in subnet.networkBoxes():
                boxed.update(b.nodes())
            unboxed = [n for n in subnet.children() if n not in boxed and not isinstance(n, hou.NetworkBox)]
            self.assertEqual(unboxed, [], f"Unboxed nodes in {mode}: {[n.name() for n in unboxed]}")


if __name__ == '__main__':
    unittest.main()
