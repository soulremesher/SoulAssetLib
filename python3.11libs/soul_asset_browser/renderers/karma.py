import contextlib
import re

import hou

from .base import (MaterialBuilder, classify_packed_red, _set_parm, _SSS_RADIUS,
                   _SCALAR_PARAM_MAP_OPENPBR, _COLOR_PARAM_MAP_OPENPBR,
                   tex_node_name, configure_mtlx_normalmap_mikkt)
from typing import Dict, Optional, Tuple, Any

# -----------------------------------------------------------------------
# Channel suffix → (mtlxstandard_surface input index, is_srgb, signature)
# Indices sourced from Karma subnet scan of GSG material.
# -----------------------------------------------------------------------
# Scalar params from gsgm standard_surface metadata → mtlxstandard_surface parm names
_SCALAR_PARAM_MAP: Dict[str, str] = {
    'base':              'base',
    'diffuse_roughness': 'diffuse_roughness',
    'specular':          'specular',
    'specular_IOR':      'specular_IOR',
    'specular_roughness':'specular_roughness',
    'thin_walled':       'thin_walled',
    'transmission':      'transmission',
    'subsurface':        'subsurface',
    'subsurface_scale':  'subsurface_scale',
    'subsurface_anisotropy': 'subsurface_anisotropy',
    'sheen':             'sheen',
    'sheen_roughness':   'sheen_roughness',
    'metalness':         'metalness',
    'coat':              'coat',
    'coat_roughness':    'coat_roughness',
    'coat_IOR':          'coat_IOR',
    'transmission_depth':        'transmission_depth',
    'transmission_dispersion':   'transmission_dispersion',
    'transmission_extra_roughness': 'transmission_extra_roughness',
    'specular_anisotropy': 'specular_anisotropy',
    'specular_rotation':   'specular_rotation',
    'thin_film_thickness': 'thin_film_thickness',
    'thin_film_IOR':       'thin_film_IOR',
}

_COLOR_PARAM_MAP: Dict[str, str] = {
    'opacity':           'opacity',
    'base_color':         'base_color',
    'specular_color':     'specular_color',
    'transmission_color': 'transmission_color',
    'transmission_scatter': 'transmission_scatter',
    'subsurface_color':   'subsurface_color',
    'sheen_color':        'sheen_color',
    'coat_color':         'coat_color',
    'subsurface_radius':  'subsurface_radius',
}

_CHANNEL_MAP: Dict[str, tuple] = {
    'basecolor':        (1,  True,  'color3'),
    'diffuse':          (1,  True,  'color3'),
    'albedo':           (1,  True,  'color3'),
    'col':              (1,  True,  'color3'),
    'roughness':        (6,  False, 'float'),
    'metalness':        (3,  False, 'float'),
    'metallic':         (3,  False, 'float'),
    'specular':         (4,  False, 'float'),
    'glossiness':       (6,  False, 'float'),
    'opacity':          (38, False, 'float'),
    'alpha':            (38, False, 'float'),
    'mask':             (38, False, 'float'),
    'emissive':         (37, True,  'color3'),
    'emission':         (37, True,  'color3'),
    'sheencolor':       (23, True,  'color3'),
    'sheenopacity':     (22, False, 'float'),
    'sheenroughness':   (24, False, 'float'),
    'scatteringweight': (17, False, 'float'),
    'translucency':     (18, True,  'color3'),
    'transmission':     (11, True,  'color3'),
    'anisotropylevel':  (8,  False, 'float'),
    'anisotropyangle':  (9,  False, 'float'),
    'coatcolor':        (26, True,  'color3'),
    'coatweight':       (25, False, 'float'),
    'coatroughness':    (27, False, 'float'),
}


# -----------------------------------------------------------------------
# OpenPBR variant — mtlxopen_pbr_surface. Indices verified against a live
# node's inputNames(). 'fuzz_*' replaces sheen; opacity is scalar
# (geometry_opacity); normal goes to geometry_normal at index 37.
# -----------------------------------------------------------------------
_CHANNEL_MAP_OPENPBR: Dict[str, tuple] = {
    'basecolor':        (1,  True,  'color3'),
    'diffuse':          (1,  True,  'color3'),
    'albedo':           (1,  True,  'color3'),
    'col':              (1,  True,  'color3'),
    'roughness':        (6,  False, 'float'),
    'metalness':        (3,  False, 'float'),
    'metallic':         (3,  False, 'float'),
    'specular':         (4,  False, 'float'),
    'glossiness':       (6,  False, 'float'),
    'opacity':          (35, False, 'float'),
    'alpha':            (35, False, 'float'),
    'mask':             (35, False, 'float'),
    'emissive':         (34, True,  'color3'),
    'emission':         (34, True,  'color3'),
    'sheencolor':       (22, True,  'color3'),
    'sheenopacity':     (21, False, 'float'),
    'sheenroughness':   (23, False, 'float'),
    'scatteringweight': (16, False, 'float'),
    'translucency':     (17, True,  'color3'),
    'transmission':     (10, True,  'color3'),
    'anisotropylevel':  (8,  False, 'float'),
    # anisotropyangle: dropped — see auxiliary mtlxopen_pbr_anisotropy if ever needed.
    'coatcolor':        (25, True,  'color3'),
    'coatweight':       (24, False, 'float'),
    'coatroughness':    (26, False, 'float'),
}

_CHANNEL_LABELS: Dict[str, str] = {
    'basecolor': 'Base Color',
    'diffuse': 'Diffuse',
    'albedo': 'Albedo',
    'roughness': 'Roughness',
    'normal': 'Normal',
    'nor': 'Normal',
    'bump': 'Bump',
    'metallic': 'Metallic',
    'metalness': 'Metalness',
    'displacement': 'Displacement',
    'height': 'Height',
    'disp': 'Displacement',
    'opacity': 'Opacity',
    'alpha': 'Alpha',
    'ao': 'Ambient Occlusion',
    'ambient_occlusion': 'Ambient Occlusion',
    'ambientocclusion': 'Ambient Occlusion',
    'emission': 'Emission',
    'emissive': 'Emissive',
    'arm': 'ARM',
    'orm': 'ORM',
    'rma': 'RMA',
    'mr': 'Metallic Roughness',
    'mr_packed': 'Metallic Roughness',
    'roughness_ort': 'ORT',
    'translucency': 'Translucency',
    'transmission': 'Transmission',
    'sss': 'Subsurface',
    'specular': 'Specular',
    'puzzlematte': 'Puzzlematte',
}

def apply_mtlx_builder_parms(subnet, karma=False) -> None:
    import voptoolutils
    if subnet.parm('tabmenumask') is not None:
        return
    existing = subnet.parmTemplateGroup().entries()
    voptoolutils._addMtlSubnetParms(
        subnet,
        menu_mask=voptoolutils.KARMAMTLX_TAB_MASK if karma else voptoolutils.MTLX_TAB_MASK,
        render_context='kma' if karma else 'mtlx',
        folder_label='Karma Material Builder' if karma else 'MaterialX Builder')
    if existing:
        group = subnet.parmTemplateGroup()
        folder = group.find('folder1')
        group.remove('folder1')
        group.insertBefore(existing[0], folder)
        subnet.setParmTemplateGroup(group)


class KarmaBuilder(MaterialBuilder):

    def __init__(self, pure_mtlx=False):
        self.pure_mtlx = pure_mtlx

    @property
    def renderer_name(self) -> str:
        return 'Karma'

    def connect_base_color(self, builder, source, source_output=0):
        """A palette's LOP container is a bare material subnet, so the surface
        shader — and the output that publishes it — are created here, not found."""
        shader = None
        output = None
        for child in builder.children():
            tn = child.type().name()
            if tn in ('mtlxstandard_surface', 'mtlxopen_pbr_surface'):
                shader = child
            elif tn == 'suboutput':
                output = child
        if shader is None:
            shader = builder.createNode('mtlxstandard_surface', 'mtlxstandard_surface')
        if output is None:
            output = builder.createNode('suboutput', 'Material_Outputs_and_AOVs')
        try:
            output.setName('Material_Outputs_and_AOVs')
            output.parm('name1').set('surface')
        except Exception:
            pass
        output.setInput(0, shader, 0)
        shader.setNamedInput('base_color', source, source_output)
        return shader

    @MaterialBuilder.suspend_viewport_updates
    def build_material(
        self,
        name: str,
        texture_files: Dict[str, str],
        params: Optional[Dict] = None,
        parent=None,
    ):
        node_name = re.sub(r'[^A-Za-z0-9_]', '_', name)

        from ..asset_loader import resolve_material_parent
        parent = resolve_material_parent(parent)

        openpbr = (params or {}).get('material_type', 'openpbr') == 'openpbr'
        if openpbr and hou.nodeType(hou.vopNodeTypeCategory(), 'mtlxopen_pbr_surface') is None:
            openpbr = False
        shader_type = 'mtlxopen_pbr_surface' if openpbr else 'mtlxstandard_surface'
        self._require_node_type(parent, shader_type, 'Karma')

        subnet = parent.createNode('subnet', node_name)
        self._auto_place(parent, subnet)
        with contextlib.suppress(Exception):
            subnet.setShaderLanguageName('MaterialX')
        # The subnet needs its material flag on so Solaris (materiallibrary LOP)
        # and matnet contexts both recognise it as a material. RS builders get
        # this automatically; a plain subnet does not.
        with contextlib.suppress(Exception):
            subnet.setMaterialFlag(True)

        subnet.node('subinput1').setName('inputs')
        if self.pure_mtlx:
            subnet.node('suboutput1').destroy()
            output = subnet.createNode('subnetconnector', 'surface_output')
            output.setParms({'parmname': 'surface', 'parmlabel': 'Surface',
                             'parmtype': 24, 'connectorkind': 1, 'useasparmdefiner': 0})
        else:
            output = next((child for child in subnet.children()
                           if child.type().name() == 'suboutput'), None)
            if output is None:
                output = subnet.createNode('suboutput', 'Material_Outputs_and_AOVs')
            with contextlib.suppress(Exception):
                output.setName('Material_Outputs_and_AOVs')
                output.parm('name1').set('surface')

        # Material properties node → properties slot [2]
        if not self.pure_mtlx:
            mat_props = subnet.createNode('kma_material_properties', 'material_properties')
            with contextlib.suppress(Exception):
                output.setInput(2, mat_props, 0)

        # Material-type dispatch: pick shader + matching maps, plus the indices
        # that differ between Standard and OpenPBR for the same logical role.
        if openpbr:
            shader_type    = 'mtlxopen_pbr_surface'
            channel_map    = _CHANNEL_MAP_OPENPBR
            scalar_map     = _SCALAR_PARAM_MAP_OPENPBR
            color_map      = _COLOR_PARAM_MAP_OPENPBR
            roughness_idx  = 6
            normal_idx     = 37
            basecolor_idx  = 1
            ss_color_idx   = 17
            ss_weight_idx  = 16
            ss_weight_parm = 'subsurface_weight'
            ss_radius_parm = 'subsurface_radius'
        else:
            shader_type    = 'mtlxstandard_surface'
            channel_map    = _CHANNEL_MAP
            scalar_map     = _SCALAR_PARAM_MAP
            color_map      = _COLOR_PARAM_MAP
            roughness_idx  = 6
            normal_idx     = 40
            basecolor_idx  = 1
            ss_color_idx   = 18
            ss_weight_idx  = 17
            ss_weight_parm = 'subsurface'
            ss_radius_parm = 'subsurface_scale'

        # Main shader
        shader = subnet.createNode(shader_type, shader_type)
        output.setInput(0, shader, 0)
        disp_node = subnet.createNode('mtlxdisplacement', 'mtlxdisplacement')
        if self.pure_mtlx:
            disp_output = subnet.createNode('subnetconnector', 'displacement_output')
            disp_output.setParms({'parmname': 'displacement',
                                  'parmlabel': 'Displacement', 'parmtype': 25,
                                  'connectorkind': 1, 'useasparmdefiner': 0})
            disp_output.setInput(0, disp_node, 0)
        else:
            output.setInput(1, disp_node, 0)
            _set_parm(output, 'name2', 'displacement')

        nm_strength = (params or {}).get('normal_map', {}).get('strength') if params else None

        tex_node_type = (params or {}).get('tex_node_type', 'mtlximage')
        uv_mode = (params or {}).get('uv_mode', 'uv')
        if tex_node_type == 'kma_hextiled_triplanar':
            uv_mode = 'triplanar'

        is_hextile = tex_node_type in ('kma_hextiled_texture', 'kma_hextiled_triplanar')
        is_triplanar = tex_node_type == 'kma_hextiled_triplanar'

        hextile_parm_nodes: Dict[str, Any] = {}
        if is_hextile:
            if is_triplanar:
                hextile_parm_nodes['blend'] = self._create_float_parm_node(
                    subnet, 'triplanar_blend', 'Triplanar Blend', 0.02, 0.0, 1.0
                )
            hextile_parm_nodes['size'] = self._create_float_parm_node(
                subnet, 'hextile_size', 'Hex Tile Size', 1.0, 0.01, 10.0
            )
            hextile_parm_nodes['scale'] = self._create_float_parm_node(
                subnet, 'hextile_scale', 'Hex Tile Scale', 1.0, 0.01, 10.0
            )
            hextile_parm_nodes['contrast_falloff'] = self._create_float_parm_node(
                subnet, 'hextile_falloff', 'Hex Tile Falloff', 0.6, 0.0, 1.0
            )
            hextile_parm_nodes['contrast'] = self._create_float_parm_node(
                subnet, 'hextile_contrast', 'Hex Tile Contrast', 0.5, 0.0, 1.0
            )
            hextile_parm_nodes['rot'] = self._create_float_parm_node(
                subnet, 'hextile_rot', 'Hex Tile Rotation', 0.0, -180.0, 180.0
            )
            hextile_parm_nodes['rand_rot'] = self._create_float_parm_node(
                subnet, 'hextile_rand_rot', 'Random Rotation', 0.5, 0.0, 1.0
            )
            hextile_parm_nodes['rand_scale'] = self._create_float_parm_node(
                subnet, 'hextile_rand_scale', 'Random Scale', 0.0, 0.0, 1.0
            )
            hextile_parm_nodes['weightexp'] = self._create_float_parm_node(
                subnet, 'hextile_weightexp', 'Weight Exp', 7.0, 0.1, 20.0
            )
            hextile_parm_nodes['seed'] = self._create_float_parm_node(
                subnet, 'hextile_seed', 'Seed', 0.0, 0.0, 100.0
            )

        # UV Rotation Primvar (0..1 primvar remapped to 0..360 degrees for UV & Hex Tiling)
        use_rot_primvar_toggle = self._create_toggle_parm_node(
            subnet, 'use_rotation_primvar', 'Use Rotation Primvar', 0
        )
        rot_primvar_name_pn = self._create_string_parm_node(
            subnet, 'rotation_primvar_name', 'Rotation Primvar Name', 'tangentfield'
        )
        rot_primvar = self._create_primvar_reader(
            subnet, 'rotation_primvar', 'float', rot_primvar_name_pn, 0.0
        )
        rot_primvar_remap = subnet.createNode('mtlxrange', 'rotation_primvar_remap')
        with contextlib.suppress(Exception):
            rot_primvar_remap.parm('signature').set('default')
        rot_primvar_remap.setInput(0, rot_primvar, 0)
        rot_primvar_remap.parm('inlow').set(0.0)
        rot_primvar_remap.parm('inhigh').set(1.0)
        rot_primvar_remap.parm('outlow').set(0.0)
        rot_primvar_remap.parm('outhigh').set(360.0)
        rot_primvar_remap.parm('doclamp').set(0)

        rot_primvar_zero = subnet.createNode('mtlxconstant', 'rotation_primvar_zero')
        rot_primvar_zero.parm('value').set(0.0)

        rot_primvar_sw = subnet.createNode('mtlxswitch', 'rotation_primvar_switch')
        with contextlib.suppress(Exception):
            rot_primvar_sw.parm('signature').set('floatI')
        rot_primvar_sw.setInput(0, rot_primvar_zero, 0)
        rot_primvar_sw.setInput(1, rot_primvar_remap, 0)
        with contextlib.suppress(Exception):
            rot_primvar_sw.setNamedInput('which', use_rot_primvar_toggle, 0)
        if callable(getattr(rot_primvar_sw, 'inputs', None)):
            with contextlib.suppress(Exception):
                if rot_primvar_sw.inputs() and len(rot_primvar_sw.inputs()) <= 10:
                    rot_primvar_sw.setInput(10, use_rot_primvar_toggle, 0)

        if is_hextile and 'rot' in hextile_parm_nodes:
            hextile_rot_add = subnet.createNode('mtlxadd', 'hextile_rot_add')
            with contextlib.suppress(Exception):
                hextile_rot_add.parm('signature').set('float')
            hextile_rot_add.setInput(0, hextile_parm_nodes['rot'], 0)
            hextile_rot_add.setInput(1, rot_primvar_sw, 0)
            hextile_parm_nodes['__rot_node'] = hextile_rot_add

        if is_triplanar:
            rest_pos_fb = subnet.createNode('mtlxposition', 'rest_pos_fallback')
            with contextlib.suppress(Exception):
                rest_pos_fb.parm('space').set('object')
            rest_pos = subnet.createNode('mtlxgeompropvalue', 'rest_position')
            with contextlib.suppress(Exception):
                rest_pos.parm('signature').set('vector3')
                rest_pos.parm('geomprop').set('rest')
            rest_pos.setInput(1, rest_pos_fb, 0)

            rest_nrm_fb = subnet.createNode('mtlxnormal', 'rest_nrm_fallback')
            with contextlib.suppress(Exception):
                rest_nrm_fb.parm('space').set('object')
            rest_nrm = subnet.createNode('mtlxgeompropvalue', 'rest_normal')
            with contextlib.suppress(Exception):
                rest_nrm.parm('signature').set('vector3')
                rest_nrm.parm('geomprop').set('rnml')
            rest_nrm.setInput(1, rest_nrm_fb, 0)

            hextile_parm_nodes['__position_node'] = rest_pos
            hextile_parm_nodes['__normal_node'] = rest_nrm

        # UV place2d transform node
        transform = None
        if uv_mode != 'triplanar':
            texcoord = subnet.createNode('mtlxtexcoord', 'texcoord')
            try:
                texcoord.parm('signature').set('vector2')
                texcoord.parm('index').set(0)
            except Exception:
                pass
            transform = subnet.createNode('mtlxplace2d', 'transform')
            transform.setInput(0, texcoord, 0)

        bump_mode = (params or {}).get('bump_mode', 'normal_substitute')

        # Fab's fbx plant exports store base colour linear — see _entry_build_params.
        basecolor_cs = ('lin_rec709' if (params or {}).get('basecolor_linear') else '')

        # Resolve map paths from texture_files (normalize keys)
        tf = {k.lower(): v for k, v in texture_files.items()}
        bc_path = tf.get('basecolor') or tf.get('diffuse') or tf.get('albedo') or tf.get('col') or ''
        ao_path = tf.get('ao') or tf.get('ambientocclusion') or tf.get('ambient_occlusion') or tf.get('occlusion') or ''
        r_path  = tf.get('roughness') or tf.get('rough') or ''
        m_path  = tf.get('metallic') or tf.get('metalness') or tf.get('metal') or ''
        n_path  = tf.get('normal') or tf.get('nor') or ''
        bump_path = tf.get('bump') or ''
        disp_path = tf.get('displacement') or tf.get('height') or tf.get('disp') or ''
        op_path = tf.get('opacity') or tf.get('alpha') or tf.get('mask') or ''
        arm_path = tf.get('arm') or tf.get('orm') or tf.get('rma') or ''
        ort_path = tf.get('roughness_ort') or ''

        parm_nodes: Dict[str, Any] = {}
        ramp_nodes: Dict[str, Any] = {}

        # Helper to set shader inputs safely by name or index
        def _set_shader_in(s_name, in_node, out_idx=0):
            if shader is None or in_node is None:
                return False
            try:
                s_idx = shader.inputIndex(s_name)
                if s_idx >= 0:
                    shader.setInput(s_idx, in_node, out_idx)
                    return True
            except Exception:
                pass
            return False

        # If ARM map is present, set up ARM texture and splitter
        arm_splitter = None
        if arm_path:
            arm_pn = self._create_texture_parm_node(subnet, 'arm', arm_path)
            parm_nodes['arm'] = arm_pn
            arm_tex = self._make_texture_node(
                subnet, 'arm', arm_path, is_srgb=False, signature='color3',
                node_type=tex_node_type, transform=transform, parm_node=arm_pn,
                hextile_parm_nodes=hextile_parm_nodes
            )
            arm_splitter = subnet.createNode('mtlxseparate3c', 'arm_splitter')
            arm_splitter.setInput(0, arm_tex, 0)

        # If SpeedTree ORT map is present, set up ORT texture and splitter
        ort_splitter = None
        if ort_path:
            ort_pn = self._create_texture_parm_node(subnet, 'roughness_ort', ort_path)
            parm_nodes['roughness_ort'] = ort_pn
            ort_tex = self._make_texture_node(
                subnet, 'roughness', ort_path, is_srgb=False, signature='color3',
                node_type=tex_node_type, transform=transform, parm_node=ort_pn,
                hextile_parm_nodes=hextile_parm_nodes
            )
            ort_splitter = subnet.createNode('mtlxseparate3c', 'ort_splitter')
            ort_splitter.setInput(0, ort_tex, 0)

        # ===================================================================
        # SECTION 1: Base Color
        # ===================================================================
        bc_has_tex = bool(bc_path)
        basecolor_pn = self._create_texture_parm_node(subnet, 'basecolor', bc_path)
        parm_nodes['basecolor'] = basecolor_pn
        use_bc_toggle = self._create_toggle_parm_node(
            subnet, 'use_basecolor_texture', 'Use Base Color Texture', 1 if bc_has_tex else 0
        )
        bc_default = (1.0, 1.0, 1.0) if bc_has_tex else (0.8, 0.8, 0.8)
        bc_color_pn = self._create_color_parm_node(subnet, 'base_color', 'Base Color', bc_default)
        bc_weight_pn = self._create_float_parm_node(subnet, 'base_weight', 'Base Weight', 1.0, 0.0, 1.0)
        bc_diff_rough_pn = self._create_float_parm_node(subnet, 'base_diffuse_roughness', 'Diffuse Roughness', 0.0, 0.0, 1.0)
        use_bc_ramp_toggle = self._create_toggle_parm_node(subnet, 'use_basecolor_ramp', 'Use Base Color Ramp', 0)
        use_color_primvar_toggle = self._create_toggle_parm_node(
            subnet, 'use_color_primvar', 'Use Color Primvar', 0
        )
        color_primvar_name_pn = self._create_string_parm_node(
            subnet, 'color_primvar_name', 'Color Primvar Name', 'displayColor'
        )
        color_primvar = self._create_primvar_reader(
            subnet, 'color_primvar', 'color3', color_primvar_name_pn, (1.0, 1.0, 1.0)
        )
        bc_hue_pn = self._create_float_parm_node(subnet, 'basecolor_hue', 'Hue', 0.0, -180.0, 180.0)
        bc_sat_pn = self._create_float_parm_node(subnet, 'basecolor_saturation', 'Saturation', 1.0, 0.0, 5.0)
        bc_gamma_pn = self._create_float_parm_node(subnet, 'basecolor_gamma', 'Gamma', 1.0, 0.01, 5.0)
        bc_contrast_pn = self._create_float_parm_node(subnet, 'basecolor_contrast', 'Contrast', 1.0, 0.0, 5.0)
        bc_exp_pn = self._create_float_parm_node(subnet, 'basecolor_exposure', 'Exposure', 0.0, -10.0, 10.0)
        bc_gain_pn = self._create_float_parm_node(subnet, 'basecolor_gain', 'Gain', 1.0, 0.0, 5.0)
        bc_lift_pn = self._create_float_parm_node(subnet, 'basecolor_lift', 'Lift', 0.0, -1.0, 1.0)

        basecolor_tex = self._make_texture_node(
            subnet, 'basecolor', bc_path, is_srgb=True, signature='color3',
            node_type=tex_node_type, colorspace_override=basecolor_cs,
            transform=transform, parm_node=basecolor_pn,
            hextile_parm_nodes=hextile_parm_nodes
        )

        # Base color ramp remap:
        # Convert texture color -> scalar luminance via mtlxluminance + mtlxseparate3c -> kma_rampconst
        bc_ramp_lum = subnet.createNode('mtlxluminance', 'basecolor_lum')
        with contextlib.suppress(Exception):
            bc_ramp_lum.parm('signature').set('color3')
        bc_ramp_lum.setInput(0, basecolor_tex, 0)

        bc_ramp_sep = subnet.createNode('mtlxseparate3c', 'basecolor_lum_sep')
        bc_ramp_sep.setInput(0, bc_ramp_lum, 0)

        bc_ramp = subnet.createNode('kma_rampconst', 'basecolor_rampc')
        with contextlib.suppress(Exception):
            bc_ramp.parm('signature').set('color')
        bc_ramp.setInput(0, bc_ramp_sep, 0)
        ramp_nodes['basecolor_ramp'] = bc_ramp

        # Switch between raw texture (slot 1 / index 0) and ramp-remapped texture (slot 2 / index 1)
        bc_ramp_sw = subnet.createNode('mtlxswitch', 'basecolor_ramp_switch')
        with contextlib.suppress(Exception):
            bc_ramp_sw.parm('signature').set('color3I')
        bc_ramp_sw.setInput(0, basecolor_tex, 0)
        bc_ramp_sw.setInput(1, bc_ramp, 0)
        try:
            bc_ramp_sw.setNamedInput('which', use_bc_ramp_toggle, 0)
        except Exception:
            bc_ramp_sw.setInput(10, use_bc_ramp_toggle, 0)

        # Texture/Ramp path: multiply by Color Primvar (e.g. displayColor)
        bc_primvar_mult = subnet.createNode('mtlxmultiply', 'basecolor_primvar_mult')
        with contextlib.suppress(Exception):
            bc_primvar_mult.parm('signature').set('color3')
        bc_primvar_mult.setInput(0, bc_ramp_sw, 0)
        bc_primvar_mult.setInput(1, color_primvar, 0)

        bc_primvar_sw = subnet.createNode('mtlxswitch', 'basecolor_primvar_switch')
        with contextlib.suppress(Exception):
            bc_primvar_sw.parm('signature').set('color3I')
        bc_primvar_sw.setInput(0, bc_ramp_sw, 0)
        bc_primvar_sw.setInput(1, bc_primvar_mult, 0)
        try:
            bc_primvar_sw.setNamedInput('which', use_color_primvar_toggle, 0)
        except Exception:
            bc_primvar_sw.setInput(10, use_color_primvar_toggle, 0)

        # Constant base_color path: multiply by Color Primvar if enabled
        bc_const_primvar_mult = subnet.createNode('mtlxmultiply', 'basecolor_const_primvar_mult')
        with contextlib.suppress(Exception):
            bc_const_primvar_mult.parm('signature').set('color3')
        bc_const_primvar_mult.setInput(0, bc_color_pn, 0)
        bc_const_primvar_mult.setInput(1, color_primvar, 0)

        bc_const_sw = subnet.createNode('mtlxswitch', 'basecolor_const_primvar_switch')
        with contextlib.suppress(Exception):
            bc_const_sw.parm('signature').set('color3I')
        bc_const_sw.setInput(0, bc_color_pn, 0)
        bc_const_sw.setInput(1, bc_const_primvar_mult, 0)
        try:
            bc_const_sw.setNamedInput('which', use_color_primvar_toggle, 0)
        except Exception:
            bc_const_sw.setInput(10, use_color_primvar_toggle, 0)

        # Multiply base_color by the texture / ramp-remapped / primvar texture:
        # If use_basecolor_ramp is ON: multiplies base_color by the ramp (remapping a BW texture to color and scaling by base_color)
        # If use_basecolor_ramp is OFF: multiplies base_color by the raw texture (tinting/scaling the texture)
        bc_mult = subnet.createNode('mtlxmultiply', 'basecolor_mult')
        with contextlib.suppress(Exception):
            bc_mult.parm('signature').set('color3')
        bc_mult.setInput(0, bc_primvar_sw, 0)
        bc_mult.setInput(1, bc_color_pn, 0)

        bc_tex_strength_pn = self._create_float_parm_node(
            subnet, 'basecolor_tex_strength', 'Texture Strength', 1.0, 0.0, 1.0
        )
        bc_tex_strength_mix = subnet.createNode('mtlxmix', 'basecolor_tex_strength_mix')
        with contextlib.suppress(Exception):
            bc_tex_strength_mix.parm('signature').set('color3')
        bc_tex_strength_mix.setInput(0, bc_mult, 0)      # fg (mix=1): full texture * vertex color
        bc_tex_strength_mix.setInput(1, bc_const_sw, 0)  # bg (mix=0): vertex color / base_color only
        bc_tex_strength_mix.setInput(2, bc_tex_strength_pn, 0)

        # Switch between constant base_color path (0) when texture is disabled, and blended texture (1)
        bc_switch = subnet.createNode('mtlxswitch', 'basecolor_switch')
        with contextlib.suppress(Exception):
            bc_switch.parm('signature').set('color3I')
        bc_switch.setInput(0, bc_const_sw, 0)
        bc_switch.setInput(1, bc_tex_strength_mix, 0)
        try:
            bc_switch.setNamedInput('which', use_bc_toggle, 0)
        except Exception:
            bc_switch.setInput(10, use_bc_toggle, 0)

        # Color correct (hue, saturation, gamma, contrast, exposure, gain, lift)
        bc_cc = subnet.createNode('mtlxcolorcorrect', 'basecolor_colorcorrect')
        bc_cc.setInput(0, bc_switch, 0)
        try:
            bc_cc.setNamedInput('hue', bc_hue_pn, 0)
            bc_cc.setNamedInput('saturation', bc_sat_pn, 0)
            bc_cc.setNamedInput('gamma', bc_gamma_pn, 0)
            bc_cc.setNamedInput('contrast', bc_contrast_pn, 0)
            bc_cc.setNamedInput('exposure', bc_exp_pn, 0)
            bc_cc.setNamedInput('gain', bc_gain_pn, 0)
            bc_cc.setNamedInput('lift', bc_lift_pn, 0)
        except Exception:
            pass

        # ===================================================================
        # SECTION 2: Roughness
        # ===================================================================
        r_has_tex = bool(r_path) or (arm_splitter is not None and not r_path) or (ort_splitter is not None and not r_path)
        roughness_pn = self._create_texture_parm_node(subnet, 'roughness', r_path)
        parm_nodes['roughness'] = roughness_pn
        use_r_toggle = self._create_toggle_parm_node(
            subnet, 'use_roughness_texture', 'Use Roughness Texture', 1 if r_has_tex else 0
        )
        r_const_pn = self._create_float_parm_node(
            subnet, 'specular_roughness', 'Roughness', 0.3, 0.0, 1.0
        )
        roughness_scale = self._create_float_parm_node(
            subnet, 'roughness_scale', 'Roughness Scale', 1.0, 0.0, 5.0
        )
        use_r_ramp_toggle = self._create_toggle_parm_node(
            subnet, 'use_roughness_ramp', 'Use Roughness Ramp', 0
        )
        use_r_primvar_toggle = self._create_toggle_parm_node(
            subnet, 'use_roughness_primvar', 'Use Roughness Primvar', 0
        )
        r_primvar_name_pn = self._create_string_parm_node(
            subnet, 'roughness_primvar_name', 'Roughness Primvar Name', 'roughness'
        )
        r_primvar = self._create_primvar_reader(
            subnet, 'roughness_primvar', 'float', r_primvar_name_pn, 1.0
        )
        r_aniso_pn = self._create_float_parm_node(
            subnet, 'specular_roughness_anisotropy', 'Roughness Anisotropy', 0.0, 0.0, 1.0
        )

        roughness_tex = self._make_texture_node(
            subnet, 'roughness', r_path, is_srgb=False, signature='float',
            node_type=tex_node_type, transform=transform, parm_node=roughness_pn,
            hextile_parm_nodes=hextile_parm_nodes
        )
        r_mult = subnet.createNode('mtlxmultiply', 'roughness_mult')
        try:
            r_mult.parm('signature').set('float')
        except Exception:
            pass
        if ort_splitter is not None and not r_path:
            r_mult.setInput(0, ort_splitter, 1)  # G channel of ORT
        elif arm_splitter is not None and not r_path:
            r_mult.setInput(0, arm_splitter, 1)  # G channel of ARM
        else:
            r_mult.setInput(0, roughness_tex, 0)
        r_mult.setInput(1, roughness_scale, 0)

        # Texture path: multiply r_mult (texture * scale) by roughness_primvar BEFORE the ramp
        r_primvar_mult = subnet.createNode('mtlxmultiply', 'roughness_primvar_mult')
        with contextlib.suppress(Exception):
            r_primvar_mult.parm('signature').set('float')
        r_primvar_mult.setInput(0, r_mult, 0)
        r_primvar_mult.setInput(1, r_primvar, 0)

        r_primvar_sw = subnet.createNode('mtlxswitch', 'roughness_primvar_switch')
        with contextlib.suppress(Exception):
            r_primvar_sw.parm('signature').set('floatI')
        r_primvar_sw.setInput(0, r_mult, 0)
        r_primvar_sw.setInput(1, r_primvar_mult, 0)
        try:
            r_primvar_sw.setNamedInput('which', use_r_primvar_toggle, 0)
        except Exception:
            r_primvar_sw.setInput(10, use_r_primvar_toggle, 0)

        # Roughness ramp remap receives r_primvar_sw (primvar applied before the ramp)
        r_ramp = subnet.createNode('hmtlxrampf', 'roughness_rampf')
        r_ramp.setInput(0, r_primvar_sw, 0)
        ramp_nodes['roughness_ramp'] = r_ramp

        r_ramp_sw = subnet.createNode('mtlxswitch', 'roughness_ramp_switch')
        try:
            r_ramp_sw.parm('signature').set('floatI')
        except Exception:
            pass
        r_ramp_sw.setInput(0, r_primvar_sw, 0)
        r_ramp_sw.setInput(1, r_ramp, 0)
        try:
            r_ramp_sw.setNamedInput('which', use_r_ramp_toggle, 0)
        except Exception:
            r_ramp_sw.setInput(10, use_r_ramp_toggle, 0)

        # Constant roughness path: multiply by primvar if enabled
        r_const_primvar_mult = subnet.createNode('mtlxmultiply', 'roughness_const_primvar_mult')
        with contextlib.suppress(Exception):
            r_const_primvar_mult.parm('signature').set('float')
        r_const_primvar_mult.setInput(0, r_const_pn, 0)
        r_const_primvar_mult.setInput(1, r_primvar, 0)

        r_const_sw = subnet.createNode('mtlxswitch', 'roughness_const_primvar_switch')
        with contextlib.suppress(Exception):
            r_const_sw.parm('signature').set('floatI')
        r_const_sw.setInput(0, r_const_pn, 0)
        r_const_sw.setInput(1, r_const_primvar_mult, 0)
        try:
            r_const_sw.setNamedInput('which', use_r_primvar_toggle, 0)
        except Exception:
            r_const_sw.setInput(10, use_r_primvar_toggle, 0)

        r_switch = subnet.createNode('mtlxswitch', 'roughness_switch')
        try:
            r_switch.parm('signature').set('floatI')
        except Exception:
            pass
        r_switch.setInput(0, r_const_sw, 0)
        r_switch.setInput(1, r_ramp_sw, 0)
        try:
            r_switch.setNamedInput('which', use_r_toggle, 0)
        except Exception:
            r_switch.setInput(10, use_r_toggle, 0)

        # ===================================================================
        # SECTION 3: Metalness
        # ===================================================================
        m_has_tex = bool(m_path) or (arm_splitter is not None and not m_path)
        metalness_pn = self._create_texture_parm_node(subnet, 'metalness', m_path)
        parm_nodes['metalness'] = metalness_pn
        use_m_toggle = self._create_toggle_parm_node(
            subnet, 'use_metalness_texture', 'Use Metalness Texture', 1 if m_has_tex else 0
        )
        m_const_pn = self._create_float_parm_node(
            subnet, 'base_metalness', 'Metalness', 0.0, 0.0, 1.0
        )
        metalness_scale = self._create_float_parm_node(
            subnet, 'metalness_scale', 'Metalness Scale', 1.0, 0.0, 5.0
        )
        use_m_ramp_toggle = self._create_toggle_parm_node(
            subnet, 'use_metalness_ramp', 'Use Metalness Ramp', 0
        )
        use_m_primvar_toggle = self._create_toggle_parm_node(
            subnet, 'use_metalness_primvar', 'Use Metalness Primvar', 0
        )
        m_primvar_name_pn = self._create_string_parm_node(
            subnet, 'metalness_primvar_name', 'Metalness Primvar Name', 'metallic'
        )
        m_primvar = self._create_primvar_reader(
            subnet, 'metalness_primvar', 'float', m_primvar_name_pn, 1.0
        )

        metalness_tex = self._make_texture_node(
            subnet, 'metalness', m_path, is_srgb=False, signature='float',
            node_type=tex_node_type, transform=transform, parm_node=metalness_pn,
            hextile_parm_nodes=hextile_parm_nodes
        )
        m_mult = subnet.createNode('mtlxmultiply', 'metalness_mult')
        try:
            m_mult.parm('signature').set('float')
        except Exception:
            pass
        if arm_splitter is not None and not m_path:
            m_mult.setInput(0, arm_splitter, 2)  # B channel of ARM
        else:
            m_mult.setInput(0, metalness_tex, 0)
        m_mult.setInput(1, metalness_scale, 0)

        # Texture path: multiply m_mult (texture * scale) by metalness_primvar BEFORE the ramp
        m_primvar_mult = subnet.createNode('mtlxmultiply', 'metalness_primvar_mult')
        with contextlib.suppress(Exception):
            m_primvar_mult.parm('signature').set('float')
        m_primvar_mult.setInput(0, m_mult, 0)
        m_primvar_mult.setInput(1, m_primvar, 0)

        m_primvar_sw = subnet.createNode('mtlxswitch', 'metalness_primvar_switch')
        with contextlib.suppress(Exception):
            m_primvar_sw.parm('signature').set('floatI')
        m_primvar_sw.setInput(0, m_mult, 0)
        m_primvar_sw.setInput(1, m_primvar_mult, 0)
        try:
            m_primvar_sw.setNamedInput('which', use_m_primvar_toggle, 0)
        except Exception:
            m_primvar_sw.setInput(10, use_m_primvar_toggle, 0)

        # Metalness ramp remap receives m_primvar_sw (primvar applied before the ramp)
        m_ramp = subnet.createNode('hmtlxrampf', 'metalness_rampf')
        m_ramp.setInput(0, m_primvar_sw, 0)
        ramp_nodes['metalness_ramp'] = m_ramp

        m_ramp_sw = subnet.createNode('mtlxswitch', 'metalness_ramp_switch')
        try:
            m_ramp_sw.parm('signature').set('floatI')
        except Exception:
            pass
        m_ramp_sw.setInput(0, m_primvar_sw, 0)
        m_ramp_sw.setInput(1, m_ramp, 0)
        try:
            m_ramp_sw.setNamedInput('which', use_m_ramp_toggle, 0)
        except Exception:
            m_ramp_sw.setInput(10, use_m_ramp_toggle, 0)

        # Constant metalness path: multiply by primvar if enabled
        m_const_primvar_mult = subnet.createNode('mtlxmultiply', 'metalness_const_primvar_mult')
        with contextlib.suppress(Exception):
            m_const_primvar_mult.parm('signature').set('float')
        m_const_primvar_mult.setInput(0, m_const_pn, 0)
        m_const_primvar_mult.setInput(1, m_primvar, 0)

        m_const_sw = subnet.createNode('mtlxswitch', 'metalness_const_primvar_switch')
        with contextlib.suppress(Exception):
            m_const_sw.parm('signature').set('floatI')
        m_const_sw.setInput(0, m_const_pn, 0)
        m_const_sw.setInput(1, m_const_primvar_mult, 0)
        try:
            m_const_sw.setNamedInput('which', use_m_primvar_toggle, 0)
        except Exception:
            m_const_sw.setInput(10, use_m_primvar_toggle, 0)

        m_switch = subnet.createNode('mtlxswitch', 'metalness_switch')
        try:
            m_switch.parm('signature').set('floatI')
        except Exception:
            pass
        m_switch.setInput(0, m_const_sw, 0)
        m_switch.setInput(1, m_ramp_sw, 0)
        try:
            m_switch.setNamedInput('which', use_m_toggle, 0)
        except Exception:
            m_switch.setInput(10, use_m_toggle, 0)

        # ===================================================================
        # SECTION 4: Specular
        # ===================================================================
        spec_weight_pn = self._create_float_parm_node(subnet, 'specular_weight', 'Specular Weight', 1.0, 0.0, 1.0)
        spec_col_pn = self._create_color_parm_node(subnet, 'specular_color', 'Specular Color', (1.0, 1.0, 1.0))
        spec_ior_pn = self._create_float_parm_node(subnet, 'specular_ior', 'Index of Refraction', 1.5, 1.0, 5.0)

        # ===================================================================
        # SECTION 5: Transmission
        # ===================================================================
        trans_weight_pn = self._create_float_parm_node(subnet, 'transmission_weight', 'Transmission Weight', 0.0, 0.0, 1.0)
        trans_col_pn = self._create_color_parm_node(subnet, 'transmission_color', 'Transmission Color', (1.0, 1.0, 1.0))
        trans_depth_pn = self._create_float_parm_node(subnet, 'transmission_depth', 'Transmission Depth', 0.0, 0.0, 10.0)
        trans_scatter_pn = self._create_color_parm_node(subnet, 'transmission_scatter', 'Scatter Color', (0.0, 0.0, 0.0))
        trans_scat_aniso_pn = self._create_float_parm_node(subnet, 'transmission_scatter_anisotropy', 'Scatter Anisotropy', 0.0, -1.0, 1.0)
        trans_disp_scale_pn = self._create_float_parm_node(subnet, 'transmission_dispersion_scale', 'Dispersion Scale', 0.0, 0.0, 1.0)

        # ===================================================================
        # SECTION 6: Subsurface
        # ===================================================================
        ss_weight_pn = self._create_float_parm_node(subnet, 'subsurface_weight', 'Subsurface Weight', 0.0, 0.0, 1.0)
        ss_col_pn = self._create_color_parm_node(subnet, 'subsurface_color', 'Subsurface Color', (0.8, 0.8, 0.8))
        ss_radius_pn = self._create_float_parm_node(subnet, 'subsurface_radius', 'Radius', 1.0, 0.0, 10.0)
        ss_rad_scale_pn = self._create_color_parm_node(subnet, 'subsurface_radius_scale', 'Radius Scale', (1.0, 0.5, 0.25))
        ss_scat_aniso_pn = self._create_float_parm_node(subnet, 'subsurface_scatter_anisotropy', 'Subsurface Anisotropy', 0.0, -1.0, 1.0)

        # ===================================================================
        # SECTION 7: Coat & Fuzz
        # ===================================================================
        coat_weight_pn = self._create_float_parm_node(subnet, 'coat_weight', 'Coat Weight', 0.0, 0.0, 1.0)
        coat_col_pn = self._create_color_parm_node(subnet, 'coat_color', 'Coat Color', (1.0, 1.0, 1.0))
        coat_rough_pn = self._create_float_parm_node(subnet, 'coat_roughness', 'Coat Roughness', 0.0, 0.0, 1.0)
        coat_ior_pn = self._create_float_parm_node(subnet, 'coat_ior', 'Coat IOR', 1.6, 1.0, 5.0)
        coat_dark_pn = self._create_float_parm_node(subnet, 'coat_darkening', 'Coat Darkening', 1.0, 0.0, 1.0)

        fuzz_weight_pn = self._create_float_parm_node(subnet, 'fuzz_weight', 'Fuzz Weight', 0.0, 0.0, 1.0)
        fuzz_col_pn = self._create_color_parm_node(subnet, 'fuzz_color', 'Fuzz Color', (1.0, 1.0, 1.0))
        fuzz_rough_pn = self._create_float_parm_node(subnet, 'fuzz_roughness', 'Fuzz Roughness', 0.5, 0.0, 1.0)

        # ===================================================================
        # SECTION 8: Emission
        # ===================================================================
        em_lum_pn = self._create_float_parm_node(subnet, 'emission_luminance', 'Luminance', 0.0, 0.0, 1000.0)
        em_col_pn = self._create_color_parm_node(subnet, 'emission_color', 'Emission Color', (1.0, 1.0, 1.0))
        use_em_primvar_toggle = self._create_toggle_parm_node(
            subnet, 'use_emission_primvar', 'Use Emission Primvar', 0
        )
        em_primvar_name_pn = self._create_string_parm_node(
            subnet, 'emission_primvar_name', 'Emission Primvar Name', 'emission'
        )
        em_primvar = self._create_primvar_reader(
            subnet, 'emission_primvar', 'float', em_primvar_name_pn, 1.0
        )
        em_lum_mult = subnet.createNode('mtlxmultiply', 'emission_luminance_mult')
        with contextlib.suppress(Exception):
            em_lum_mult.parm('signature').set('float')
        em_lum_mult.setInput(0, em_lum_pn, 0)
        em_lum_mult.setInput(1, em_primvar, 0)

        em_lum_sw = subnet.createNode('mtlxswitch', 'emission_luminance_switch')
        with contextlib.suppress(Exception):
            em_lum_sw.parm('signature').set('floatI')
        em_lum_sw.setInput(0, em_lum_pn, 0)
        em_lum_sw.setInput(1, em_lum_mult, 0)
        try:
            em_lum_sw.setNamedInput('which', use_em_primvar_toggle, 0)
        except Exception:
            em_lum_sw.setInput(10, use_em_primvar_toggle, 0)

        # ===================================================================
        # SECTION 9: Geometry & Normal
        # ===================================================================
        n_has_tex = bool(n_path) or bool(bump_path)
        normal_pn = self._create_texture_parm_node(subnet, 'normal', n_path or bump_path)
        parm_nodes['normal'] = normal_pn
        use_n_toggle = self._create_toggle_parm_node(
            subnet, 'use_normal_texture', 'Use Normal Texture', 1 if n_has_tex else 0
        )
        normal_tex = self._make_texture_node(
            subnet, 'normal', n_path or bump_path, is_srgb=False, signature='vector3',
            node_type=tex_node_type, transform=transform, parm_node=normal_pn,
            hextile_parm_nodes=hextile_parm_nodes
        )

        geom_norm = subnet.createNode('mtlxnormal', 'geom_normal')

        normal_switch = subnet.createNode('mtlxswitch', 'normal_switch')
        with contextlib.suppress(Exception):
            normal_switch.parm('signature').set('vector3I')
        normal_switch.setInput(0, geom_norm, 0)

        if is_hextile:
            # Hex-tiled Karma / Triplanar computes normal internally:
            # No mtlxnormalmap node and no normal_scale parm;
            # Driven directly by the 'height' (Normal Map Height) parm on the Karma node.
            normal_height = self._create_float_parm_node(
                subnet, 'normal_height', 'Normal Map Height',
                nm_strength if nm_strength is not None else 0.1, 0.0, 5.0
            )
            h_idx = normal_tex.inputIndex('height')
            if isinstance(h_idx, int) and h_idx >= 0:
                with contextlib.suppress(Exception):
                    normal_tex.setInput(h_idx, normal_height, 0)
            with contextlib.suppress(Exception):
                normal_tex.parm('height').setExpression('ch("../normal_height")')

            normal_switch.setInput(1, normal_tex, 0)
        else:
            normal_scale = self._create_float_parm_node(
                subnet, 'normal_scale', 'Normal Scale',
                nm_strength if nm_strength is not None else 1.0, 0.0, 5.0
            )
            normalmap = subnet.createNode('mtlxnormalmap', 'normal_map')
            configure_mtlx_normalmap_mikkt(normalmap)
            normalmap.setInput(0, normal_tex, 0)
            normalmap.setInput(1, normal_scale, 0)
            normal_switch.setInput(1, normalmap, 0)

        try:
            normal_switch.setNamedInput('which', use_n_toggle, 0)
        except Exception:
            normal_switch.setInput(10, use_n_toggle, 0)

        # Opacity
        op_has_tex = bool(op_path) or (ort_splitter is not None and classify_packed_red(ort_path) == 'mask')
        op_pn = self._create_texture_parm_node(subnet, 'opacity', op_path)
        parm_nodes['opacity'] = op_pn
        use_op_toggle = self._create_toggle_parm_node(
            subnet, 'use_opacity_texture', 'Use Opacity Texture', 1 if op_has_tex else 0
        )
        op_const_pn = self._create_float_parm_node(
            subnet, 'geometry_opacity', 'Opacity', 1.0, 0.0, 1.0
        )
        use_op_ramp_toggle = self._create_toggle_parm_node(
            subnet, 'use_opacity_ramp', 'Use Opacity Ramp', 0
        )
        use_op_primvar_toggle = self._create_toggle_parm_node(
            subnet, 'use_opacity_primvar', 'Use Opacity Primvar', 0
        )
        op_primvar_name_pn = self._create_string_parm_node(
            subnet, 'opacity_primvar_name', 'Opacity Primvar Name', 'opacity'
        )
        op_primvar = self._create_primvar_reader(
            subnet, 'opacity_primvar', 'float', op_primvar_name_pn, 1.0
        )

        op_tex = self._make_texture_node(
            subnet, 'opacity', op_path, is_srgb=False, signature='float',
            node_type=tex_node_type, transform=transform, parm_node=op_pn,
            hextile_parm_nodes=hextile_parm_nodes
        )
        op_source = ort_splitter if (ort_splitter is not None and not op_path) else op_tex

        # Multiply op_source by opacity_primvar BEFORE the opacity ramp
        op_primvar_mult = subnet.createNode('mtlxmultiply', 'opacity_primvar_mult')
        with contextlib.suppress(Exception):
            op_primvar_mult.parm('signature').set('float')
        op_primvar_mult.setInput(0, op_source, 0)
        op_primvar_mult.setInput(1, op_primvar, 0)

        op_primvar_sw = subnet.createNode('mtlxswitch', 'opacity_primvar_switch')
        with contextlib.suppress(Exception):
            op_primvar_sw.parm('signature').set('floatI')
        op_primvar_sw.setInput(0, op_source, 0)
        op_primvar_sw.setInput(1, op_primvar_mult, 0)
        try:
            op_primvar_sw.setNamedInput('which', use_op_primvar_toggle, 0)
        except Exception:
            op_primvar_sw.setInput(10, use_op_primvar_toggle, 0)

        # Opacity ramp remap receives op_primvar_sw
        op_ramp = subnet.createNode('hmtlxrampf', 'opacity_rampf')
        op_ramp.setInput(0, op_primvar_sw, 0)
        ramp_nodes['opacity_ramp'] = op_ramp

        op_ramp_sw = subnet.createNode('mtlxswitch', 'opacity_ramp_switch')
        try:
            op_ramp_sw.parm('signature').set('floatI')
        except Exception:
            pass
        op_ramp_sw.setInput(0, op_primvar_sw, 0)
        op_ramp_sw.setInput(1, op_ramp, 0)
        try:
            op_ramp_sw.setNamedInput('which', use_op_ramp_toggle, 0)
        except Exception:
            op_ramp_sw.setInput(10, use_op_ramp_toggle, 0)

        # Constant opacity path: multiply by primvar if enabled
        op_const_primvar_mult = subnet.createNode('mtlxmultiply', 'opacity_const_primvar_mult')
        with contextlib.suppress(Exception):
            op_const_primvar_mult.parm('signature').set('float')
        op_const_primvar_mult.setInput(0, op_const_pn, 0)
        op_const_primvar_mult.setInput(1, op_primvar, 0)

        op_const_sw = subnet.createNode('mtlxswitch', 'opacity_const_primvar_switch')
        with contextlib.suppress(Exception):
            op_const_sw.parm('signature').set('floatI')
        op_const_sw.setInput(0, op_const_pn, 0)
        op_const_sw.setInput(1, op_const_primvar_mult, 0)
        try:
            op_const_sw.setNamedInput('which', use_op_primvar_toggle, 0)
        except Exception:
            op_const_sw.setInput(10, use_op_primvar_toggle, 0)

        op_switch = subnet.createNode('mtlxswitch', 'opacity_switch')
        try:
            op_switch.parm('signature').set('floatI')
        except Exception:
            pass
        op_switch.setInput(0, op_const_sw, 0)
        op_switch.setInput(1, op_ramp_sw, 0)
        try:
            op_switch.setNamedInput('which', use_op_toggle, 0)
        except Exception:
            op_switch.setInput(10, use_op_toggle, 0)

        # ===================================================================
        # SECTION 10: Displacement
        # ===================================================================
        disp_has_tex = bool(disp_path)
        disp_pn = self._create_texture_parm_node(subnet, 'displacement', disp_path)
        parm_nodes['displacement'] = disp_pn
        use_disp_toggle = self._create_toggle_parm_node(
            subnet, 'use_displacement_texture', 'Use Displacement Texture', 1 if disp_has_tex else 0
        )
        disp_scale = self._create_float_parm_node(
            subnet, 'displacement_scale', 'Displacement Scale', 0.01, 0.0, 1.0
        )
        use_disp_ramp_toggle = self._create_toggle_parm_node(
            subnet, 'use_displacement_ramp', 'Use Displacement Ramp', 0
        )

        disp_tex = self._make_texture_node(
            subnet, 'displacement', disp_path, is_srgb=False, signature='float',
            node_type=tex_node_type, transform=transform, parm_node=disp_pn,
            hextile_parm_nodes=hextile_parm_nodes
        )
        disp_ramp = subnet.createNode('hmtlxrampf', 'displacement_rampf')
        disp_ramp.setInput(0, disp_tex, 0)
        ramp_nodes['displacement_ramp'] = disp_ramp

        disp_ramp_sw = subnet.createNode('mtlxswitch', 'displacement_ramp_switch')
        try:
            disp_ramp_sw.parm('signature').set('floatI')
        except Exception:
            pass
        disp_ramp_sw.setInput(0, disp_tex, 0)
        disp_ramp_sw.setInput(1, disp_ramp, 0)
        try:
            disp_ramp_sw.setNamedInput('which', use_disp_ramp_toggle, 0)
        except Exception:
            disp_ramp_sw.setInput(10, use_disp_ramp_toggle, 0)

        disp_remap = subnet.createNode('mtlxremap', 'disp_remap')
        disp_remap.setInput(0, disp_ramp_sw, 0)
        with contextlib.suppress(Exception):
            disp_remap.parm('outlow').set(-1.0)
            disp_remap.parm('outhigh').set(1.0)

        disp_const = subnet.createNode('mtlxconstant', 'disp_const')
        try:
            disp_const.parm('signature').set('float')
            disp_const.parm('value').set(0.0)
        except Exception:
            pass

        disp_switch = subnet.createNode('mtlxswitch', 'disp_switch')
        try:
            disp_switch.parm('signature').set('floatI')
        except Exception:
            pass
        disp_switch.setInput(0, disp_const, 0)
        disp_switch.setInput(1, disp_remap, 0)
        try:
            disp_switch.setNamedInput('which', use_disp_toggle, 0)
        except Exception:
            disp_switch.setInput(10, use_disp_toggle, 0)

        disp_node.setInput(0, disp_switch, 0)
        disp_node.setInput(1, disp_scale, 0)

        # ===================================================================
        # SECTION 11: Ambient Occlusion (+ SP_Paint mask_rgb & Karma AO)
        # ===================================================================
        ao_has_tex = bool(ao_path) or (arm_splitter is not None and not ao_path)
        ao_pn = self._create_texture_parm_node(subnet, 'ao', ao_path)
        parm_nodes['ao'] = ao_pn
        use_ao_toggle = self._create_toggle_parm_node(
            subnet, 'use_ao_texture', 'Use AO Texture', 1 if ao_has_tex else 0
        )
        use_ao_ramp_toggle = self._create_toggle_parm_node(
            subnet, 'use_ao_ramp', 'Use AO Ramp', 0
        )
        use_ao_primvar_toggle = self._create_toggle_parm_node(
            subnet, 'use_ao_primvar', 'Use AO Primvar', 0
        )
        ao_primvar_name_pn = self._create_string_parm_node(
            subnet, 'ao_primvar_name', 'AO Primvar Name', 'ao'
        )
        ao_primvar = self._create_primvar_reader(
            subnet, 'ao_primvar', 'float', ao_primvar_name_pn, 1.0
        )
        use_sp_mask_ao_toggle = self._create_toggle_parm_node(
            subnet, 'use_sp_mask_ao', 'Use SP_Paint AO (mask_rgb.g)', 0
        )
        use_karma_ao_toggle = self._create_toggle_parm_node(
            subnet, 'use_karma_ao', 'Use Karma Raytraced AO', 0
        )
        karma_ao_dist_pn = self._create_float_parm_node(
            subnet, 'karma_ao_distance', 'AO Max Distance', 0.5, 0.01, 5.0
        )
        karma_ao_cone_pn = self._create_float_parm_node(
            subnet, 'karma_ao_coneangle', 'AO Cone Angle', 90.0, 1.0, 180.0
        )
        ao_strength_pn = self._create_float_parm_node(
            subnet, 'ao_strength', 'AO Strength', 1.0, 0.0, 1.0
        )
        ao_color_pn = self._create_color_parm_node(
            subnet, 'ao_color', 'AO Tint Color', (0.0, 0.0, 0.0)
        )

        # Shared SP_Paint mask_rgb reader: R=soulnoise, G=ao_mask, B=curvature
        sp_mask_rgb = subnet.createNode('mtlxgeompropvalue', 'sp_mask_rgb')
        with contextlib.suppress(Exception):
            sp_mask_rgb.parm('signature').set('vector3')
            sp_mask_rgb.parm('geomprop').set('mask_rgb')
            sp_mask_rgb.parm('default_vector3x').set(1.0)
            sp_mask_rgb.parm('default_vector3y').set(1.0)
            sp_mask_rgb.parm('default_vector3z').set(0.5)

        sp_mask_rgb_sep = subnet.createNode('mtlxseparate3v', 'sp_mask_rgb_sep')
        sp_mask_rgb_sep.setInput(0, sp_mask_rgb, 0)

        ao_tex = self._make_texture_node(
            subnet, 'ao', ao_path, is_srgb=False, signature='float',
            node_type=tex_node_type, transform=transform, parm_node=ao_pn,
            hextile_parm_nodes=hextile_parm_nodes
        )

        ao_const = subnet.createNode('mtlxconstant', 'ao_const')
        try:
            ao_const.parm('signature').set('float')
            ao_const.parm('value').set(1.0)
        except Exception:
            pass

        ao_source = arm_splitter if (arm_splitter is not None and not ao_path) else ao_tex

        # Always wire ao_source through ao_tex_switch so enabling use_ao_texture later works even when initialized with no map
        ao_tex_sw = subnet.createNode('mtlxswitch', 'ao_tex_switch')
        with contextlib.suppress(Exception):
            ao_tex_sw.parm('signature').set('floatI')
        ao_tex_sw.setInput(0, ao_const, 0)
        ao_tex_sw.setInput(1, ao_source, 0)
        try:
            ao_tex_sw.setNamedInput('which', use_ao_toggle, 0)
        except Exception:
            ao_tex_sw.setInput(10, use_ao_toggle, 0)

        # Multiply AO texture switch by AO Primvar
        ao_primvar_mult = subnet.createNode('mtlxmultiply', 'ao_primvar_mult')
        with contextlib.suppress(Exception):
            ao_primvar_mult.parm('signature').set('float')
        ao_primvar_mult.setInput(0, ao_tex_sw, 0)
        ao_primvar_mult.setInput(1, ao_primvar, 0)

        ao_primvar_sw = subnet.createNode('mtlxswitch', 'ao_primvar_switch')
        with contextlib.suppress(Exception):
            ao_primvar_sw.parm('signature').set('floatI')
        ao_primvar_sw.setInput(0, ao_tex_sw, 0)
        ao_primvar_sw.setInput(1, ao_primvar_mult, 0)
        try:
            ao_primvar_sw.setNamedInput('which', use_ao_primvar_toggle, 0)
        except Exception:
            ao_primvar_sw.setInput(10, use_ao_primvar_toggle, 0)

        ao_ramp = subnet.createNode('hmtlxrampf', 'ao_rampf')
        ao_ramp.setInput(0, ao_primvar_sw, 0)
        ramp_nodes['ao_ramp'] = ao_ramp

        ao_ramp_sw = subnet.createNode('mtlxswitch', 'ao_ramp_switch')
        try:
            ao_ramp_sw.parm('signature').set('floatI')
        except Exception:
            pass
        ao_ramp_sw.setInput(0, ao_primvar_sw, 0)
        ao_ramp_sw.setInput(1, ao_ramp, 0)
        try:
            ao_ramp_sw.setNamedInput('which', use_ao_ramp_toggle, 0)
        except Exception:
            ao_ramp_sw.setInput(10, use_ao_ramp_toggle, 0)

        # Multiply SP_Paint AO (mask_rgb.g) if enabled
        sp_ao_mult = subnet.createNode('mtlxmultiply', 'sp_mask_ao_mult')
        with contextlib.suppress(Exception):
            sp_ao_mult.parm('signature').set('float')
        sp_ao_mult.setInput(0, ao_ramp_sw, 0)
        sp_ao_mult.setInput(1, sp_mask_rgb_sep, 1)

        sp_ao_sw = subnet.createNode('mtlxswitch', 'sp_mask_ao_switch')
        with contextlib.suppress(Exception):
            sp_ao_sw.parm('signature').set('floatI')
        sp_ao_sw.setInput(0, ao_ramp_sw, 0)
        sp_ao_sw.setInput(1, sp_ao_mult, 0)
        try:
            sp_ao_sw.setNamedInput('which', use_sp_mask_ao_toggle, 0)
        except Exception:
            sp_ao_sw.setInput(10, use_sp_mask_ao_toggle, 0)

        # Multiply Karma Raytraced AO if enabled
        karma_ao = subnet.createNode('mtlxambientocclusion', 'karma_ao')
        with contextlib.suppress(Exception):
            karma_ao.setNamedInput('coneangle', karma_ao_cone_pn, 0)
            karma_ao.setNamedInput('maxdistance', karma_ao_dist_pn, 0)

        karma_ao_mult = subnet.createNode('mtlxmultiply', 'karma_ao_mult')
        with contextlib.suppress(Exception):
            karma_ao_mult.parm('signature').set('float')
        karma_ao_mult.setInput(0, sp_ao_sw, 0)
        karma_ao_mult.setInput(1, karma_ao, 0)

        karma_ao_sw = subnet.createNode('mtlxswitch', 'karma_ao_switch')
        with contextlib.suppress(Exception):
            karma_ao_sw.parm('signature').set('floatI')
        karma_ao_sw.setInput(0, sp_ao_sw, 0)
        karma_ao_sw.setInput(1, karma_ao_mult, 0)
        try:
            karma_ao_sw.setNamedInput('which', use_karma_ao_toggle, 0)
        except Exception:
            karma_ao_sw.setInput(10, use_karma_ao_toggle, 0)

        # Activate AO if any AO source toggle is ON
        ao_active_max = subnet.createNode('mtlxmax', 'ao_active_max')
        with contextlib.suppress(Exception):
            ao_active_max.parm('signature').set('float')
        ao_active_max.setInput(0, use_ao_toggle, 0)
        ao_active_max.setInput(1, use_ao_primvar_toggle, 0)

        ao_active_max2 = subnet.createNode('mtlxmax', 'ao_active_max2')
        with contextlib.suppress(Exception):
            ao_active_max2.parm('signature').set('float')
        ao_active_max2.setInput(0, use_sp_mask_ao_toggle, 0)
        ao_active_max2.setInput(1, use_karma_ao_toggle, 0)

        ao_active_max_all = subnet.createNode('mtlxmax', 'ao_active_max_all')
        with contextlib.suppress(Exception):
            ao_active_max_all.parm('signature').set('float')
        ao_active_max_all.setInput(0, ao_active_max, 0)
        ao_active_max_all.setInput(1, ao_active_max2, 0)

        ao_switch = subnet.createNode('mtlxswitch', 'ao_switch')
        try:
            ao_switch.parm('signature').set('floatI')
        except Exception:
            pass
        ao_switch.setInput(0, ao_const, 0)
        ao_switch.setInput(1, karma_ao_sw, 0)
        try:
            ao_switch.setNamedInput('which', ao_active_max_all, 0)
        except Exception:
            ao_switch.setInput(10, ao_active_max_all, 0)

        # AO Strength & Tint: bc_cc * mix(1.0, ao_color, 1.0 - mix(1.0, ao_switch, ao_strength))
        ao_effective_mix = subnet.createNode('mtlxmix', 'ao_effective_mix')
        with contextlib.suppress(Exception):
            ao_effective_mix.parm('signature').set('float')
        ao_effective_mix.setInput(0, ao_switch, 0)  # fg (strength=1)
        ao_effective_mix.setInput(1, ao_const, 0)   # bg (strength=0)
        ao_effective_mix.setInput(2, ao_strength_pn, 0)

        ao_white = subnet.createNode('mtlxconstant', 'ao_white')
        with contextlib.suppress(Exception):
            ao_white.parm('signature').set('color3')
            ao_white.parm('value_color3r').set(1.0)
            ao_white.parm('value_color3g').set(1.0)
            ao_white.parm('value_color3b').set(1.0)

        ao_tint_mix = subnet.createNode('mtlxmix', 'ao_tint_mix')
        with contextlib.suppress(Exception):
            ao_tint_mix.parm('signature').set('color3')
        ao_tint_mix.setInput(0, ao_white, 0)     # fg (ao=1 -> unoccluded)
        ao_tint_mix.setInput(1, ao_color_pn, 0)  # bg (ao=0 -> tint color)
        ao_tint_mix.setInput(2, ao_effective_mix, 0)

        # Multiply Base Color by AO (identical to bc_cc * ao_switch when ao_color=(0,0,0), ao_strength=1)
        ao_mult = subnet.createNode('mtlxmultiply', 'ao_mult')
        with contextlib.suppress(Exception):
            ao_mult.parm('signature').set('color3')
        ao_mult.setInput(0, bc_cc, 0)
        ao_mult.setInput(1, ao_tint_mix, 0)

        # ===================================================================
        # SECTION 11b: Curvature Effects (SP_Paint / Karma / Primvar)
        # ===================================================================
        use_curv_toggle = self._create_toggle_parm_node(
            subnet, 'use_curvature_effect', 'Enable Curvature Effect', 0
        )
        curv_source_pn = subnet.createNode('parameter', 'curvature_source_parm')
        with contextlib.suppress(Exception):
            curv_source_pn.parm('parmtype').set('int')
            curv_source_pn.parm('intdef').set(0)
            curv_source_pn.parm('parmname').set('curvature_source')
            curv_source_pn.parm('parmlabel').set('Curvature Source')
            curv_source_pn.parm('parmscope').set('subnet')
            curv_source_pn.parm('hasconnector').set(1)
        curv_primvar_name_pn = self._create_string_parm_node(
            subnet, 'curvature_primvar_name', 'Curvature Primvar Name', 'curvature'
        )
        curv_radius_pn = self._create_float_parm_node(
            subnet, 'karma_curv_radius', 'Curvature Radius', 0.05, 0.001, 1.0
        )
        curv_samples_pn = subnet.createNode('parameter', 'karma_curv_samples_parm')
        with contextlib.suppress(Exception):
            curv_samples_pn.parm('parmtype').set('int')
            curv_samples_pn.parm('intdef').set(16)
            curv_samples_pn.parm('parmname').set('karma_curv_samples')
            curv_samples_pn.parm('parmlabel').set('Curvature Samples')
            curv_samples_pn.parm('parmscope').set('subnet')
            curv_samples_pn.parm('rangeflt1').set(1)
            curv_samples_pn.parm('rangeflt2').set(64)
            curv_samples_pn.parm('hasconnector').set(1)
        curv_edge_col_pn = self._create_color_parm_node(
            subnet, 'curv_edge_color', 'Edge Highlight Color', (1.0, 1.0, 1.0)
        )
        curv_edge_str_pn = self._create_float_parm_node(
            subnet, 'curv_edge_strength', 'Edge Highlight Strength', 0.25, 0.0, 1.0
        )
        curv_cav_col_pn = self._create_color_parm_node(
            subnet, 'curv_cavity_color', 'Cavity Tint Color', (0.15, 0.12, 0.10)
        )
        curv_cav_str_pn = self._create_float_parm_node(
            subnet, 'curv_cavity_strength', 'Cavity Tint Strength', 0.25, 0.0, 1.0
        )
        curv_rough_off_pn = self._create_float_parm_node(
            subnet, 'curv_roughness_offset', 'Curvature Roughness Offset', 0.0, -0.5, 0.5
        )

        # Constants for 0.5-centered curvature normalization
        curv_half = subnet.createNode('mtlxconstant', 'curv_const_half')
        with contextlib.suppress(Exception):
            curv_half.parm('signature').set('float')
            curv_half.parm('value').set(0.5)
        curv_two = subnet.createNode('mtlxconstant', 'curv_const_two')
        with contextlib.suppress(Exception):
            curv_two.parm('signature').set('float')
            curv_two.parm('value').set(2.0)

        def _norm_convex(parent_sn, tag, src_node, src_out):
            sub = parent_sn.createNode('mtlxsubtract', f'{tag}_sub')
            sub.setInput(0, src_node, src_out)
            sub.setInput(1, curv_half, 0)
            mul = parent_sn.createNode('mtlxmultiply', f'{tag}_mul')
            mul.setInput(0, sub, 0)
            mul.setInput(1, curv_two, 0)
            clp = parent_sn.createNode('mtlxclamp', f'{tag}_clamp')
            clp.setInput(0, mul, 0)
            with contextlib.suppress(Exception):
                clp.parm('low').set(0.0)
                clp.parm('high').set(1.0)
            return sub, mul, clp

        def _norm_concave(parent_sn, tag, src_node, src_out):
            sub = parent_sn.createNode('mtlxsubtract', f'{tag}_sub')
            sub.setInput(0, curv_half, 0)
            sub.setInput(1, src_node, src_out)
            mul = parent_sn.createNode('mtlxmultiply', f'{tag}_mul')
            mul.setInput(0, sub, 0)
            mul.setInput(1, curv_two, 0)
            clp = parent_sn.createNode('mtlxclamp', f'{tag}_clamp')
            clp.setInput(0, mul, 0)
            with contextlib.suppress(Exception):
                clp.parm('low').set(0.0)
                clp.parm('high').set(1.0)
            return sub, mul, clp

        # Source 0: SP_Paint mask_rgb.b
        curv_sp_conv_nodes = _norm_convex(subnet, 'curv_sp_conv', sp_mask_rgb_sep, 2)
        curv_sp_conc_nodes = _norm_concave(subnet, 'curv_sp_conc', sp_mask_rgb_sep, 2)

        # Source 1: Karma raytraced curvature
        kma_curv_node = subnet.createNode('kma_curvature', 'karma_curvature')
        kma_curv_node.setInput(0, geom_norm, 0)
        with contextlib.suppress(Exception):
            kma_curv_node.setNamedInput('maxdistance', curv_radius_pn, 0)
            kma_curv_node.setNamedInput('samples', curv_samples_pn, 0)
        curv_kma_conv_nodes = _norm_convex(subnet, 'curv_kma_conv', kma_curv_node, 1)
        curv_kma_conc_nodes = _norm_concave(subnet, 'curv_kma_conc', kma_curv_node, 2)

        # Source 2: Explicit primvar attribute
        curv_pv_node = self._create_primvar_reader(
            subnet, 'curvature_primvar', 'float', curv_primvar_name_pn, 0.5
        )
        curv_pv_conv_nodes = _norm_convex(subnet, 'curv_pv_conv', curv_pv_node, 0)
        curv_pv_conc_nodes = _norm_concave(subnet, 'curv_pv_conc', curv_pv_node, 0)

        curv_conv_sw = subnet.createNode('mtlxswitch', 'curv_convex_switch')
        with contextlib.suppress(Exception):
            curv_conv_sw.parm('signature').set('floatI')
        curv_conv_sw.setInput(0, curv_sp_conv_nodes[2], 0)
        curv_conv_sw.setInput(1, curv_kma_conv_nodes[2], 0)
        curv_conv_sw.setInput(2, curv_pv_conv_nodes[2], 0)
        try:
            curv_conv_sw.setNamedInput('which', curv_source_pn, 0)
        except Exception:
            curv_conv_sw.setInput(10, curv_source_pn, 0)

        curv_conc_sw = subnet.createNode('mtlxswitch', 'curv_concave_switch')
        with contextlib.suppress(Exception):
            curv_conc_sw.parm('signature').set('floatI')
        curv_conc_sw.setInput(0, curv_sp_conc_nodes[2], 0)
        curv_conc_sw.setInput(1, curv_kma_conc_nodes[2], 0)
        curv_conc_sw.setInput(2, curv_pv_conc_nodes[2], 0)
        try:
            curv_conc_sw.setNamedInput('which', curv_source_pn, 0)
        except Exception:
            curv_conc_sw.setInput(10, curv_source_pn, 0)

        # Curvature color blending (cavity tint then edge highlight)
        curv_cav_fac = subnet.createNode('mtlxmultiply', 'curv_cavity_factor')
        with contextlib.suppress(Exception):
            curv_cav_fac.parm('signature').set('float')
        curv_cav_fac.setInput(0, curv_conc_sw, 0)
        curv_cav_fac.setInput(1, curv_cav_str_pn, 0)

        curv_cav_mix = subnet.createNode('mtlxmix', 'curv_cavity_mix')
        with contextlib.suppress(Exception):
            curv_cav_mix.parm('signature').set('color3')
        curv_cav_mix.setInput(0, curv_cav_col_pn, 0)
        curv_cav_mix.setInput(1, ao_mult, 0)
        curv_cav_mix.setInput(2, curv_cav_fac, 0)

        curv_edge_fac = subnet.createNode('mtlxmultiply', 'curv_edge_factor')
        with contextlib.suppress(Exception):
            curv_edge_fac.parm('signature').set('float')
        curv_edge_fac.setInput(0, curv_conv_sw, 0)
        curv_edge_fac.setInput(1, curv_edge_str_pn, 0)

        curv_edge_mix = subnet.createNode('mtlxmix', 'curv_edge_mix')
        with contextlib.suppress(Exception):
            curv_edge_mix.parm('signature').set('color3')
        curv_edge_mix.setInput(0, curv_edge_col_pn, 0)
        curv_edge_mix.setInput(1, curv_cav_mix, 0)
        curv_edge_mix.setInput(2, curv_edge_fac, 0)

        curv_col_sw = subnet.createNode('mtlxswitch', 'curv_color_switch')
        with contextlib.suppress(Exception):
            curv_col_sw.parm('signature').set('color3I')
        curv_col_sw.setInput(0, ao_mult, 0)
        curv_col_sw.setInput(1, curv_edge_mix, 0)
        try:
            curv_col_sw.setNamedInput('which', use_curv_toggle, 0)
        except Exception:
            curv_col_sw.setInput(10, use_curv_toggle, 0)

        # Curvature roughness offset: r_switch + (convex - concave) * curv_roughness_offset
        curv_signed = subnet.createNode('mtlxsubtract', 'curv_signed')
        with contextlib.suppress(Exception):
            curv_signed.parm('signature').set('float')
        curv_signed.setInput(0, curv_conv_sw, 0)
        curv_signed.setInput(1, curv_conc_sw, 0)

        curv_r_delta = subnet.createNode('mtlxmultiply', 'curv_rough_delta')
        with contextlib.suppress(Exception):
            curv_r_delta.parm('signature').set('float')
        curv_r_delta.setInput(0, curv_signed, 0)
        curv_r_delta.setInput(1, curv_rough_off_pn, 0)

        curv_r_add = subnet.createNode('mtlxadd', 'curv_rough_add')
        with contextlib.suppress(Exception):
            curv_r_add.parm('signature').set('float')
        curv_r_add.setInput(0, r_switch, 0)
        curv_r_add.setInput(1, curv_r_delta, 0)

        curv_r_clamp = subnet.createNode('mtlxclamp', 'curv_rough_clamp')
        with contextlib.suppress(Exception):
            curv_r_clamp.parm('low').set(0.0)
            curv_r_clamp.parm('high').set(1.0)
        curv_r_clamp.setInput(0, curv_r_add, 0)

        curv_r_sw = subnet.createNode('mtlxswitch', 'curv_rough_switch')
        with contextlib.suppress(Exception):
            curv_r_sw.parm('signature').set('floatI')
        curv_r_sw.setInput(0, r_switch, 0)
        curv_r_sw.setInput(1, curv_r_clamp, 0)
        try:
            curv_r_sw.setNamedInput('which', use_curv_toggle, 0)
        except Exception:
            curv_r_sw.setInput(10, use_curv_toggle, 0)

        # ===================================================================
        # SECTION 12: UV Coordinates
        # ===================================================================
        if uv_mode != 'triplanar' and transform is not None:
            scale_parm  = subnet.createNode('parameter', 'scale')
            offset_parm = subnet.createNode('parameter', 'offset')
            rotate_parm = subnet.createNode('parameter', 'rotate')

            for pnode, pname, plabel, ptype, defval in (
                (scale_parm,  'scale',  'Scale',  5, 1.0),
                (offset_parm, 'offset', 'Offset', 5, 0.0),
                (rotate_parm, 'rotate', 'Rotate', 3, 0.0),
            ):
                try:
                    pnode.parm('parmscope').set('subnet')
                    pnode.parm('parmname').set(pname)
                    pnode.parm('parmlabel').set(plabel)
                    pnode.parm('parmtype').set(ptype)
                    if ptype == 5:
                        pnode.parm('float2def1').set(defval)
                        pnode.parm('float2def2').set(defval)
                    else:
                        pnode.parm('floatdef').set(defval)
                    pnode.parm('hasconnector').set(1)
                except Exception:
                    pass

            transform.setInput(2, scale_parm, 0)
            if not is_hextile:
                uv_rot_add = subnet.createNode('mtlxadd', 'uv_rot_add')
                with contextlib.suppress(Exception):
                    uv_rot_add.parm('signature').set('float')
                uv_rot_add.setInput(0, rotate_parm, 0)
                uv_rot_add.setInput(1, rot_primvar_sw, 0)
                transform.setInput(3, uv_rot_add, 0)
            else:
                transform.setInput(3, rotate_parm, 0)
            transform.setInput(4, offset_parm, 0)

        # -------------------------------------------------------------------
        # Additional maps: Emissive, Translucency, Puzzlematte
        # -------------------------------------------------------------------
        em_path = tf.get('emissive') or tf.get('emission')
        em_tex = None
        if em_path:
            em_pn = self._create_texture_parm_node(subnet, 'emissive', em_path)
            parm_nodes['emissive'] = em_pn
            em_tex = self._make_texture_node(
                subnet, 'emissive', em_path, is_srgb=True, signature='color3',
                node_type=tex_node_type, transform=transform, parm_node=em_pn,
                hextile_parm_nodes=hextile_parm_nodes
            )
            try:
                em_lum_pn.parm('floatdef').set(1.0)
                sp = subnet.parm('emission_luminance')
                if sp is not None:
                    sp.set(1.0)
            except Exception:
                pass

        t_path = tf.get('translucency') or tf.get('transmission')
        if t_path:
            t_pn = self._create_texture_parm_node(subnet, 'translucency', t_path)
            parm_nodes['translucency'] = t_pn
            t_tex = self._make_texture_node(
                subnet, 'translucency', t_path, is_srgb=True, signature='color3',
                node_type=tex_node_type, transform=transform, parm_node=t_pn,
                hextile_parm_nodes=hextile_parm_nodes
            )
            _set_shader_in('subsurface_color', t_tex)
            with contextlib.suppress(Exception):
                ss_weight_pn.parm('floatdef').set(0.5)

        shader_bc_input = curv_col_sw

        # MC013 puzzle-matte: puzzlematte → mtlxseparate3c → mix chain → mtlxmultiply
        #                     → mtlxswitch → base_color
        puzzlematte_path = texture_files.get('puzzlematte')
        if puzzlematte_path:
            pm_pn = self._create_texture_parm_node(subnet, 'puzzlematte', puzzlematte_path)
            parm_nodes['puzzlematte'] = pm_pn
            pm_tex = self._make_mtlx_image(subnet, 'puzzlematte', puzzlematte_path,
                                           is_srgb=False, signature='vector3',
                                           parm_node=pm_pn)
            if transform is not None:
                pm_tex.setInput(3, transform, 0)

            # Subnet palette parameters
            use_pm  = self._make_pm_toggle(subnet)
            bc_node = self._make_pm_color(subnet, 'baseColor',   'Base Color',    (0.694, 0.694, 0.694))
            l1_node = self._make_pm_color(subnet, 'layer1Color', 'Layer 1 Color', (0.0,   0.078, 0.133))
            l2_node = self._make_pm_color(subnet, 'layer2Color', 'Layer 2 Color', (0.509, 0.392, 0.246))
            l3_node = self._make_pm_color(subnet, 'layer3Color', 'Layer 3 Color', (1.0,   0.15,  0.102))

            sep = subnet.createNode('mtlxseparate3c', 'mtlxseparate3c1')
            sep.setInput(0, pm_tex, 0)

            mix3 = subnet.createNode('mtlxmix', 'mtlxmix3')
            with contextlib.suppress(Exception): mix3.parm('signature').set('color3')
            mix3.setInput(0, l1_node, 0)
            mix3.setInput(1, bc_node, 0)
            mix3.setInput(2, sep, 0)

            mix2 = subnet.createNode('mtlxmix', 'mtlxmix2')
            with contextlib.suppress(Exception): mix2.parm('signature').set('color3')
            mix2.setInput(0, l2_node, 0)
            mix2.setInput(1, mix3, 0)
            mix2.setInput(2, sep, 1)

            mix1 = subnet.createNode('mtlxmix', 'mtlxmix1')
            with contextlib.suppress(Exception): mix1.parm('signature').set('color3')
            mix1.setInput(0, l3_node, 0)
            mix1.setInput(1, mix2, 0)
            mix1.setInput(2, sep, 2)

            mul = subnet.createNode('mtlxmultiply', 'mtlxmultiply1')
            with contextlib.suppress(Exception): mul.parm('signature').set('color3')
            mul.setInput(0, mix1, 0)
            mul.setInput(1, curv_col_sw, 0)

            sw = subnet.createNode('mtlxswitch', 'mtlxswitch1')
            with contextlib.suppress(Exception): sw.parm('signature').set('color3I')
            sw.setInput(0, curv_col_sw, 0)
            sw.setInput(1, mul, 0)
            try:
                sw.setNamedInput('which', use_pm, 0)
            except Exception:
                sw.setInput(10, use_pm, 0)

            shader_bc_input = sw

        # -------------------------------------------------------------------
        # Connect to Shader
        # -------------------------------------------------------------------
        if openpbr:
            _set_shader_in('base_weight', bc_weight_pn)
            _set_shader_in('base_color', shader_bc_input)
            _set_shader_in('base_diffuse_roughness', bc_diff_rough_pn)
            _set_shader_in('base_metalness', m_switch)
            _set_shader_in('specular_weight', spec_weight_pn)
            _set_shader_in('specular_color', spec_col_pn)
            _set_shader_in('specular_roughness', curv_r_sw)
            _set_shader_in('specular_ior', spec_ior_pn)
            _set_shader_in('specular_roughness_anisotropy', r_aniso_pn)
            _set_shader_in('transmission_weight', trans_weight_pn)
            _set_shader_in('transmission_color', trans_col_pn)
            _set_shader_in('transmission_depth', trans_depth_pn)
            _set_shader_in('transmission_scatter', trans_scatter_pn)
            _set_shader_in('transmission_scatter_anisotropy', trans_scat_aniso_pn)
            _set_shader_in('transmission_dispersion_scale', trans_disp_scale_pn)
            _set_shader_in('subsurface_weight', ss_weight_pn)
            _set_shader_in('subsurface_color', ss_col_pn)
            _set_shader_in('subsurface_radius', ss_radius_pn)
            _set_shader_in('subsurface_radius_scale', ss_rad_scale_pn)
            _set_shader_in('subsurface_scatter_anisotropy', ss_scat_aniso_pn)
            _set_shader_in('fuzz_weight', fuzz_weight_pn)
            _set_shader_in('fuzz_color', fuzz_col_pn)
            _set_shader_in('fuzz_roughness', fuzz_rough_pn)
            _set_shader_in('coat_weight', coat_weight_pn)
            _set_shader_in('coat_color', coat_col_pn)
            _set_shader_in('coat_roughness', coat_rough_pn)
            _set_shader_in('coat_ior', coat_ior_pn)
            _set_shader_in('coat_darkening', coat_dark_pn)
            _set_shader_in('emission_luminance', em_lum_sw)
            _set_shader_in('emission_color', em_tex if em_tex is not None else em_col_pn)
            _set_shader_in('geometry_opacity', op_switch)
            _set_shader_in('geometry_normal', normal_switch)
        else:
            _set_shader_in('base', bc_weight_pn)
            _set_shader_in('base_color', shader_bc_input)
            _set_shader_in('diffuse_roughness', bc_diff_rough_pn)
            _set_shader_in('metalness', m_switch)
            _set_shader_in('specular', spec_weight_pn)
            _set_shader_in('specular_color', spec_col_pn)
            _set_shader_in('specular_roughness', curv_r_sw)
            _set_shader_in('specular_IOR', spec_ior_pn)
            _set_shader_in('specular_anisotropy', r_aniso_pn)
            _set_shader_in('transmission', trans_weight_pn)
            _set_shader_in('transmission_color', trans_col_pn)
            _set_shader_in('transmission_depth', trans_depth_pn)
            _set_shader_in('transmission_scatter', trans_scatter_pn)
            _set_shader_in('transmission_scatter_anisotropy', trans_scat_aniso_pn)
            _set_shader_in('transmission_dispersion', trans_disp_scale_pn)
            _set_shader_in('subsurface', ss_weight_pn)
            _set_shader_in('subsurface_color', ss_col_pn)
            _set_shader_in('subsurface_radius', ss_radius_pn)
            _set_shader_in('subsurface_scale', ss_rad_scale_pn)
            _set_shader_in('subsurface_anisotropy', ss_scat_aniso_pn)
            _set_shader_in('sheen', fuzz_weight_pn)
            _set_shader_in('sheen_color', fuzz_col_pn)
            _set_shader_in('sheen_roughness', fuzz_rough_pn)
            _set_shader_in('coat', coat_weight_pn)
            _set_shader_in('coat_color', coat_col_pn)
            _set_shader_in('coat_roughness', coat_rough_pn)
            _set_shader_in('coat_IOR', coat_ior_pn)
            _set_shader_in('emission', em_lum_sw)
            _set_shader_in('emission_color', em_tex if em_tex is not None else em_col_pn)
            _set_shader_in('opacity', op_switch)
            _set_shader_in('normal', normal_switch)

        if ort_splitter is not None:
            _set_shader_in('subsurface_color', ao_mult)
            _set_shader_in('subsurface_weight' if openpbr else 'subsurface', ort_splitter, 2)

        if params:
            ss = params.get('standard_surface', {})
            self._apply_metadata_params(shader, ss, scalar_map, color_map)
            for k_ss, v_ss in ss.items():
                sp = subnet.parm(k_ss) or subnet.parmTuple(k_ss)
                if sp is not None:
                    with contextlib.suppress(Exception):
                        sp.set(v_ss)
            if openpbr and ss.get('transmission_dispersion'):
                _set_parm(shader, 'transmission_dispersion_scale', 1.0)

            factor_inputs = {'base_color': basecolor_idx, 'specular_roughness': roughness_idx,
                             'metalness': 3, 'opacity': channel_map['opacity'][0]}
            for key, factor in params.get('texture_factors', {}).items():
                idx = factor_inputs.get(key)
                connection = next((c for c in shader.inputConnections() if c.inputIndex() == idx), None)
                if connection is None or factor == 1 or factor == [1, 1, 1]:
                    continue
                multiply = subnet.createNode('mtlxmultiply', key + '_factor')
                color = key == 'base_color' or key == 'opacity' and not openpbr
                multiply.parm('signature').set('color3' if color else 'float')
                multiply.setInput(0, connection.inputNode(), connection.outputIndex())
                if color:
                    values = self._rgb_components(factor)
                    for value, suffix in zip(values, 'rgb'):
                        multiply.parm('in2_color3' + suffix).set(value)
                else:
                    multiply.parm('in2').set(factor)
                shader.setInput(idx, multiply, 0)

        if self.pure_mtlx and openpbr:
            ort = texture_files.get('roughness_ort', '')
            opacity = texture_files.get('opacity', '') or (
                ort if ort and classify_packed_red(ort) == 'mask' else '')
            self._add_usd_preview_surface(
                subnet, texture_files.get('basecolor', ''),
                texture_files.get('roughness', ''),
                (params or {}).get('standard_surface', {}).get('base_color'),
                opacity, basecolor_linear=bool((params or {}).get('basecolor_linear')),
                opacity=(params or {}).get('standard_surface', {}).get('opacity'),
                texture_factors=(params or {}).get('texture_factors'))

        # Add builder spare parms last, after OGL + promoted
        # `parameter` VOP parms exist, so the Builder interface lands at the
        # top of the subnet's parm list (matching Houdini's native Builder).
        with contextlib.suppress(Exception):
            apply_mtlx_builder_parms(subnet, karma=not self.pure_mtlx)

        self._build_uber_parm_template_group(subnet, ramp_nodes=ramp_nodes, tex_node_type=tex_node_type)

        self._organize_shader_network(
            subnet, shader, output, disp_node=disp_node, transform=transform,
            hextile_parm_nodes=hextile_parm_nodes, tex_node_type=tex_node_type
        )
        return subnet

    def _organize_shader_network(self, subnet, shader, output, disp_node=None, transform=None,
                                 hextile_parm_nodes=None, tex_node_type='mtlximage'):
        """Organize the shader network into cleanly framed, color-coded sections with clear flow."""
        import hou

        # Clean up any pre-existing network boxes in subnet
        with contextlib.suppress(Exception):
            for b in list(subnet.networkBoxes()):
                b.destroy()

        def make_box(name: str, comment: str, color_rgb: tuple, node_positions: list):
            valid_nodes = [(n, pos) for n, pos in node_positions if n is not None]
            if not valid_nodes:
                return None
            box = subnet.createNetworkBox(name)
            box.setComment(comment)
            box.setColor(hou.Color(color_rgb))
            for node, (x, y) in valid_nodes:
                node.setPosition(hou.Vector2(x, y))
                box.addNode(node)
            box.fitAroundContents()
            return box

        # -------------------------------------------------------------------
        # Section 1: UV Coordinates / Triplanar / Hex Tiling Settings (Sage Green)
        # -------------------------------------------------------------------
        if tex_node_type == 'kma_hextiled_triplanar':
            tri_nodes = [
                (subnet.node('triplanar_blend_parm'), (0.0, 7.5)),
                (subnet.node('hextile_size_parm'), (0.0, 6.0)),
                (subnet.node('hextile_scale_parm'), (0.0, 4.5)),
                (subnet.node('hextile_falloff_parm'), (0.0, 3.0)),
                (subnet.node('hextile_contrast_parm'), (0.0, 1.5)),
                (subnet.node('hextile_rot_parm'), (3.5, 7.5)),
                (subnet.node('hextile_rot_add'), (6.5, 7.5)),
                (subnet.node('hextile_rand_rot_parm'), (3.5, 6.0)),
                (subnet.node('hextile_rand_scale_parm'), (3.5, 4.5)),
                (subnet.node('hextile_weightexp_parm'), (3.5, 3.0)),
                (subnet.node('hextile_seed_parm'), (3.5, 1.5)),
                (subnet.node('use_rotation_primvar_parm'), (0.0, -1.0)),
                (subnet.node('rotation_primvar_name_parm'), (0.0, -2.5)),
                (subnet.node('rotation_primvar'), (3.0, -2.5)),
                (subnet.node('rotation_primvar_zero'), (3.0, -1.0)),
                (subnet.node('rotation_primvar_remap'), (5.5, -2.5)),
                (subnet.node('rotation_primvar_switch'), (8.0, -1.5)),
                (subnet.node('rest_pos_fallback'), (0.0, -4.5)),
                (subnet.node('rest_position'), (3.0, -4.5)),
                (subnet.node('rest_nrm_fallback'), (0.0, -6.0)),
                (subnet.node('rest_normal'), (3.0, -6.0)),
            ]
            b_uv = make_box('netbox_triplanar', 'Triplanar Settings', (0.32, 0.48, 0.35), tri_nodes)
        elif tex_node_type == 'kma_hextiled_texture':
            hex_nodes = [
                (subnet.node('texcoord'), (0.0, 3.0)),
                (subnet.node('scale'), (0.0, 1.5)),
                (subnet.node('rotate'), (0.0, 0.0)),
                (subnet.node('offset'), (0.0, -1.5)),
                (transform or subnet.node('transform'), (5.0, 1.5)),
                (subnet.node('use_rotation_primvar_parm'), (0.0, -3.5)),
                (subnet.node('rotation_primvar_name_parm'), (0.0, -5.0)),
                (subnet.node('rotation_primvar'), (3.0, -5.0)),
                (subnet.node('rotation_primvar_zero'), (3.0, -3.5)),
                (subnet.node('rotation_primvar_remap'), (5.5, -5.0)),
                (subnet.node('rotation_primvar_switch'), (8.0, -4.0)),
                (subnet.node('hextile_size_parm'), (8.5, 7.5)),
                (subnet.node('hextile_scale_parm'), (8.5, 6.0)),
                (subnet.node('hextile_falloff_parm'), (8.5, 4.5)),
                (subnet.node('hextile_contrast_parm'), (8.5, 3.0)),
                (subnet.node('hextile_rot_parm'), (12.0, 7.5)),
                (subnet.node('hextile_rot_add'), (15.0, 7.5)),
                (subnet.node('hextile_rand_rot_parm'), (12.0, 6.0)),
                (subnet.node('hextile_rand_scale_parm'), (12.0, 4.5)),
                (subnet.node('hextile_weightexp_parm'), (12.0, 3.0)),
                (subnet.node('hextile_seed_parm'), (12.0, 1.5)),
            ]
            b_uv = make_box('netbox_hextile', 'Hex Tiling & UV', (0.32, 0.48, 0.35), hex_nodes)
        else:
            uv_nodes = [
                (subnet.node('texcoord'), (0.0, 3.0)),
                (subnet.node('scale'), (0.0, 1.5)),
                (subnet.node('rotate'), (0.0, 0.0)),
                (subnet.node('offset'), (0.0, -1.5)),
                (subnet.node('uv_rot_add'), (2.5, 0.0)),
                (transform or subnet.node('transform'), (5.0, 1.5)),
                (subnet.node('use_rotation_primvar_parm'), (0.0, -3.5)),
                (subnet.node('rotation_primvar_name_parm'), (0.0, -5.0)),
                (subnet.node('rotation_primvar'), (3.0, -5.0)),
                (subnet.node('rotation_primvar_zero'), (3.0, -3.5)),
                (subnet.node('rotation_primvar_remap'), (5.5, -5.0)),
                (subnet.node('rotation_primvar_switch'), (8.0, -4.0)),
            ]
            b_uv = make_box('netbox_uv', 'UV Coordinates', (0.32, 0.48, 0.35), uv_nodes)

        # -------------------------------------------------------------------
        # Section 2: Packed Textures (ARM / ORT) (Olive)
        # -------------------------------------------------------------------
        packed_nodes = [
            (subnet.node('arm_file'), (0.0, 3.0)),
            (subnet.node('arm'), (3.0, 3.0)),
            (subnet.node('arm_color3'), (4.5, 3.0)),
            (subnet.node('arm_splitter'), (6.0, 3.0)),
            (subnet.node('roughness_ort_file'), (0.0, 0.0)),
            (subnet.node('roughness_ort'), (3.0, 0.0)),
            (subnet.node('roughness_ort_color3'), (4.5, 0.0)),
            (subnet.node('ort_splitter'), (6.0, 0.0)),
        ]
        b_packed = make_box('netbox_packed', 'Packed Textures', (0.5, 0.55, 0.25), packed_nodes)

        # -------------------------------------------------------------------
        # Section 3: Base Color (Warm Amber / Ochre)
        # -------------------------------------------------------------------
        bc_nodes = [
            (subnet.node('basecolor_file'), (0.0, 7.5)),
            (subnet.node('use_basecolor_texture_parm'), (0.0, 6.0)),
            (subnet.node('base_color_parm'), (0.0, 4.5)),
            (subnet.node('base_weight_parm'), (0.0, 3.0)),
            (subnet.node('base_diffuse_roughness_parm'), (0.0, 1.5)),
            (subnet.node('use_basecolor_ramp_parm'), (0.0, 0.0)),
            (subnet.node('use_color_primvar_parm'), (0.0, -1.5)),
            (subnet.node('color_primvar_name_parm'), (0.0, -3.0)),
            (subnet.node('color_primvar'), (3.0, -2.0)),
            (subnet.node('basecolor'), (3.0, 4.5)),
            (subnet.node('basecolor_color3'), (4.2, 4.5)),
            (subnet.node('basecolor_lum'), (5.5, 3.5)),
            (subnet.node('basecolor_lum_sep'), (7.5, 3.5)),
            (subnet.node('basecolor_rampc'), (9.5, 2.0)),
            (subnet.node('basecolor_ramp_switch'), (11.5, 4.5)),
            (subnet.node('basecolor_primvar_mult'), (12.0, 5.5)),
            (subnet.node('basecolor_primvar_switch'), (14.0, 4.5)),
            (subnet.node('basecolor_const_primvar_mult'), (6.0, -1.0)),
            (subnet.node('basecolor_const_primvar_switch'), (9.0, -1.0)),
            (subnet.node('basecolor_mult'), (16.5, 4.5)),
            (subnet.node('basecolor_tex_strength_parm'), (16.5, 2.0)),
            (subnet.node('basecolor_tex_strength_mix'), (18.0, 3.0)),
            (subnet.node('basecolor_switch'), (20.5, 4.5)),
            (subnet.node('basecolor_colorcorrect'), (23.0, 4.5)),
            (subnet.node('basecolor_hue_parm'), (23.0, 2.0)),
            (subnet.node('basecolor_saturation_parm'), (23.0, 0.5)),
            (subnet.node('basecolor_gamma_parm'), (23.0, -1.0)),
            (subnet.node('basecolor_contrast_parm'), (23.0, -2.5)),
            (subnet.node('basecolor_exposure_parm'), (25.5, 2.0)),
            (subnet.node('basecolor_gain_parm'), (25.5, 0.5)),
            (subnet.node('basecolor_lift_parm'), (25.5, -1.0)),
            (subnet.node('base_color_factor'), (26.0, 4.5)),
        ]
        b_bc = make_box('netbox_basecolor', 'Base Color', (0.75, 0.45, 0.2), bc_nodes)

        # -------------------------------------------------------------------
        # Section 4: Puzzlematte (Emerald Sea)
        # -------------------------------------------------------------------
        pm_nodes = [
            (subnet.node('puzzlematte_file'), (0.0, 6.0)),
            (subnet.node('use_puzzlematte'), (0.0, 4.5)),
            (subnet.node('baseColor'), (0.0, 3.0)),
            (subnet.node('layer1Color'), (0.0, 1.5)),
            (subnet.node('layer2Color'), (0.0, 0.0)),
            (subnet.node('layer3Color'), (0.0, -1.5)),
            (subnet.node('puzzlematte'), (3.0, 6.0)),
            (subnet.node('puzzlematte_color3'), (4.5, 6.0)),
            (subnet.node('mtlxseparate3c1'), (6.0, 6.0)),
            (subnet.node('mtlxmix3'), (9.0, 3.0)),
            (subnet.node('mtlxmix2'), (12.0, 3.0)),
            (subnet.node('mtlxmix1'), (15.0, 3.0)),
            (subnet.node('mtlxmultiply1'), (18.0, 3.0)),
            (subnet.node('mtlxswitch1'), (21.0, 3.0)),
        ]
        b_pm = make_box('netbox_puzzlematte', 'Puzzlematte', (0.3, 0.6, 0.45), pm_nodes)

        # -------------------------------------------------------------------
        # Section 5: Roughness (Cool Teal)
        # -------------------------------------------------------------------
        r_nodes = [
            (subnet.node('roughness_file'), (0.0, 7.5)),
            (subnet.node('use_roughness_texture_parm'), (0.0, 6.0)),
            (subnet.node('specular_roughness_parm'), (0.0, 4.5)),
            (subnet.node('roughness_scale_parm'), (0.0, 3.0)),
            (subnet.node('use_roughness_ramp_parm'), (0.0, 1.5)),
            (subnet.node('use_roughness_primvar_parm'), (0.0, 0.0)),
            (subnet.node('roughness_primvar_name_parm'), (0.0, -1.5)),
            (subnet.node('specular_roughness_anisotropy_parm'), (0.0, -3.0)),
            (subnet.node('roughness_primvar'), (3.0, -1.0)),
            (subnet.node('roughness'), (3.0, 4.5)),
            (subnet.node('roughness_float'), (4.5, 4.5)),
            (subnet.node('roughness_mult'), (6.0, 4.5)),
            (subnet.node('roughness_primvar_mult'), (8.5, 5.5)),
            (subnet.node('roughness_primvar_switch'), (10.5, 4.5)),
            (subnet.node('roughness_rampf'), (13.0, 2.0)),
            (subnet.node('roughness_ramp_switch'), (15.5, 4.5)),
            (subnet.node('roughness_const_primvar_mult'), (6.0, -1.0)),
            (subnet.node('roughness_const_primvar_switch'), (9.0, -1.0)),
            (subnet.node('roughness_switch'), (18.0, 4.5)),
            (subnet.node('specular_roughness_factor'), (20.5, 4.5)),
        ]
        b_r = make_box('netbox_roughness', 'Roughness', (0.2, 0.55, 0.6), r_nodes)

        # -------------------------------------------------------------------
        # Section 6: Metalness (Steel Blue)
        # -------------------------------------------------------------------
        m_nodes = [
            (subnet.node('metalness_file'), (0.0, 6.0)),
            (subnet.node('use_metalness_texture_parm'), (0.0, 4.5)),
            (subnet.node('base_metalness_parm'), (0.0, 3.0)),
            (subnet.node('metalness_scale_parm'), (0.0, 1.5)),
            (subnet.node('use_metalness_ramp_parm'), (0.0, 0.0)),
            (subnet.node('use_metalness_primvar_parm'), (0.0, -1.5)),
            (subnet.node('metalness_primvar_name_parm'), (0.0, -3.0)),
            (subnet.node('metalness_primvar'), (3.0, -2.0)),
            (subnet.node('metalness'), (3.0, 3.0)),
            (subnet.node('metalness_float'), (4.5, 3.0)),
            (subnet.node('metalness_mult'), (6.0, 3.0)),
            (subnet.node('metalness_primvar_mult'), (8.5, 4.0)),
            (subnet.node('metalness_primvar_switch'), (10.5, 3.0)),
            (subnet.node('metalness_rampf'), (13.0, 1.0)),
            (subnet.node('metalness_ramp_switch'), (15.5, 3.0)),
            (subnet.node('metalness_const_primvar_mult'), (6.0, -1.0)),
            (subnet.node('metalness_const_primvar_switch'), (9.0, -1.0)),
            (subnet.node('metalness_switch'), (18.0, 3.0)),
            (subnet.node('metalness_factor'), (20.5, 3.0)),
        ]
        b_m = make_box('netbox_metalness', 'Metalness', (0.35, 0.45, 0.55), m_nodes)

        # -------------------------------------------------------------------
        # Section 7: Normal & Bump (Indigo / Royal Purple)
        # -------------------------------------------------------------------
        n_nodes = [
            (subnet.node('normal_file'), (0.0, 4.5)),
            (subnet.node('use_normal_texture_parm'), (0.0, 3.0)),
            (subnet.node('normal_height_parm') or subnet.node('normal_scale_parm'), (0.0, 1.5)),
            (subnet.node('normal'), (3.0, 3.0)),
            (subnet.node('normal_map') or subnet.node('mtlxnormalmap1'), (6.0, 3.0)),
            (subnet.node('geom_normal'), (6.0, 1.0)),
            (subnet.node('normal_switch'), (9.0, 2.5)),
        ]
        b_n = make_box('netbox_normal', 'Normal & Bump', (0.5, 0.3, 0.7), n_nodes)

        # -------------------------------------------------------------------
        # Section 8: Displacement (Crimson / Rust Red)
        # -------------------------------------------------------------------
        d_nodes = [
            (subnet.node('displacement_file'), (0.0, 6.0)),
            (subnet.node('use_displacement_texture_parm'), (0.0, 4.5)),
            (subnet.node('displacement_scale_parm'), (0.0, 3.0)),
            (subnet.node('use_displacement_ramp_parm'), (0.0, 1.5)),
            (subnet.node('displacement'), (3.0, 3.0)),
            (subnet.node('displacement_float'), (4.5, 3.0)),
            (subnet.node('displacement_rampf'), (6.0, 1.0)),
            (subnet.node('displacement_ramp_switch'), (9.0, 3.0)),
            (subnet.node('disp_remap'), (12.0, 3.0)),
            (subnet.node('disp_const'), (12.0, 1.0)),
            (subnet.node('disp_switch'), (15.0, 3.0)),
            (disp_node or subnet.node('mtlxdisplacement'), (18.0, 3.0)),
        ]
        b_d = make_box('netbox_displacement', 'Displacement', (0.7, 0.25, 0.25), d_nodes)

        # -------------------------------------------------------------------
        # Section 9: Ambient Occlusion (Warm Dark Charcoal)
        # -------------------------------------------------------------------
        ao_nodes = [
            (subnet.node('ao_file'), (0.0, 4.5)),
            (subnet.node('use_ao_texture_parm'), (0.0, 3.0)),
            (subnet.node('use_ao_ramp_parm'), (0.0, 1.5)),
            (subnet.node('use_ao_primvar_parm'), (0.0, 0.0)),
            (subnet.node('ao_primvar_name_parm'), (0.0, -1.5)),
            (subnet.node('use_sp_mask_ao_parm'), (0.0, -3.0)),
            (subnet.node('use_karma_ao_parm'), (0.0, -4.5)),
            (subnet.node('karma_ao_distance_parm'), (0.0, -6.0)),
            (subnet.node('karma_ao_coneangle_parm'), (0.0, -7.5)),
            (subnet.node('ao_strength_parm'), (0.0, -9.0)),
            (subnet.node('ao_color_parm'), (0.0, -10.5)),
            (subnet.node('ao_primvar'), (3.0, -1.0)),
            (subnet.node('sp_mask_rgb'), (3.0, -3.5)),
            (subnet.node('sp_mask_rgb_sep'), (5.5, -3.5)),
            (subnet.node('karma_ao'), (3.0, -6.5)),
            (subnet.node('ao'), (3.0, 3.0)),
            (subnet.node('ao_float'), (4.5, 3.0)),
            (subnet.node('ao_const'), (5.5, 1.0)),
            (subnet.node('ao_tex_switch'), (7.0, 3.0)),
            (subnet.node('ao_primvar_mult'), (9.0, 2.0)),
            (subnet.node('ao_primvar_switch'), (11.5, 3.0)),
            (subnet.node('ao_rampf'), (13.5, 1.0)),
            (subnet.node('ao_ramp_switch'), (15.5, 3.0)),
            (subnet.node('sp_mask_ao_mult'), (17.5, 2.0)),
            (subnet.node('sp_mask_ao_switch'), (19.5, 3.0)),
            (subnet.node('karma_ao_mult'), (21.5, 2.0)),
            (subnet.node('karma_ao_switch'), (23.5, 3.0)),
            (subnet.node('ao_active_max'), (13.5, -1.5)),
            (subnet.node('ao_active_max2'), (13.5, -3.0)),
            (subnet.node('ao_active_max_all'), (16.5, -2.2)),
            (subnet.node('ao_switch'), (25.5, 3.0)),
            (subnet.node('ao_effective_mix'), (27.5, 1.5)),
            (subnet.node('ao_white'), (27.5, -0.5)),
            (subnet.node('ao_tint_mix'), (29.5, 1.5)),
            (subnet.node('ao_mult'), (31.5, 3.0)),
        ]
        b_ao = make_box('netbox_ao', 'Ambient Occlusion', (0.4, 0.35, 0.3), ao_nodes)

        # -------------------------------------------------------------------
        # Section 9b: Curvature Effects (Burnt Sienna)
        # -------------------------------------------------------------------
        curv_nodes = [
            (subnet.node('use_curvature_effect_parm'), (0.0, 6.0)),
            (subnet.node('curvature_source_parm'), (0.0, 4.5)),
            (subnet.node('curvature_primvar_name_parm'), (0.0, 3.0)),
            (subnet.node('karma_curv_radius_parm'), (0.0, 1.5)),
            (subnet.node('karma_curv_samples_parm'), (0.0, 0.0)),
            (subnet.node('curv_edge_color_parm'), (0.0, -1.5)),
            (subnet.node('curv_edge_strength_parm'), (0.0, -3.0)),
            (subnet.node('curv_cavity_color_parm'), (0.0, -4.5)),
            (subnet.node('curv_cavity_strength_parm'), (0.0, -6.0)),
            (subnet.node('curv_roughness_offset_parm'), (0.0, -7.5)),
            (subnet.node('curv_const_half'), (3.0, 7.5)),
            (subnet.node('curv_const_two'), (5.5, 7.5)),
            (subnet.node('karma_curvature'), (3.0, 1.0)),
            (subnet.node('curvature_primvar'), (3.0, 3.0)),
            (subnet.node('curv_sp_conv_sub'), (6.0, 5.5)),
            (subnet.node('curv_sp_conv_mul'), (8.5, 5.5)),
            (subnet.node('curv_sp_conv_clamp'), (11.0, 5.5)),
            (subnet.node('curv_sp_conc_sub'), (6.0, 4.0)),
            (subnet.node('curv_sp_conc_mul'), (8.5, 4.0)),
            (subnet.node('curv_sp_conc_clamp'), (11.0, 4.0)),
            (subnet.node('curv_kma_conv_sub'), (6.0, 2.0)),
            (subnet.node('curv_kma_conv_mul'), (8.5, 2.0)),
            (subnet.node('curv_kma_conv_clamp'), (11.0, 2.0)),
            (subnet.node('curv_kma_conc_sub'), (6.0, 0.5)),
            (subnet.node('curv_kma_conc_mul'), (8.5, 0.5)),
            (subnet.node('curv_kma_conc_clamp'), (11.0, 0.5)),
            (subnet.node('curv_pv_conv_sub'), (6.0, -1.5)),
            (subnet.node('curv_pv_conv_mul'), (8.5, -1.5)),
            (subnet.node('curv_pv_conv_clamp'), (11.0, -1.5)),
            (subnet.node('curv_pv_conc_sub'), (6.0, -3.0)),
            (subnet.node('curv_pv_conc_mul'), (8.5, -3.0)),
            (subnet.node('curv_pv_conc_clamp'), (11.0, -3.0)),
            (subnet.node('curv_convex_switch'), (14.0, 4.0)),
            (subnet.node('curv_concave_switch'), (14.0, 1.0)),
            (subnet.node('curv_cavity_factor'), (17.0, 1.0)),
            (subnet.node('curv_cavity_mix'), (19.5, 1.0)),
            (subnet.node('curv_edge_factor'), (17.0, 4.0)),
            (subnet.node('curv_edge_mix'), (22.0, 2.5)),
            (subnet.node('curv_color_switch'), (24.5, 2.5)),
            (subnet.node('curv_signed'), (17.0, -2.5)),
            (subnet.node('curv_rough_delta'), (19.5, -2.5)),
            (subnet.node('curv_rough_add'), (22.0, -2.5)),
            (subnet.node('curv_rough_clamp'), (24.5, -2.5)),
            (subnet.node('curv_rough_switch'), (27.0, -2.5)),
        ]
        b_curv = make_box('netbox_curvature', 'Curvature Effects', (0.55, 0.35, 0.25), curv_nodes)

        # -------------------------------------------------------------------
        # Section 10: Opacity (Lavender / Slate Purple)
        # -------------------------------------------------------------------
        op_nodes = [
            (subnet.node('opacity_file'), (0.0, 4.5)),
            (subnet.node('use_opacity_texture_parm'), (0.0, 3.0)),
            (subnet.node('geometry_opacity_parm'), (0.0, 1.5)),
            (subnet.node('use_opacity_ramp_parm'), (0.0, 0.0)),
            (subnet.node('use_opacity_primvar_parm'), (0.0, -1.5)),
            (subnet.node('opacity_primvar_name_parm'), (0.0, -3.0)),
            (subnet.node('opacity_primvar'), (3.0, -2.0)),
            (subnet.node('opacity'), (3.0, 3.0)),
            (subnet.node('opacity_float'), (4.5, 3.0)),
            (subnet.node('opacity_primvar_mult'), (6.0, 2.0)),
            (subnet.node('opacity_primvar_switch'), (8.5, 3.0)),
            (subnet.node('opacity_rampf'), (11.0, 1.0)),
            (subnet.node('opacity_ramp_switch'), (13.5, 3.0)),
            (subnet.node('opacity_const_primvar_mult'), (6.0, -1.0)),
            (subnet.node('opacity_const_primvar_switch'), (9.0, -1.0)),
            (subnet.node('opacity_switch'), (16.0, 3.0)),
            (subnet.node('opacity_factor'), (18.5, 3.0)),
        ]
        b_op = make_box('netbox_opacity', 'Opacity', (0.5, 0.4, 0.6), op_nodes)

        # -------------------------------------------------------------------
        # Section 11: Specular (Ice Blue)
        # -------------------------------------------------------------------
        spec_nodes = [
            (subnet.node('specular_weight_parm'), (0.0, 3.0)),
            (subnet.node('specular_color_parm'), (0.0, 1.5)),
            (subnet.node('specular_ior_parm'), (0.0, 0.0)),
        ]
        b_spec = make_box('netbox_specular', 'Specular', (0.25, 0.5, 0.75), spec_nodes)

        # -------------------------------------------------------------------
        # Section 12: Transmission (Aqua Glass)
        # -------------------------------------------------------------------
        trans_nodes = [
            (subnet.node('transmission_weight_parm'), (0.0, 7.5)),
            (subnet.node('transmission_color_parm'), (0.0, 6.0)),
            (subnet.node('transmission_depth_parm'), (0.0, 4.5)),
            (subnet.node('transmission_scatter_parm'), (0.0, 3.0)),
            (subnet.node('transmission_scatter_anisotropy_parm'), (0.0, 1.5)),
            (subnet.node('transmission_dispersion_scale_parm'), (0.0, 0.0)),
        ]
        b_trans = make_box('netbox_transmission', 'Transmission', (0.15, 0.6, 0.65), trans_nodes)

        # -------------------------------------------------------------------
        # Section 13: Subsurface (Coral / Warm Rose)
        # -------------------------------------------------------------------
        sss_nodes = [
            (subnet.node('subsurface_weight_parm'), (0.0, 6.0)),
            (subnet.node('subsurface_color_parm'), (0.0, 4.5)),
            (subnet.node('subsurface_radius_parm'), (0.0, 3.0)),
            (subnet.node('subsurface_radius_scale_parm'), (0.0, 1.5)),
            (subnet.node('subsurface_scatter_anisotropy_parm'), (0.0, 0.0)),
            (subnet.node('translucency_file'), (3.0, 6.0)),
            (subnet.node('translucency'), (6.0, 6.0)),
            (subnet.node('translucency_color3'), (8.5, 6.0)),
        ]
        b_sss = make_box('netbox_subsurface', 'Subsurface', (0.8, 0.4, 0.35), sss_nodes)

        # -------------------------------------------------------------------
        # Section 14: Coat & Fuzz (Plum / Rose)
        # -------------------------------------------------------------------
        coat_nodes = [
            (subnet.node('coat_weight_parm'), (0.0, 6.0)),
            (subnet.node('coat_color_parm'), (0.0, 4.5)),
            (subnet.node('coat_roughness_parm'), (0.0, 3.0)),
            (subnet.node('coat_ior_parm'), (0.0, 1.5)),
            (subnet.node('coat_darkening_parm'), (0.0, 0.0)),
            (subnet.node('fuzz_weight_parm'), (3.0, 6.0)),
            (subnet.node('fuzz_color_parm'), (3.0, 4.5)),
            (subnet.node('fuzz_roughness_parm'), (3.0, 3.0)),
        ]
        b_coat = make_box('netbox_coat', 'Coat & Fuzz', (0.65, 0.35, 0.5), coat_nodes)

        # -------------------------------------------------------------------
        # Section 15: Emission (Amber Glow / Gold)
        # -------------------------------------------------------------------
        em_nodes = [
            (subnet.node('emission_luminance_parm'), (0.0, 3.0)),
            (subnet.node('emission_color_parm'), (0.0, 1.5)),
            (subnet.node('use_emission_primvar_parm'), (0.0, 0.0)),
            (subnet.node('emission_primvar_name_parm'), (0.0, -1.5)),
            (subnet.node('emission_primvar'), (3.0, -1.0)),
            (subnet.node('emission_luminance_mult'), (6.0, 3.0)),
            (subnet.node('emission_luminance_switch'), (8.5, 3.0)),
            (subnet.node('emissive_file'), (3.0, 1.5)),
            (subnet.node('emissive'), (6.0, 1.5)),
            (subnet.node('emissive_color3'), (8.5, 1.5)),
        ]
        b_em = make_box('netbox_emission', 'Emission', (0.8, 0.6, 0.15), em_nodes)

        # -------------------------------------------------------------------
        # Section 16: Surface Shader & Outputs (Forest Green)
        # -------------------------------------------------------------------
        out_nodes = [
            (subnet.node('inputs') or subnet.node('subinput1'), (0.0, 3.0)),
            (subnet.node('material_properties'), (0.0, 0.0)),
            (shader or subnet.node('mtlxopen_pbr_surface') or subnet.node('mtlxstandard_surface'), (3.5, 1.5)),
            (output or subnet.node('Material_Outputs_and_AOVs') or subnet.node('surface_output'), (7.0, 1.5)),
            (subnet.node('displacement_output'), (7.0, -0.5)),
        ]
        b_out = make_box('netbox_output', 'Surface Shader & Outputs', (0.2, 0.5, 0.3), out_nodes)

        # -------------------------------------------------------------------
        # Section 17: USD Preview Surface (if pure_mtlx)
        # -------------------------------------------------------------------
        usd_preview_nodes = [
            (subnet.node('preview_surface'), (3.5, 0.0)),
            (subnet.node('preview_st'), (0.0, 1.5)),
            (subnet.node('preview_basecolor'), (0.0, 0.0)),
            (subnet.node('preview_roughness'), (0.0, -1.5)),
            (subnet.node('preview_output'), (7.0, 0.0)),
        ]
        b_usd_preview = make_box('netbox_usd_preview', 'USD Preview Surface', (0.25, 0.45, 0.5), usd_preview_nodes)

        # -------------------------------------------------------------------
        # Dynamic Multi-Column Positioning
        # -------------------------------------------------------------------
        col0_boxes = [b for b in [b_uv, b_packed] if b]
        col1_boxes = [b for b in [b_bc, b_pm, b_r, b_m, b_n, b_d] if b]
        col2_boxes = [b for b in [b_ao, b_curv, b_op, b_spec, b_trans, b_sss, b_coat, b_em] if b]

        gap_y = 5.0
        gap_x = 7.0

        def _num(v, fallback=0.0):
            return float(v) if isinstance(v, (int, float)) else fallback

        # Column 0 (UV / Packed Textures) - placed to the left of Column 1
        if col0_boxes:
            max_w0 = max((_num(b.size().x(), 5.0) for b in col0_boxes), default=5.0)
            col0_x = -max_w0 - gap_x
            y0 = 0.0
            for b in col0_boxes:
                b.setPosition(hou.Vector2(col0_x, y0))
                y0 = _num(b.position().y(), y0) - _num(b.size().y(), 0.0) - gap_y

        # Column 1 (Primary Textures) - anchored at X = 0.0
        col1_x = 0.0
        y1 = 0.0
        for b in col1_boxes:
            b.setPosition(hou.Vector2(col1_x, y1))
            y1 = _num(b.position().y(), y1) - _num(b.size().y(), 0.0) - gap_y
        max_w1 = max((_num(b.size().x(), 26.0) for b in col1_boxes), default=26.0)

        # Column 2 (Secondary Maps & Parameters) - placed to the right of Column 1
        col2_x = col1_x + max_w1 + gap_x
        y2 = 0.0
        for b in col2_boxes:
            b.setPosition(hou.Vector2(col2_x, y2))
            y2 = _num(b.position().y(), y2) - _num(b.size().y(), 0.0) - gap_y
        max_w2 = max((_num(b.size().x(), 17.0) for b in col2_boxes), default=17.0)

        # Column 3 (Surface Shader & Outputs) - placed to the right of Column 2
        col3_x = col2_x + max_w2 + gap_x
        mid_y = (y1 + y2) / 4.0
        if b_out:
            b_out.setPosition(hou.Vector2(col3_x, mid_y))
            if b_usd_preview:
                b_usd_preview.setPosition(hou.Vector2(col3_x, _num(b_out.position().y(), mid_y) - _num(b_out.size().y(), 0.0) - gap_y))

        # Catch any remaining unboxed nodes into an "Other Parameters" box
        boxed_nodes = set()
        for b in subnet.networkBoxes():
            boxed_nodes.update(b.nodes())
        unboxed = [n for n in subnet.children() if n not in boxed_nodes and not isinstance(n, hou.NetworkBox)]
        if unboxed:
            b_other = make_box('netbox_other', 'Other Parameters', (0.4, 0.4, 0.4),
                               [(n, (i * 3.0, 0.0)) for i, n in enumerate(unboxed)])
            if b_other:
                b_other.setPosition(hou.Vector2(col3_x, y2 - gap_y))

    @MaterialBuilder.suspend_viewport_updates
    def build_volume_material(self, name: str, parent=None):
        node_name = re.sub(r'[^A-Za-z0-9_]', '_', name)
        from ..asset_loader import resolve_material_parent
        parent = resolve_material_parent(parent)
        self._require_node_type(parent, 'kma_pyroshader', 'Karma')
        subnet = parent.createNode('subnet', node_name)
        self._auto_place(parent, subnet)
        with contextlib.suppress(Exception):
            subnet.setMaterialFlag(True)
        with contextlib.suppress(Exception):
            apply_mtlx_builder_parms(subnet)
        output = None
        for child in subnet.children():
            if child.type().name() == 'suboutput':
                output = child
                break
        if output is None:
            output = subnet.createNode('suboutput', 'Material_Outputs_and_AOVs')
        with contextlib.suppress(Exception):
            output.setName('Material_Outputs_and_AOVs')

        props = subnet.createNode('kma_material_properties', 'material_properties')
        # kma_pyroshader's onCreated callback auto-wires its own geomprop binds — don't redo them here.
        shader = subnet.createNode('kma_pyroshader', 'pyroshader')
        aov_scatter = subnet.createNode('kma_aov', 'aov_aov_scatter')
        aov_fire = subnet.createNode('kma_aov', 'aov_aov_fire')
        _set_parm(aov_scatter, 'name', 'aov_scatter')
        _set_parm(aov_fire, 'name', 'aov_fire')

        # suboutput sockets: 0=Properties, 1=Volume, 2/3=AOVs (native ordering)
        output.setInput(0, props, 0)
        output.setInput(1, shader, 0)
        output.setInput(2, aov_scatter, 0)
        output.setInput(3, aov_fire, 0)
        aov_scatter.setInput(0, shader, 1)
        aov_fire.setInput(0, shader, 2)

        with contextlib.suppress(Exception):
            for b in list(subnet.networkBoxes()):
                b.destroy()
            b_props = subnet.createNetworkBox('netbox_props')
            b_props.setComment('Material Properties')
            b_props.setColor(hou.Color((0.35, 0.45, 0.55)))
            props.setPosition(hou.Vector2(0.0, 0.0))
            b_props.addNode(props)
            in1 = subnet.node('subinput1') or subnet.node('inputs')
            if in1:
                in1.setPosition(hou.Vector2(0.0, 2.0))
                b_props.addNode(in1)
            b_props.fitAroundContents()

            # Catch any geompropvalue nodes created by kma_pyroshader
            geom_props = [c for c in subnet.children() if 'geomprop' in c.type().name().lower()]
            if geom_props:
                b_geom = subnet.createNetworkBox('netbox_geomprops')
                b_geom.setComment('Geometry Properties')
                b_geom.setColor(hou.Color((0.3, 0.45, 0.4)))
                for i, gp in enumerate(geom_props):
                    gp.setPosition(hou.Vector2(i * 2.5, -4.0))
                    b_geom.addNode(gp)
                b_geom.fitAroundContents()

            b_vol = subnet.createNetworkBox('netbox_volume')
            b_vol.setComment('Volume Shader')
            b_vol.setColor(hou.Color((0.75, 0.45, 0.2)))
            shader.setPosition(hou.Vector2(4.0, 0.0))
            b_vol.addNode(shader)
            b_vol.fitAroundContents()

            b_aov = subnet.createNetworkBox('netbox_aovs')
            b_aov.setComment('AOVs')
            b_aov.setColor(hou.Color((0.4, 0.35, 0.3)))
            aov_scatter.setPosition(hou.Vector2(8.0, 1.0))
            aov_fire.setPosition(hou.Vector2(8.0, -1.0))
            b_aov.addNode(aov_scatter)
            b_aov.addNode(aov_fire)
            b_aov.fitAroundContents()

            b_out = subnet.createNetworkBox('netbox_output')
            b_out.setComment('Material Outputs')
            b_out.setColor(hou.Color((0.2, 0.5, 0.3)))
            output.setPosition(hou.Vector2(12.0, 0.0))
            b_out.addNode(output)
            b_out.fitAroundContents()

        return subnet

    def build_hdri(self, name: str, hdri_path: str, drop_pos=None):
        """Set environment map on the selected Karma sky light, or create a new one."""
        selected = hou.selectedNodes()
        dome = None
        created = False
        if selected:
            t = selected[0].type().name()
            # env_map capability test — a name-only match catches the Karma ROP /
            # karmarenderproperties and silently no-ops on them
            if ('envlight' in t or 'karma' in t.lower()) and selected[0].parm('env_map') is not None:
                dome = selected[0]

        if dome is None:
            obj = hou.node('/obj')
            node_name = re.sub(r'[^A-Za-z0-9_]', '_', name)
            dome = obj.createNode('envlight', node_name)
            created = True

        try:
            p = dome.parm('env_map')
            if p:
                p.set(hdri_path)
            if created and drop_pos is not None:
                dome.setPosition(drop_pos)
        except Exception:
            pass

    @staticmethod
    def _make_pm_toggle(subnet):
        """Create the use_puzzlematte toggle parameter node."""
        node = subnet.createNode('parameter', 'use_puzzlematte')
        try:
            node.parm('parmscope').set('subnet')
            node.parm('parmname').set('use_puzzlematte')
            node.parm('parmlabel').set('Use Puzzlematte')
            node.parm('parmtype').set(2)   # Toggle
            node.parm('toggledef').set(1)
        except Exception:
            pass
        return node

    @staticmethod
    def _make_pm_color(subnet, parmname: str, parmlabel: str, default: tuple):
        """Create a Color (RGB) subnet parameter node for puzzle-matte palette."""
        node = subnet.createNode('parameter', parmname)
        try:
            node.parm('parmscope').set('subnet')
            node.parm('parmname').set(parmname)
            node.parm('parmlabel').set(parmlabel)
            node.parm('parmtype').set(19)  # Color (RGB)
            node.parm('colordefr').set(default[0])
            node.parm('colordefg').set(default[1])
            node.parm('colordefb').set(default[2])
            node.parm('hidewhen').set('{ use_puzzlematte == 0 }')
        except Exception:
            pass
        return node

    def _create_texture_parm_node(self, subnet, channel: str, path: str):
        """Create an exposed subnet connector / parameter node holding the texture file path.

        Exposes a file parameter on the subnet so the path can be easily viewed and modified.
        Downstream image nodes connect into this node instead of hardcoding the file path.
        """
        ch_lower = channel.lower()
        if ch_lower in ('metallic', 'metal', 'metalness'):
            ch_lower = 'metalness'
        elif ch_lower in ('diffuse', 'albedo', 'col'):
            ch_lower = 'basecolor'
        elif ch_lower in ('nor', 'nrm'):
            ch_lower = 'normal'
        elif ch_lower in ('disp', 'height'):
            ch_lower = 'displacement'
        elif ch_lower in ('ambient_occlusion', 'ambientocclusion'):
            ch_lower = 'ao'

        pnode_name = f"{ch_lower}_file"
        pnode = subnet.node(pnode_name)
        if pnode is None:
            pnode = subnet.createNode('parameter', pnode_name)
        parm_name = f"{ch_lower}_texture"
        label = _CHANNEL_LABELS.get(ch_lower, channel.replace('_', ' ').title())

        pnode.parm('parmtype').set('file')
        pnode.parm('filedef').set(path or '')
        pnode.parm('parmname').set(parm_name)
        pnode.parm('parmlabel').set(label)
        pnode.parm('parmscope').set('subnet')
        with contextlib.suppress(Exception):
            pnode.parm('hasconnector').set(1)

        sp = subnet.parm(parm_name)
        if sp is not None:
            with contextlib.suppress(Exception):
                sp.set(path or '')

        return pnode

    def _create_toggle_parm_node(self, subnet, parm_name: str, label: str, defval: int = 0):
        """Create an exposed toggle parameter node on the subnet."""
        pnode_name = f"{parm_name}_parm"
        pnode = subnet.node(pnode_name)
        if pnode is None:
            pnode = subnet.createNode('parameter', pnode_name)
        pnode.parm('parmtype').set('toggle')
        pnode.parm('toggledef').set(int(defval))
        pnode.parm('parmname').set(parm_name)
        pnode.parm('parmlabel').set(label)
        pnode.parm('parmscope').set('subnet')
        with contextlib.suppress(Exception):
            pnode.parm('hasconnector').set(1)

        sp = subnet.parm(parm_name)
        if sp is not None:
            with contextlib.suppress(Exception):
                sp.set(int(defval))

        return pnode

    def _create_float_parm_node(self, subnet, parm_name: str, label: str, defval: float = 1.0,
                                min_val: Optional[float] = None, max_val: Optional[float] = None):
        """Create an exposed float parameter node on the subnet (e.g. for scale / multiplier)."""
        pnode_name = f"{parm_name}_parm"
        pnode = subnet.node(pnode_name)
        if pnode is None:
            pnode = subnet.createNode('parameter', pnode_name)
        pnode.parm('parmtype').set('float')
        pnode.parm('floatdef').set(float(defval))
        pnode.parm('parmname').set(parm_name)
        pnode.parm('parmlabel').set(label)
        pnode.parm('parmscope').set('subnet')
        if min_val is not None:
            with contextlib.suppress(Exception):
                pnode.parm('rangeflt1').set(float(min_val))
        if max_val is not None:
            with contextlib.suppress(Exception):
                pnode.parm('rangeflt2').set(float(max_val))
        with contextlib.suppress(Exception):
            pnode.parm('hasconnector').set(1)

        sp = subnet.parm(parm_name)
        if sp is not None:
            with contextlib.suppress(Exception):
                sp.set(float(defval))

        return pnode

    def _create_color_parm_node(self, subnet, parm_name: str, label: str,
                                defval: Tuple[float, float, float] = (1.0, 1.0, 1.0)):
        """Create an exposed color3 subnet connector / parameter node."""
        pnode_name = f"{parm_name}_parm"
        pnode = subnet.node(pnode_name)
        if pnode is None:
            pnode = subnet.createNode('parameter', pnode_name)
        pnode.parm('parmtype').set(19)  # Color (RGB)
        pnode.parm('colordefr').set(float(defval[0]))
        pnode.parm('colordefg').set(float(defval[1]))
        pnode.parm('colordefb').set(float(defval[2]))
        pnode.parm('parmname').set(parm_name)
        pnode.parm('parmlabel').set(label)
        pnode.parm('parmscope').set('subnet')
        with contextlib.suppress(Exception):
            pnode.parm('hasconnector').set(1)

        sp = subnet.parmTuple(parm_name)
        if sp is not None:
            with contextlib.suppress(Exception):
                sp.set(defval)

        return pnode

    def _create_string_parm_node(self, subnet, parm_name: str, label: str, defval: str = ''):
        """Create an exposed string parameter node on the subnet."""
        pnode_name = f"{parm_name}_parm"
        pnode = subnet.node(pnode_name)
        if pnode is None:
            pnode = subnet.createNode('parameter', pnode_name)
        pnode.parm('parmtype').set('string')
        pnode.parm('stringdef').set(str(defval))
        pnode.parm('parmname').set(parm_name)
        pnode.parm('parmlabel').set(label)
        pnode.parm('parmscope').set('subnet')
        with contextlib.suppress(Exception):
            pnode.parm('hasconnector').set(1)

        sp = subnet.parm(parm_name)
        if sp is not None:
            with contextlib.suppress(Exception):
                sp.set(str(defval))

        return pnode

    def _create_primvar_reader(self, subnet, node_name: str, signature: str, parm_name_node, default_val=1.0):
        """Create an mtlxgeompropvalue node driven by a string parameter node."""
        gp = subnet.createNode('mtlxgeompropvalue', node_name)
        sig = 'default' if signature in ('float', 'default') else signature
        with contextlib.suppress(Exception):
            gp.parm('signature').set(sig)
        if signature == 'color3':
            c_val = default_val if isinstance(default_val, (tuple, list)) else (1.0, 1.0, 1.0)
            with contextlib.suppress(Exception):
                gp.parm('default_color3r').set(float(c_val[0]))
                gp.parm('default_color3g').set(float(c_val[1]))
                gp.parm('default_color3b').set(float(c_val[2]))
        elif signature == 'float':
            f_val = float(default_val if isinstance(default_val, (int, float)) else 1.0)
            with contextlib.suppress(Exception):
                gp.parm('default').set(f_val)
        if parm_name_node is not None:
            with contextlib.suppress(Exception):
                gp.setNamedInput('geomprop', parm_name_node, 0)
        return gp

    def _build_uber_parm_template_group(self, subnet, ramp_nodes: Optional[Dict[str, Any]] = None,
                                        tex_node_type: str = 'mtlximage'):
        """Organize subnet parameters into grouped section tabs and bind ramp nodes."""
        ptg = subnet.parmTemplateGroup()
        builder_folder = ptg.find('folder1')

        new_ptg = hou.ParmTemplateGroup()
        if builder_folder is not None:
            new_ptg.append(builder_folder)

        tabs = hou.FolderParmTemplate('tabs', 'Material', folder_type=hou.folderType.Tabs)

        if tex_node_type == 'kma_hextiled_triplanar':
            uv_tab = ('f_uv', 'Projection & Triplanar', [
                'triplanar_blend',
                '---sep_uv_rot_primvar---',
                'use_rotation_primvar',
                'rotation_primvar_name',
                '---sep_hextile---',
                'hextile_size',
                'hextile_scale',
                'hextile_falloff',
                'hextile_contrast',
                'hextile_rot',
                'hextile_rand_rot',
                'hextile_rand_scale',
                'hextile_weightexp',
                'hextile_seed',
            ])
        elif tex_node_type == 'kma_hextiled_texture':
            uv_tab = ('f_uv', 'UV & Hex Tiling', [
                'scale',
                'offset',
                'rotate',
                '---sep_uv_rot_primvar---',
                'use_rotation_primvar',
                'rotation_primvar_name',
                '---sep_hextile---',
                'hextile_size',
                'hextile_scale',
                'hextile_falloff',
                'hextile_contrast',
                'hextile_rot',
                'hextile_rand_rot',
                'hextile_rand_scale',
                'hextile_weightexp',
                'hextile_seed',
            ])
        else:
            uv_tab = ('f_uv', 'UV Coordinates', [
                'scale',
                'offset',
                'rotate',
                '---sep_uv_rot_primvar---',
                'use_rotation_primvar',
                'rotation_primvar_name',
            ])

        tab_specs = [
            ('f_base', 'Base & Color', [
                'basecolor_texture',
                'use_basecolor_texture',
                'basecolor_tex_strength',
                'base_color',
                'base_weight',
                'base_diffuse_roughness',
                '---sep_bc_primvar---',
                'use_color_primvar',
                'color_primvar_name',
                '---sep_bc_ramp---',
                'use_basecolor_ramp',
                ('basecolor_ramp', 'Base Color Ramp', 'color'),
                '---sep_bc_cc---',
                'basecolor_hue',
                'basecolor_saturation',
                'basecolor_gamma',
                'basecolor_contrast',
                'basecolor_exposure',
                'basecolor_gain',
                'basecolor_lift',
            ]),
            ('f_rough_metal', 'Roughness & Metal', [
                'roughness_texture',
                'use_roughness_texture',
                'specular_roughness',
                'roughness_scale',
                '---sep_r_primvar---',
                'use_roughness_primvar',
                'roughness_primvar_name',
                '---sep_r_ramp---',
                'use_roughness_ramp',
                ('roughness_ramp', 'Roughness Ramp', 'float'),
                'specular_roughness_anisotropy',
                'arm_texture',
                'roughness_ort_texture',
                '---sep_metal---',
                'metalness_texture',
                'use_metalness_texture',
                'base_metalness',
                'metalness_scale',
                '---sep_m_primvar---',
                'use_metalness_primvar',
                'metalness_primvar_name',
                '---sep_m_ramp---',
                'use_metalness_ramp',
                ('metalness_ramp', 'Metalness Ramp', 'float'),
                '---sep_spec---',
                'specular_weight',
                'specular_color',
                'specular_ior',
            ]),
            ('f_geom', 'Normal & Disp', [
                'normal_texture',
                'use_normal_texture',
                'normal_height',
                'normal_scale',
                '---sep_disp---',
                'displacement_texture',
                'use_displacement_texture',
                'displacement_scale',
                '---sep_disp_ramp---',
                'use_displacement_ramp',
                ('displacement_ramp', 'Displacement Ramp', 'float'),
                '---sep_geom_op---',
                'opacity_texture',
                'use_opacity_texture',
                'geometry_opacity',
                '---sep_op_primvar---',
                'use_opacity_primvar',
                'opacity_primvar_name',
                '---sep_op_ramp---',
                'use_opacity_ramp',
                ('opacity_ramp', 'Opacity Ramp', 'float'),
            ]),
            ('f_ao_curv', 'AO & Curvature', [
                'ao_texture',
                'use_ao_texture',
                '---sep_ao_primvar---',
                'use_ao_primvar',
                'ao_primvar_name',
                'use_sp_mask_ao',
                '---sep_ao_karma---',
                'use_karma_ao',
                'karma_ao_distance',
                'karma_ao_coneangle',
                '---sep_ao_tint---',
                'ao_strength',
                'ao_color',
                '---sep_ao_ramp---',
                'use_ao_ramp',
                ('ao_ramp', 'AO Ramp', 'float'),
                '---sep_curv---',
                'use_curvature_effect',
                'curvature_source',
                'curvature_primvar_name',
                'karma_curv_radius',
                'karma_curv_samples',
                'curv_edge_color',
                'curv_edge_strength',
                'curv_cavity_color',
                'curv_cavity_strength',
                'curv_roughness_offset',
            ]),
            uv_tab,
            ('f_coat_sss', 'Coat, SSS & Trans', [
                'coat_weight',
                'coat_color',
                'coat_roughness',
                'coat_ior',
                'coat_darkening',
                '---sep_fuzz---',
                'fuzz_weight',
                'fuzz_color',
                'fuzz_roughness',
                '---sep_sss---',
                'subsurface_weight',
                'subsurface_color',
                'subsurface_radius',
                'subsurface_radius_scale',
                'subsurface_scatter_anisotropy',
                'translucency_texture',
                '---sep_trans---',
                'transmission_weight',
                'transmission_color',
                'transmission_depth',
                'transmission_scatter',
                'transmission_scatter_anisotropy',
                'transmission_dispersion_scale',
            ]),
            ('f_em', 'Emission', [
                'emission_luminance',
                'emission_color',
                'emissive_texture',
                '---sep_em_primvar---',
                'use_emission_primvar',
                'emission_primvar_name',
            ]),
        ]

        primvar_conditionals = {
            'color_primvar_name': '{ use_color_primvar == 0 }',
            'roughness_primvar_name': '{ use_roughness_primvar == 0 }',
            'metalness_primvar_name': '{ use_metalness_primvar == 0 }',
            'emission_primvar_name': '{ use_emission_primvar == 0 }',
            'ao_primvar_name': '{ use_ao_primvar == 0 }',
            'opacity_primvar_name': '{ use_opacity_primvar == 0 }',
            'rotation_primvar_name': '{ use_rotation_primvar == 0 }',
        }

        hide_conditionals = {
            'basecolor_ramp': '{ use_basecolor_ramp == 0 }',
            'roughness_ramp': '{ use_roughness_ramp == 0 }',
            'metalness_ramp': '{ use_metalness_ramp == 0 }',
            'displacement_ramp': '{ use_displacement_ramp == 0 }',
            'opacity_ramp': '{ use_opacity_ramp == 0 }',
            'ao_ramp': '{ use_ao_ramp == 0 }',
            'karma_ao_distance': '{ use_karma_ao == 0 }',
            'karma_ao_coneangle': '{ use_karma_ao == 0 }',
            'curvature_source': '{ use_curvature_effect == 0 }',
            'curvature_primvar_name': '{ use_curvature_effect == 0 } { curvature_source != 2 }',
            'karma_curv_radius': '{ use_curvature_effect == 0 } { curvature_source != 1 }',
            'karma_curv_samples': '{ use_curvature_effect == 0 } { curvature_source != 1 }',
            'curv_edge_color': '{ use_curvature_effect == 0 }',
            'curv_edge_strength': '{ use_curvature_effect == 0 }',
            'curv_cavity_color': '{ use_curvature_effect == 0 }',
            'curv_cavity_strength': '{ use_curvature_effect == 0 }',
            'curv_roughness_offset': '{ use_curvature_effect == 0 }',
        }

        placed_parms = set()

        for folder_name, folder_label, item_list in tab_specs:
            f = hou.FolderParmTemplate(folder_name, folder_label, folder_type=hou.folderType.Simple)
            for item in item_list:
                if isinstance(item, str):
                    if item.startswith('---sep_') and item.endswith('---'):
                        sep_name = item.strip('-')
                        f.addParmTemplate(hou.SeparatorParmTemplate(sep_name))
                    elif item == 'curvature_source' and item not in placed_parms:
                        menu_pt = hou.MenuParmTemplate(
                            'curvature_source',
                            'Curvature Source',
                            menu_items=('0', '1', '2'),
                            menu_labels=(
                                'SP_Paint (mask_rgb.b)',
                                'Karma Raytraced Curvature',
                                'Primvar Attribute',
                            ),
                            default_value=0,
                        )
                        menu_pt.setConditional(hou.parmCondType.HideWhen, hide_conditionals[item])
                        f.addParmTemplate(menu_pt)
                        placed_parms.add(item)
                    else:
                        entry = ptg.find(item)
                        if entry is not None and item not in placed_parms:
                            if item in primvar_conditionals:
                                with contextlib.suppress(Exception):
                                    entry.setConditional(hou.parmCondType.DisableWhen, primvar_conditionals[item])
                            if item in hide_conditionals:
                                with contextlib.suppress(Exception):
                                    entry.setConditional(hou.parmCondType.HideWhen, hide_conditionals[item])
                            f.addParmTemplate(entry)
                            placed_parms.add(item)
                elif isinstance(item, tuple):
                    r_name, r_label, r_kind = item
                    entry = ptg.find(r_name)
                    if entry is not None and r_name not in placed_parms:
                        if r_name in hide_conditionals:
                            with contextlib.suppress(Exception):
                                entry.setConditional(hou.parmCondType.HideWhen, hide_conditionals[r_name])
                        f.addParmTemplate(entry)
                        placed_parms.add(r_name)
                    elif r_name not in placed_parms:
                        if r_kind == 'color':
                            r_pt = hou.RampParmTemplate(r_name, r_label, hou.rampParmType.Color)
                        else:
                            r_pt = hou.RampParmTemplate(r_name, r_label, hou.rampParmType.Float)
                        if r_name in hide_conditionals:
                            with contextlib.suppress(Exception):
                                r_pt.setConditional(hou.parmCondType.HideWhen, hide_conditionals[r_name])
                        f.addParmTemplate(r_pt)
                        placed_parms.add(r_name)
            tabs.addParmTemplate(f)

        # Puzzlematte tab if present
        if ptg.find('use_puzzlematte') is not None:
            f_pm = hou.FolderParmTemplate('f_pm', 'Puzzlematte', folder_type=hou.folderType.Simple)
            for pm_item in ('puzzlematte_texture', 'use_puzzlematte', 'baseColor', 'layer1Color', 'layer2Color', 'layer3Color'):
                entry = ptg.find(pm_item)
                if entry is not None and pm_item not in placed_parms:
                    f_pm.addParmTemplate(entry)
                    placed_parms.add(pm_item)
            tabs.addParmTemplate(f_pm)

        new_ptg.append(tabs)
        try:
            subnet.setParmTemplateGroup(new_ptg)
        except Exception:
            pass

        # Link ramp parameters
        if ramp_nodes:
            for r_parm_name, r_node in ramp_nodes.items():
                if r_node is not None:
                    sp = subnet.parm(r_parm_name)
                    if sp is not None:
                        with contextlib.suppress(Exception):
                            target_p = r_node.parm('vramp') or r_node.parm('ramp')
                            if target_p is not None:
                                target_p.set(sp)

    @staticmethod
    def _make_texture_node(net, channel: str, path: str, is_srgb: bool, signature: str,
                           node_type: str = 'mtlximage', colorspace_override: str = '',
                           transform=None, parm_node=None, hextile_parm_nodes=None):
        """Create a texture node (mtlx or karma) for one texture channel."""
        node_name = tex_node_name(channel, path)
        try:
            node = net.createNode(node_type, node_name)
        except Exception:
            node = net.createNode('mtlximage', node_name)
            node_type = 'mtlximage'

        if parm_node is not None:
            try:
                node.setInput(node.inputIndex('file'), parm_node, 0)
            except Exception:
                p_file = node.parm('file') or node.parm('filename')
                if p_file is not None:
                    p_file.set(path)
        else:
            p_file = node.parm('file') or node.parm('filename')
            if p_file is not None:
                p_file.set(path)

        is_kma = node_type.startswith('kma_')
        if is_kma:
            cs = colorspace_override or ('sRGB' if is_srgb else 'raw')
            p_cs = node.parm('sourceColorSpace')
            if p_cs is not None:
                p_cs.set(cs)
        else:
            cs = colorspace_override or ('srgb_tx' if is_srgb else 'Raw')
            p_cs = node.parm('filecolorspace')
            if p_cs is not None:
                p_cs.set(cs)

        p_sig = node.parm('signature')
        if p_sig is not None:
            if is_kma:
                if channel.lower() in ('normal', 'nor', 'normalmap'):
                    p_sig.set('normals')
                else:
                    p_sig.set('default')
            else:
                _set_parm(node, 'signature', signature)

        if transform is not None and node_type != 'kma_hextiled_triplanar':
            with contextlib.suppress(Exception):
                node.setNamedInput('texcoord', transform, 0)

        if hextile_parm_nodes and node.type().name().startswith('kma_hextiled_'):
            rot_override = hextile_parm_nodes.get('__rot_node')
            pos_override = hextile_parm_nodes.get('__position_node')
            nrm_override = hextile_parm_nodes.get('__normal_node')
            if node_type == 'kma_hextiled_triplanar':
                if pos_override is not None:
                    with contextlib.suppress(Exception):
                        node.setInput(node.inputIndex('position'), pos_override, 0)
                if nrm_override is not None:
                    with contextlib.suppress(Exception):
                        node.setInput(node.inputIndex('normal'), nrm_override, 0)
            for p_target, pnode in hextile_parm_nodes.items():
                if p_target.startswith('__') or pnode is None:
                    continue
                idx = node.inputIndex(p_target)
                src_node = rot_override if (p_target == 'rot' and rot_override is not None) else pnode
                if isinstance(idx, int) and idx >= 0:
                    with contextlib.suppress(Exception):
                        node.setInput(idx, src_node, 0)
                p_local = node.parm(p_target)
                if p_local is not None and src_node is not rot_override:
                    pname = pnode.parm('parmname')
                    pname_str = pname.evalAsString() if pname is not None else pnode.name()
                    with contextlib.suppress(Exception):
                        p_local.setExpression(f'ch("../{pname_str}")')

        if is_kma and channel.lower() not in ('normal', 'nor', 'normalmap'):
            if signature == 'color3':
                conv = net.createNode('mtlxconvert', f'{node.name()}_color3')
                with contextlib.suppress(Exception):
                    conv.parm('signature').set('vector4color3')
                conv.setInput(0, node, 0)
                return conv
            elif signature in ('float', 'default'):
                ext = net.createNode('mtlxextract', f'{node.name()}_float')
                with contextlib.suppress(Exception):
                    ext.parm('signature').set('vector4')
                with contextlib.suppress(Exception):
                    ext.parm('index').set(0)
                ext.setInput(0, node, 0)
                return ext

        return node

    @staticmethod
    def _make_mtlx_image(net, channel: str, path: str, is_srgb: bool, signature: str,
                         colorspace_override: str = '', parm_node=None):
        """Create an mtlximage node for one texture channel."""
        node_name  = tex_node_name(channel, path)
        colorspace = colorspace_override or ('srgb_tx' if is_srgb else 'Raw')

        img = net.createNode('mtlximage', node_name)
        _set_parm(img, 'signature', signature)
        if parm_node is not None:
            try:
                img.setInput(img.inputIndex('file'), parm_node, 0)
            except Exception:
                _set_parm(img, 'file', path)
        else:
            _set_parm(img, 'file', path)
        _set_parm(img, 'filecolorspace', colorspace)
        return img

    @staticmethod
    def _make_mtlx_triplanar(net, channel: str, path: str, is_srgb: bool, signature: str,
                             colorspace_override: str = '', parm_node=None):
        """Create an mtlxtriplanarprojection node for world-space triplanar projection.

        Uses the standard MaterialX ND_triplanarprojection node which accepts file
        inputs (filex/filey/filez) and handles world-space projection internally.
        Falls back to a plain mtlximage node if the node type is unavailable.
        """
        node_name  = tex_node_name(channel, path)
        colorspace = colorspace_override or ('srgb_tx' if is_srgb else 'Raw')
        # Map signature: 'default' → 'float'; preserve 'color3' and 'vector3'
        tp_sig = signature if signature in ('color3', 'vector3') else 'float'

        try:
            tp = net.createNode('mtlxtriplanarprojection', node_name)
            _set_parm(tp, 'signature', tp_sig)
            if parm_node is not None:
                for face_parm in ('filex', 'filey', 'filez'):
                    try:
                        tp.setInput(tp.inputIndex(face_parm), parm_node, 0)
                    except Exception:
                        _set_parm(tp, face_parm, path)
            else:
                for face_parm in ('filex', 'filey', 'filez'):
                    _set_parm(tp, face_parm, path)
            # Colorspace: try single param first, then per-face variants
            for cs_parm in ('filecolorspace',
                            'filexcolorspace', 'fileycolorspace', 'filezcolorspace'):
                _set_parm(tp, cs_parm, colorspace)
            return tp
        except Exception:
            return KarmaBuilder._make_mtlx_image(net, channel, path, is_srgb, signature, parm_node=parm_node)
