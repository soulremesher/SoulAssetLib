import os
import shutil
import struct
import sys
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
_WORKTREE_LIBS = str(ROOT / 'python3.11libs')
if _WORKTREE_LIBS not in sys.path or sys.path[0] != _WORKTREE_LIBS:
    sys.path.insert(0, _WORKTREE_LIBS)

import hou

# Ensure worktree modules win even if Houdini's installed package pre-loaded soul_asset_browser.
_norm_worktree = os.path.normcase(os.path.abspath(_WORKTREE_LIBS))
for _mod_name in list(sys.modules):
    if _mod_name == 'soul_asset_browser' or _mod_name.startswith('soul_asset_browser.'):
        _mod_file = getattr(sys.modules[_mod_name], '__file__', None) or ''
        if _mod_file and not os.path.normcase(os.path.abspath(_mod_file)).startswith(_norm_worktree):
            del sys.modules[_mod_name]

from soul_asset_browser.asset_loader import (
    AssetLoader,
    _configure_cop_file_node,
)
from soul_asset_browser.libraries.base import AssetEntry
from soul_asset_browser.renderers.base import (
    configure_mtlx_normalmap_mikkt,
    detect_channel_from_path,
    is_mono_channel,
    is_normal_channel,
    mtlx_image_config,
)
from soul_asset_browser.renderers.karma import KarmaBuilder


def _write_png(path: str, width: int, height: int, color_type: int, raw_rows) -> str:
    """Write a minimal valid 8-bit PNG (color_type=0 grayscale, color_type=2 RGB)."""
    def _chunk(ctype: bytes, data: bytes) -> bytes:
        c = ctype + data
        return struct.pack('>I', len(data)) + c + struct.pack('>I', zlib.crc32(c) & 0xffffffff)

    ihdr = struct.pack('>IIBBBBB', width, height, 8, color_type, 0, 0, 0)
    idat = zlib.compress(b''.join(b'\x00' + row for row in raw_rows))
    with open(path, 'wb') as fh:
        fh.write(b'\x89PNG\r\n\x1a\n' + _chunk(b'IHDR', ihdr) + _chunk(b'IDAT', idat) + _chunk(b'IEND', b''))
    return path


def _write_y_only_exr(cop_net, path: str) -> str:
    """Generate a real single-channel EXR with only a 'Y' layer (no 'C' layer)."""
    c_mono = cop_net.createNode('constant', '_tmp_mono_const')
    c_mono.parm('signature').set('f1')
    rop = cop_net.createNode('rop_image', '_tmp_y_rop')
    rop.setInput(0, c_mono, 0)
    norm_path = path.replace('\\', '/')
    rop.parm('copoutput').set(norm_path)
    rop.parm('aov1').set('Y')
    rop.parm('execute').pressButton()
    rop.destroy()
    c_mono.destroy()
    return norm_path


class TestChannelClassification(unittest.TestCase):
    def test_mono_channels(self):
        for ch in (
            'roughness', 'metalness', 'metallic', 'ao', 'ambient_occlusion',
            'height', 'displacement', 'disp', 'bump', 'opacity', 'alpha',
            'mask', 'gloss', 'glossiness', 'specular', 'cavity', 'thickness',
        ):
            self.assertTrue(is_mono_channel(ch), f'{ch} should be mono')
            self.assertFalse(is_normal_channel(ch), f'{ch} should not be normal')

    def test_color_and_normal_channels_not_mono(self):
        for ch in (
            'basecolor', 'albedo', 'diffuse', 'normal', 'normalgl',
            'emissive', 'emission', 'arm', 'orm', 'rma', 'translucency', 'sss',
        ):
            self.assertFalse(is_mono_channel(ch), f'{ch} should NOT be mono')

    def test_detect_channel_skips_resolution_and_udim_suffixes(self):
        self.assertEqual(detect_channel_from_path('rock_roughness_4k.png'), 'roughness')
        self.assertEqual(detect_channel_from_path('rock_NormalGL_2K.exr'), 'normalgl')
        self.assertEqual(detect_channel_from_path('rock_base_color_1001.png'), 'base_color')
        self.assertEqual(detect_channel_from_path('metal_thickness_8k.png'), 'thickness')
        self.assertEqual(detect_channel_from_path('brick_cavity.png'), 'cavity')

    def test_mtlx_image_config(self):
        self.assertEqual(mtlx_image_config('basecolor', 'a_basecolor.png'), ('color3', 'srgb_tx'))
        self.assertEqual(mtlx_image_config('albedo', 'a_albedo.exr'), ('color3', 'Raw'))
        self.assertEqual(mtlx_image_config('emissive', 'a_emissive.png'), ('color3', 'srgb_tx'))
        self.assertEqual(mtlx_image_config('arm', 'a_arm.png'), ('color3', 'Raw'))
        self.assertEqual(mtlx_image_config('roughness', 'a_roughness.png'), ('default', 'Raw'))
        self.assertEqual(mtlx_image_config('metalness', 'a_metalness.png'), ('default', 'Raw'))
        self.assertEqual(mtlx_image_config('ao', 'a_ao.png'), ('default', 'Raw'))
        self.assertEqual(mtlx_image_config('displacement', 'a_disp.exr'), ('default', 'Raw'))
        self.assertEqual(mtlx_image_config('thickness', 'a_thickness.png'), ('default', 'Raw'))
        self.assertEqual(mtlx_image_config('cavity', 'a_cavity.png'), ('default', 'Raw'))
        self.assertEqual(mtlx_image_config('normal', 'a_normal.png'), ('vector3', 'Raw'))
        self.assertEqual(mtlx_image_config('normalgl', 'a_normalgl.png'), ('vector3', 'Raw'))


class TestCopPbrConfiguration(unittest.TestCase):
    def setUp(self):
        hou.hipFile.clear(suppress_save_prompt=True)
        self.temp_dir = tempfile.mkdtemp()
        self.cop = hou.node('/img').createNode('copnet', 'test_copnet')
        self.loader = AssetLoader()

        # Real PNGs: RGB-encoded roughness (common in PBR packs), grayscale AO, RGB basecolor, RGB normal
        self.basecolor_png = _write_png(
            os.path.join(self.temp_dir, 'stone_basecolor.png'),
            4, 4, 2, [bytes([180, 140, 100] * 4) for _ in range(4)],
        )
        self.roughness_rgb_png = _write_png(
            os.path.join(self.temp_dir, 'stone_roughness.png'),
            4, 4, 2, [bytes([128, 128, 128] * 4) for _ in range(4)],
        )
        self.ao_gray_png = _write_png(
            os.path.join(self.temp_dir, 'stone_ao.png'),
            4, 4, 0, [bytes([220] * 4) for _ in range(4)],
        )
        self.normal_png = _write_png(
            os.path.join(self.temp_dir, 'stone_normal.png'),
            4, 4, 2, [bytes([128, 128, 255] * 4) for _ in range(4)],
        )
        self.arm_png = _write_png(
            os.path.join(self.temp_dir, 'stone_arm.png'),
            4, 4, 2, [bytes([255, 128, 0] * 4) for _ in range(4)],
        )
        self.thickness_png = _write_png(
            os.path.join(self.temp_dir, 'stone_thickness.png'),
            4, 4, 2, [bytes([90, 90, 90] * 4) for _ in range(4)],
        )
        self.disp_y_exr = _write_y_only_exr(
            self.cop, os.path.join(self.temp_dir, 'stone_displacement.exr'),
        )

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)
        hou.hipFile.clear(suppress_save_prompt=True)

    def test_mono_maps_configured_as_mono_even_when_rgb_png(self):
        for path in (self.roughness_rgb_png, self.ao_gray_png, self.thickness_png):
            node = self.loader._load_image_to_cop(self.cop, None, path, use_absolute=True)
            self.assertIsNotNone(node)
            self.assertEqual(node.parm('aovs').evalAsInt(), 1)
            self.assertEqual(node.parm('type1').evalAsString(), 'float', f'{path} must be Mono (float)')
            self.assertEqual(node.parm('raw1').evalAsInt(), 1, f'{path} must be raw')
            node.cook(force=True)
            self.assertEqual(node.errors(), ())
            self.assertEqual(node.warnings(), ())

    def test_y_only_exr_preserves_y_layer_and_mono_without_warnings(self):
        node = self.loader._load_image_to_cop(self.cop, None, self.disp_y_exr, use_absolute=True)
        self.assertIsNotNone(node)
        self.assertEqual(node.parm('aovs').evalAsInt(), 1)
        self.assertEqual(node.parm('aov1').evalAsString(), 'Y')
        self.assertEqual(node.parm('type1').evalAsString(), 'float')
        self.assertEqual(node.parm('raw1').evalAsInt(), 1)
        self.assertIn('Y', node.outputNames())
        node.cook(force=True)
        self.assertEqual(node.errors(), ())
        self.assertEqual(node.warnings(), ())

    def test_retargeting_existing_cop_file_node_from_c_to_y_exr(self):
        node = self.loader._load_image_to_cop(self.cop, None, self.basecolor_png, use_absolute=True)
        self.assertEqual(node.parm('aov1').evalAsString(), 'C')
        self.assertEqual(node.parm('type1').evalAsString(), 'vector')

        updated = self.loader._load_image_to_cop(
            self.cop, None, self.disp_y_exr, use_absolute=True, target_node=node
        )
        self.assertEqual(updated, node)
        self.assertEqual(node.parm('aov1').evalAsString(), 'Y')
        self.assertEqual(node.parm('type1').evalAsString(), 'float')
        self.assertEqual(node.parm('raw1').evalAsInt(), 1)
        node.cook(force=True)
        self.assertEqual(node.warnings(), ())

    def test_color_normal_and_arm_maps_configured_as_rgb(self):
        bc_node = self.loader._load_image_to_cop(self.cop, None, self.basecolor_png, use_absolute=True)
        self.assertEqual(bc_node.parm('type1').evalAsString(), 'vector')
        self.assertEqual(bc_node.parm('raw1').evalAsInt(), 0)

        norm_node = self.loader._load_image_to_cop(self.cop, None, self.normal_png, use_absolute=True)
        self.assertEqual(norm_node.parm('type1').evalAsString(), 'vector')
        self.assertEqual(norm_node.parm('raw1').evalAsInt(), 1)

        arm_node = self.loader._load_image_to_cop(self.cop, None, self.arm_png, use_absolute=True)
        self.assertEqual(arm_node.parm('type1').evalAsString(), 'vector')
        self.assertEqual(arm_node.parm('raw1').evalAsInt(), 1)

    def test_load_pbr_into_copnet_configures_all_maps(self):
        entry = AssetEntry(
            name='StoneWall',
            asset_type='pbr',
            folder_path=self.temp_dir,
            metadata={
                'maps': {
                    'basecolor': self.basecolor_png,
                    'roughness': self.roughness_rgb_png,
                    'ao': self.ao_gray_png,
                    'displacement': self.disp_y_exr,
                    'normal': self.normal_png,
                    'arm': self.arm_png,
                },
            },
        )
        chosen = [
            ('basecolor', 'Base Color', self.basecolor_png),
            ('roughness', 'Roughness', self.roughness_rgb_png),
            ('ao', 'AO', self.ao_gray_png),
            ('displacement', 'Displacement', self.disp_y_exr),
            ('normal', 'Normal', self.normal_png),
            ('arm', 'ARM', self.arm_png),
        ]
        with mock.patch('soul_asset_browser.asset_loader._network_editor_pwd', return_value=self.cop), \
             mock.patch('soul_asset_browser.asset_loader._active_network_editor', return_value=None), \
             mock.patch('soul_asset_browser.libraries.user.ordered_pbr_maps', return_value=chosen), \
             mock.patch.object(self.loader, '_prompt_pbr_map_choice', return_value=chosen):
            self.loader._load_pbr(entry, 'Karma', use_absolute=True)

        by_name = {c.name(): c for c in self.cop.children()}
        self.assertEqual(by_name['StoneWall_basecolor'].parm('type1').evalAsString(), 'vector')
        self.assertEqual(by_name['StoneWall_basecolor'].parm('raw1').evalAsInt(), 0)
        self.assertEqual(by_name['StoneWall_roughness'].parm('type1').evalAsString(), 'float')
        self.assertEqual(by_name['StoneWall_roughness'].parm('raw1').evalAsInt(), 1)
        self.assertEqual(by_name['StoneWall_ao'].parm('type1').evalAsString(), 'float')
        self.assertEqual(by_name['StoneWall_displacement'].parm('aov1').evalAsString(), 'Y')
        self.assertEqual(by_name['StoneWall_displacement'].parm('type1').evalAsString(), 'float')
        self.assertEqual(by_name['StoneWall_normal'].parm('type1').evalAsString(), 'vector')
        self.assertEqual(by_name['StoneWall_normal'].parm('raw1').evalAsInt(), 1)
        self.assertEqual(by_name['StoneWall_arm'].parm('type1').evalAsString(), 'vector')
        self.assertEqual(by_name['StoneWall_arm'].parm('raw1').evalAsInt(), 1)


class TestMaterialXPbrConfiguration(unittest.TestCase):
    def setUp(self):
        hou.hipFile.clear(suppress_save_prompt=True)
        self.matnet = hou.node('/obj').createNode('matnet', 'test_matnet')
        self.loader = AssetLoader()

    def tearDown(self):
        hou.hipFile.clear(suppress_save_prompt=True)

    def test_karma_builder_mtlximage_and_mikkt_normalmap(self):
        builder = KarmaBuilder()
        subnet = builder.build_material(
            'test_pbr_mtlx',
            {
                'basecolor': 'C:/tex/stone_basecolor.png',
                'roughness': 'C:/tex/stone_roughness.png',
                'metalness': 'C:/tex/stone_metalness.png',
                'ao': 'C:/tex/stone_ao.png',
                'displacement': 'C:/tex/stone_displacement.exr',
                'opacity': 'C:/tex/stone_opacity.png',
                'normal': 'C:/tex/stone_normal.png',
                'arm': 'C:/tex/stone_arm.png',
            },
            params={'tex_node_type': 'mtlximage'},
            parent=self.matnet,
        )

        # Color maps -> color3 + srgb_tx
        bc = subnet.node('basecolor')
        self.assertEqual(bc.parm('signature').evalAsString(), 'color3')
        self.assertEqual(bc.parm('filecolorspace').evalAsString(), 'srgb_tx')

        # Packed RGB data map -> color3 + Raw
        arm = subnet.node('arm')
        self.assertEqual(arm.parm('signature').evalAsString(), 'color3')
        self.assertEqual(arm.parm('filecolorspace').evalAsString(), 'Raw')

        # B&W / scalar maps -> float output ('default' Float signature in Houdini mtlximage) + Raw
        for ch in ('roughness', 'metalness', 'ao', 'displacement', 'opacity'):
            node = subnet.node(ch)
            self.assertIsNotNone(node, f'missing {ch} node')
            self.assertIn(node.parm('signature').evalAsString(), ('default', 'float'), f'{ch} must have Float signature')
            self.assertEqual(node.outputDataTypes(), ('float',), f'{ch} output must be float')
            self.assertEqual(node.parm('filecolorspace').evalAsString(), 'Raw', f'{ch} must be Raw')

        # Normal map -> vector3 + Raw -> mtlxnormalmap with MikkT preset & karma_mikkt=1
        norm = subnet.node('normal')
        self.assertEqual(norm.parm('signature').evalAsString(), 'vector3')
        self.assertEqual(norm.outputDataTypes(), ('vector',))
        self.assertEqual(norm.parm('filecolorspace').evalAsString(), 'Raw')

        nm = subnet.node('normal_map')
        self.assertIsNotNone(nm)
        self.assertTrue(nm.type().name().startswith('mtlxnormalmap'))
        self.assertEqual(nm.input(0), norm)
        p_mikkt = nm.parm('karma_mikkt')
        self.assertIsNotNone(p_mikkt, 'mtlxnormalmap must have karma_mikkt parm from MikkT preset')
        self.assertEqual(p_mikkt.evalAsInt(), 1, 'karma_mikkt must be enabled (1)')

    def test_load_texture_to_matnet_configures_signatures_and_normalmap_mikkt(self):
        vopnet = self.matnet.createNode('subnet', 'custom_mtlx_shader')

        # 1. Color texture
        bc_entry = AssetEntry(
            name='Brick_BaseColor',
            asset_type='texture',
            folder_path='C:/tex',
            metadata={'file': 'C:/tex/brick_basecolor.png', 'channel': 'basecolor'},
        )
        self.loader._load_texture_to_matnet(bc_entry, 'C:/tex/brick_basecolor.png', 'karma', vopnet)
        bc_node = vopnet.node('Brick_BaseColor')
        self.assertIsNotNone(bc_node)
        self.assertEqual(bc_node.parm('signature').evalAsString(), 'color3')
        self.assertEqual(bc_node.outputDataTypes(), ('color',))
        self.assertEqual(bc_node.parm('filecolorspace').evalAsString(), 'srgb_tx')

        # 2. Scalar B&W texture (thickness)
        thk_entry = AssetEntry(
            name='Brick_Thickness',
            asset_type='texture',
            folder_path='C:/tex',
            metadata={'file': 'C:/tex/brick_thickness_4k.png'},
        )
        self.loader._load_texture_to_matnet(thk_entry, 'C:/tex/brick_thickness_4k.png', 'karma', vopnet)
        thk_node = vopnet.node('Brick_Thickness')
        self.assertIsNotNone(thk_node)
        self.assertIn(thk_node.parm('signature').evalAsString(), ('default', 'float'))
        self.assertEqual(thk_node.outputDataTypes(), ('float',))
        self.assertEqual(thk_node.parm('filecolorspace').evalAsString(), 'Raw')

        # 3. Normal texture -> vector3 + Raw + attached mtlxnormalmap with MikkT enabled
        nrm_entry = AssetEntry(
            name='Brick_Normal',
            asset_type='texture',
            folder_path='C:/tex',
            metadata={'file': 'C:/tex/brick_normal.png', 'channel': 'normal'},
        )
        self.loader._load_texture_to_matnet(nrm_entry, 'C:/tex/brick_normal.png', 'karma', vopnet)
        nrm_node = vopnet.node('Brick_Normal')
        self.assertIsNotNone(nrm_node)
        self.assertEqual(nrm_node.parm('signature').evalAsString(), 'vector3')
        self.assertEqual(nrm_node.outputDataTypes(), ('vector',))
        self.assertEqual(nrm_node.parm('filecolorspace').evalAsString(), 'Raw')

        nm_nodes = [c for c in vopnet.children() if c.type().name().startswith('mtlxnormalmap')]
        self.assertEqual(len(nm_nodes), 1)
        nm = nm_nodes[0]
        self.assertEqual(nm.input(0), nrm_node)
        self.assertIsNotNone(nm.parm('karma_mikkt'))
        self.assertEqual(nm.parm('karma_mikkt').evalAsInt(), 1)

    def test_load_pbr_into_shader_network_mtlximage_and_mikkt_normalmap(self):
        vopnet = self.matnet.createNode('subnet', 'shader_drop_net')
        chosen = [
            ('basecolor', 'Base Color', 'C:/tex/wood_basecolor.png'),
            ('roughness', 'Roughness', 'C:/tex/wood_roughness.png'),
            ('ao', 'AO', 'C:/tex/wood_ao.png'),
            ('normal', 'Normal', 'C:/tex/wood_normal.png'),
        ]
        entry = AssetEntry(name='Wood', asset_type='pbr', folder_path='C:/tex', metadata={})

        with mock.patch('soul_asset_browser.asset_loader._network_editor_pwd', return_value=vopnet), \
             mock.patch('soul_asset_browser.asset_loader._active_network_editor', return_value=None), \
             mock.patch('soul_asset_browser.libraries.user.ordered_pbr_maps', return_value=chosen), \
             mock.patch.object(self.loader, '_prompt_pbr_map_choice', return_value=chosen), \
             mock.patch.object(self.loader, '_prompt_pbr_node_type', return_value='mtlximage'):
            self.loader._load_pbr(entry, 'Karma', use_absolute=True)

        bc = vopnet.node('Wood_basecolor')
        rg = vopnet.node('Wood_roughness')
        ao = vopnet.node('Wood_ao')
        nrm = vopnet.node('Wood_normal')
        self.assertEqual(bc.parm('signature').evalAsString(), 'color3')
        self.assertEqual(bc.outputDataTypes(), ('color',))
        self.assertEqual(bc.parm('filecolorspace').evalAsString(), 'srgb_tx')
        self.assertIn(rg.parm('signature').evalAsString(), ('default', 'float'))
        self.assertEqual(rg.outputDataTypes(), ('float',))
        self.assertEqual(rg.parm('filecolorspace').evalAsString(), 'Raw')
        self.assertIn(ao.parm('signature').evalAsString(), ('default', 'float'))
        self.assertEqual(ao.outputDataTypes(), ('float',))
        self.assertEqual(ao.parm('filecolorspace').evalAsString(), 'Raw')
        self.assertEqual(nrm.parm('signature').evalAsString(), 'vector3')
        self.assertEqual(nrm.outputDataTypes(), ('vector',))
        self.assertEqual(nrm.parm('filecolorspace').evalAsString(), 'Raw')

        nm = vopnet.node('Wood_normal_normalmap')
        self.assertIsNotNone(nm)
        self.assertTrue(nm.type().name().startswith('mtlxnormalmap'))
        self.assertEqual(nm.input(0), nrm)
        self.assertIsNotNone(nm.parm('karma_mikkt'))
        self.assertEqual(nm.parm('karma_mikkt').evalAsInt(), 1)


if __name__ == '__main__':
    unittest.main()
