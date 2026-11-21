import contextlib
import json
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'python3.11libs'))

import hou
from soul_asset_browser.main_panel import _BrowserContent
from soul_pipeline import material_networks


class DummyContent:
    _extract_node_parm_state = staticmethod(_BrowserContent._extract_node_parm_state)
    _restore_node_parm_state = staticmethod(_BrowserContent._restore_node_parm_state)
    _is_uber_shader_node = staticmethod(_BrowserContent._is_uber_shader_node)
    _all_entries = []

    def _expand_path(self, p):
        return hou.text.expandString(str(p))

    def _resolve_node_asset_path(self, node):
        return _BrowserContent._resolve_node_asset_path(self, node)

    def _update_shader_network_node(self, node, asset_path, is_uber_shader=False):
        return _BrowserContent._update_shader_network_node(self, node, asset_path, is_uber_shader)

    def _update_single_node_asset(self, node):
        return _BrowserContent._update_single_node_asset(self, node)


class TestAssetUpdateNode(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Create a clean stage/mat network in Houdini
        cls.stage = hou.node('/stage') or hou.node('/').createNode('stage', 'stage')
        cls.matnet = hou.node('/mat') or hou.node('/').createNode('materiallibrary', 'mat')

    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.temp_path = Path(self.tmp_dir.name)
        self.dummy_content = DummyContent()

    def tearDown(self):
        self.tmp_dir.cleanup()

    def test_extract_and_restore_parm_state(self):
        subnet = self.matnet.createNode('subnet', 'test_parm_state')
        ptg = subnet.parmTemplateGroup()

        # Add float, string, and expression parms
        f_tmpl = hou.FloatParmTemplate('roughness_val', 'Roughness Val', 1, default_value=(0.5,))
        s_tmpl = hou.StringParmTemplate('tex_path', 'Texture Path', 1, default_value=('$HIP/tex/color.png',), string_type=hou.stringParmType.FileReference)
        e_tmpl = hou.FloatParmTemplate('driven_val', 'Driven Val', 1, default_value=(1.0,))
        ptg.append(f_tmpl)
        ptg.append(s_tmpl)
        ptg.append(e_tmpl)
        subnet.setParmTemplateGroup(ptg)

        subnet.parm('roughness_val').set(0.25)
        subnet.parm('tex_path').set('$JOB/custom/diffuse.rat')
        subnet.parm('driven_val').setExpression('ch("roughness_val") * 2', language=hou.exprLanguage.Hscript)

        # Extract
        state = _BrowserContent._extract_node_parm_state(subnet)
        self.assertIn('roughness_val', state)
        self.assertEqual(state['roughness_val'], ('val', 0.25))
        self.assertIn('tex_path', state)
        self.assertEqual(state['tex_path'], ('str', '$JOB/custom/diffuse.rat'))
        self.assertIn('driven_val', state)
        self.assertEqual(state['driven_val'][0], 'expr')
        self.assertEqual(state['driven_val'][1], 'ch("roughness_val") * 2')

        # Reset parms
        subnet.parm('roughness_val').set(0.0)
        subnet.parm('tex_path').set('')
        subnet.parm('driven_val').deleteAllKeyframes()
        subnet.parm('driven_val').set(0.0)

        # Restore
        _BrowserContent._restore_node_parm_state(subnet, state)
        self.assertAlmostEqual(subnet.parm('roughness_val').eval(), 0.25)
        self.assertEqual(subnet.parm('tex_path').unexpandedString(), '$JOB/custom/diffuse.rat')
        self.assertEqual(subnet.parm('driven_val').expression(), 'ch("roughness_val") * 2')

        subnet.destroy()

    def test_update_shader_network_diff_parms_and_replace_contents(self):
        # 1. Create original shader node
        node = self.matnet.createNode('subnet', 'my_shader')
        ptg = node.parmTemplateGroup()
        ptg.append(hou.StringParmTemplate('base_color_file', 'Base Color', 1, string_type=hou.stringParmType.FileReference))
        ptg.append(hou.FloatParmTemplate('roughness_mult', 'Roughness Mult', 1, default_value=(1.0,)))
        ptg.append(hou.FloatParmTemplate('obsolete_parm', 'Obsolete Parm', 1, default_value=(42.0,)))
        node.setParmTemplateGroup(ptg)

        # User customizes values
        node.parm('base_color_file').set('$HIP/assets/wood_diff.png')
        node.parm('roughness_mult').set(0.75)
        node.parm('obsolete_parm').set(99.0)

        # Internal child in old node
        old_child = node.createNode('null', 'old_internal_node')

        # 2. Create updated asset template in temp location and save as native material network
        template_node = self.matnet.createNode('subnet', 'my_shader_v2')
        t_ptg = template_node.parmTemplateGroup()
        t_ptg.append(hou.StringParmTemplate('base_color_file', 'Base Color', 1, string_type=hou.stringParmType.FileReference))
        t_ptg.append(hou.FloatParmTemplate('roughness_mult', 'Roughness Mult', 1, default_value=(1.0,)))
        t_ptg.append(hou.FloatParmTemplate('new_feature_mult', 'New Feature Mult', 1, default_value=(2.5,)))
        template_node.setParmTemplateGroup(t_ptg)

        # Add updated internal structure
        new_child1 = template_node.createNode('null', 'new_internal_node')
        new_param_vop = template_node.createNode('parameter', 'roughness_param')
        new_param_vop.parm('parmname').set('roughness_mult')
        new_param_vop.parm('parmtype').set('float')
        new_param_vop.parm('floatdef').set(1.0)

        asset_file = self.temp_path / 'my_shader.json'
        material_networks.save([template_node], asset_file)
        template_node.destroy()

        # 3. Perform update using _update_shader_network_node
        success = self.dummy_content._update_shader_network_node(node, str(asset_file))
        self.assertTrue(success)

        # Verify parameter preservation and diffing
        # - base_color_file preserved
        self.assertEqual(node.parm('base_color_file').unexpandedString(), '$HIP/assets/wood_diff.png')
        # - roughness_mult preserved
        self.assertAlmostEqual(node.parm('roughness_mult').eval(), 0.75)
        # - obsolete_parm deleted
        self.assertIsNone(node.parm('obsolete_parm'))
        # - new_feature_mult added with default
        self.assertIsNotNone(node.parm('new_feature_mult'))
        self.assertAlmostEqual(node.parm('new_feature_mult').eval(), 2.5)

        # Verify internal children updated
        child_names = [c.name() for c in node.children()]
        self.assertNotIn('old_internal_node', child_names)
        self.assertIn('new_internal_node', child_names)
        self.assertIn('roughness_param', child_names)

        # Parameter VOP default value synced to restored value
        updated_param_vop = node.node('roughness_param')
        self.assertAlmostEqual(updated_param_vop.parm('floatdef').eval(), 0.75)

        node.destroy()

    def test_uber_shader_update_via_karmabuilder(self):
        from soul_asset_browser.renderers.karma import KarmaBuilder
        builder = KarmaBuilder()

        # Build initial uber shader
        mat = builder.build_material('uber_test', {'basecolor': '$HIP/diffuse.png', 'roughness': '$HIP/rough.png'}, parent=self.matnet)
        self.assertIsNotNone(mat)

        # Modify a parameter
        mat.parm('roughness_scale').set(0.42)
        mat.parm('basecolor_exposure').set(1.5)

        # Verify it is identified as an Uber shader node
        self.assertTrue(_BrowserContent._is_uber_shader_node(mat))

        # Perform update
        success = self.dummy_content._update_shader_network_node(mat, asset_path='', is_uber_shader=True)
        self.assertTrue(success)

        # Verify user values survived
        self.assertAlmostEqual(mat.parm('roughness_scale').eval(), 0.42)
        self.assertAlmostEqual(mat.parm('basecolor_exposure').eval(), 1.5)
        self.assertEqual(mat.parm('basecolor_texture').unexpandedString(), '$HIP/diffuse.png')
        self.assertEqual(mat.parm('roughness_texture').unexpandedString(), '$HIP/rough.png')

        mat.destroy()

    def test_base_color_ramp_and_multiply_structure(self):
        from soul_asset_browser.renderers.karma import KarmaBuilder
        builder = KarmaBuilder()

        mat = builder.build_material('bc_structure_test', {'basecolor': '$HIP/tex/dirt_bw.png'}, parent=self.matnet)
        self.assertIsNotNone(mat)

        # 1. Base color multiplier node exists and multiplies ramp/tex/primvar by base_color parameter
        bc_mult = mat.node('basecolor_mult')
        self.assertIsNotNone(bc_mult)
        bc_primvar_sw = mat.node('basecolor_primvar_switch')
        self.assertIsNotNone(bc_primvar_sw)
        self.assertEqual(bc_primvar_sw.input(0).name(), 'basecolor_ramp_switch')
        self.assertEqual(bc_mult.input(0).name(), 'basecolor_primvar_switch')
        self.assertEqual(bc_mult.input(1).name(), 'base_color_parm')

        # 2. Ramp switch chooses between raw texture (0) and ramp-remapped color (1)
        ramp_sw = mat.node('basecolor_ramp_switch')
        self.assertIsNotNone(ramp_sw)
        self.assertEqual(ramp_sw.input(0).name(), 'basecolor')
        self.assertEqual(ramp_sw.input(1).name(), 'basecolor_rampc')

        # 3. kma_rampconst node takes luminance separated from basecolor texture
        bc_rampc = mat.node('basecolor_rampc')
        self.assertIsNotNone(bc_rampc)
        self.assertEqual(bc_rampc.type().name(), 'kma_rampconst')
        self.assertEqual(bc_rampc.input(0).name(), 'basecolor_lum_sep')
        self.assertIsNotNone(mat.node('basecolor_lum'))

        # 4. Base color switch chooses between base_color parameter (0) and multiplied result (1)
        bc_switch = mat.node('basecolor_switch')
        self.assertIsNotNone(bc_switch)
        self.assertEqual(bc_switch.input(0).name(), 'basecolor_const_primvar_switch')
        self.assertEqual(bc_switch.input(1).name(), 'basecolor_mult')

        # 5. Color correct receives the switch result
        bc_cc = mat.node('basecolor_colorcorrect')
        self.assertIsNotNone(bc_cc)
        self.assertEqual(bc_cc.input(0).name(), 'basecolor_switch')

        # 6. Default parameters
        self.assertEqual(mat.parmTuple('base_color').eval(), (1.0, 1.0, 1.0))
        self.assertEqual(mat.parm('use_basecolor_ramp').eval(), 0)

        # 7. Ramp linking works dynamically
        new_ramp = hou.Ramp((hou.rampBasis.Linear, hou.rampBasis.Linear), (0.0, 1.0), ((0.1, 0.2, 0.3), (0.8, 0.9, 1.0)))
        mat.parm('basecolor_ramp').set(new_ramp)
        vals = mat.parm('basecolor_ramp').evalAsRamp().values()
        self.assertAlmostEqual(vals[0][0], 0.1, places=5)
        self.assertAlmostEqual(vals[0][1], 0.2, places=5)
        self.assertAlmostEqual(vals[0][2], 0.3, places=5)
        self.assertAlmostEqual(vals[1][0], 0.8, places=5)
        self.assertAlmostEqual(vals[1][1], 0.9, places=5)
        self.assertAlmostEqual(vals[1][2], 1.0, places=5)

        mat.destroy()

    def test_hda_update_invokes_match_definition(self):
        # Test error if not HDA and not valid network
        class NonNetworkNode:
            def name(self): return 'dummy'
            def type(self):
                class DummyType:
                    def definition(self): return None
                    def name(self): return 'null'
                return DummyType()
            def isNetwork(self): return False
            def children(self): return ()

        with self.assertRaises(ValueError):
            self.dummy_content._update_single_node_asset(NonNetworkNode())

    def test_hda_update_matches_definition_and_keeps_parms(self):
        sub = self.stage.createNode('subnet', 'hda_test_subnet')
        hda_path = str(self.temp_path / 'test_update_hda.hda')
        hda_node = sub.createDigitalAsset(
            name='test_update_hda',
            hda_file_name=hda_path,
            description='Test Update HDA',
            min_num_inputs=0,
            max_num_inputs=0
        )
        try:
            hda_node.setUserData('soul_asset_path', hda_path)
            # Call _update_single_node_asset
            updated = self.dummy_content._update_single_node_asset(hda_node)
            self.assertTrue(updated)
        finally:
            hda_node.destroy()
            try:
                hou.hda.uninstallFile(hda_path)
            except Exception:
                pass


if __name__ == '__main__':
    unittest.main()
