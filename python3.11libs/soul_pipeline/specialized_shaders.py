"""Specialized Karma XPU / MaterialX shader builders, preset registry, and exporter.

Provides ready-to-use shader presets tailored for SoulPainter + Solaris workflows:
- `ShaderFoliage` (`presets/ShaderFoliage.json` / `.cpio`): Thin-walled translucent
  botanical shader with cutout opacity, per-leaf/instance HSV + autumn variation,
  and SoulPainter `mask_rgb.g` AO support.
- `ShaderUniversalLight` (`presets/ShaderUniversalLight.json` / `.cpio`): Universal
  emissive practical/neon/flicker shader with 8 Karma-XPU-native animated light types,
  blackbody Kelvin color, Fresnel core glow, optional LED pixel grid, dirty-glass grime,
  and per-instance phase offset.
"""

import contextlib
import json
from pathlib import Path

FORMAT = "soul-native-material-network-v1"

SPECIALIZED_SHADER_PRESETS = (
    {
        "key": "foliage",
        "name": "ShaderFoliage",
        "label": "Universal Foliage Shader",
        "json_filename": "ShaderFoliage.json",
        "cpio_filename": "ShaderFoliage.cpio",
    },
    {
        "key": "universal_light",
        "name": "ShaderUniversalLight",
        "label": "Universal Emissive Light Shader",
        "json_filename": "ShaderUniversalLight.json",
        "cpio_filename": "ShaderUniversalLight.cpio",
    },
)

_PRESET_LOOKUP = {}
for _spec in SPECIALIZED_SHADER_PRESETS:
    _PRESET_LOOKUP[_spec["key"].casefold()] = _spec
    _PRESET_LOOKUP[_spec["name"].casefold()] = _spec


def presets_dir(output_dir=None) -> Path:
    """Return the SoulAssetLib `presets/` directory (or *output_dir* if given)."""
    if output_dir is not None:
        return Path(output_dir)
    return Path(__file__).resolve().parents[2] / "presets"


def _set_colorspace(node, target: str) -> None:
    """Set `filecolorspace` on an `mtlximage` node using case-insensitive menu lookup."""
    parm = node.parm("filecolorspace")
    if parm is None:
        return
    try:
        items = parm.parmTemplate().menuItems()
    except Exception:
        items = ()
    resolved = target
    for item in items:
        if item.casefold() == target.casefold():
            resolved = item
            break
    parm.set(resolved)


def _set_switch_which(sw_node, src_node, out_idx: int = 0) -> None:
    try:
        sw_node.setNamedInput("which", src_node, out_idx)
    except Exception:
        sw_node.setInput(10, src_node, out_idx)


def _make_box(subnet, name: str, comment: str, color_rgb: tuple, node_positions: list):
    import hou

    valid = [(n, pos) for n, pos in node_positions if n is not None]
    if not valid:
        return None
    box = subnet.createNetworkBox(name)
    box.setComment(comment)
    box.setColor(hou.Color(color_rgb))
    for node, (x, y) in valid:
        node.setPosition(hou.Vector2(x, y))
        box.addNode(node)
    box.fitAroundContents()
    return box


def _init_karma_material_subnet(parent_net, subnet_name: str):
    """Create a MaterialX-configured Karma material subnet with standard outputs."""
    from soul_asset_browser.renderers.karma import apply_mtlx_builder_parms

    subnet = parent_net.createNode("subnet", subnet_name)
    with contextlib.suppress(Exception):
        subnet.setShaderLanguageName("MaterialX")
    with contextlib.suppress(Exception):
        subnet.setMaterialFlag(True)

    subin = subnet.node("subinput1")
    if subin is not None:
        subin.setName("inputs")

    out_node = next((c for c in subnet.children() if c.type().name() == "suboutput"), None)
    if out_node is None:
        out_node = subnet.createNode("suboutput", "Material_Outputs_and_AOVs")
    else:
        out_node.setName("Material_Outputs_and_AOVs")
    with contextlib.suppress(Exception):
        out_node.parm("name1").set("surface")
        out_node.parm("name2").set("displacement")

    mat_props = subnet.createNode("kma_material_properties", "material_properties")
    with contextlib.suppress(Exception):
        out_node.setInput(2, mat_props, 0)

    with contextlib.suppress(Exception):
        apply_mtlx_builder_parms(subnet, karma=True)

    return subnet, subin, out_node, mat_props


def _color_parm(name: str, label: str, default: tuple, hide_when: str = None):
    import hou

    pt = hou.FloatParmTemplate(
        name,
        label,
        3,
        default_value=default,
        look=hou.parmLook.ColorSquare,
        naming_scheme=hou.parmNamingScheme.RGBA,
    )
    if hide_when:
        pt.setConditional(hou.parmCondType.HideWhen, hide_when)
    return pt


def _float_parm(
    name: str, label: str, default: float, min_v: float = 0.0, max_v: float = 1.0, hide_when: str = None
):
    import hou

    pt = hou.FloatParmTemplate(name, label, 1, default_value=(default,), min=min_v, max=max_v)
    if hide_when:
        pt.setConditional(hou.parmCondType.HideWhen, hide_when)
    return pt


def _float2_parm(name: str, label: str, default: tuple, hide_when: str = None):
    import hou

    pt = hou.FloatParmTemplate(name, label, 2, default_value=default)
    if hide_when:
        pt.setConditional(hou.parmCondType.HideWhen, hide_when)
    return pt


def _toggle_parm(name: str, label: str, default: bool = False, hide_when: str = None):
    import hou

    pt = hou.ToggleParmTemplate(name, label, default_value=default)
    if hide_when:
        pt.setConditional(hou.parmCondType.HideWhen, hide_when)
    return pt


def _string_parm(name: str, label: str, default: str = "", hide_when: str = None):
    import hou

    pt = hou.StringParmTemplate(name, label, 1, default_value=(default,))
    if hide_when:
        pt.setConditional(hou.parmCondType.HideWhen, hide_when)
    return pt


def _file_parm(name: str, label: str, default: str = "", hide_when: str = None):
    import hou

    pt = hou.StringParmTemplate(
        name,
        label,
        1,
        default_value=(default,),
        string_type=hou.stringParmType.FileReference,
    )
    if hide_when:
        pt.setConditional(hou.parmCondType.HideWhen, hide_when)
    return pt


def _menu_parm(name: str, label: str, items: tuple, labels: tuple, default: int = 0, hide_when: str = None):
    import hou

    pt = hou.MenuParmTemplate(name, label, menu_items=items, menu_labels=labels, default_value=default)
    if hide_when:
        pt.setConditional(hou.parmCondType.HideWhen, hide_when)
    return pt


def _build_tabbed_ptg(subnet, tabs_name: str, tabs_label: str, tab_specs: list) -> None:
    import hou

    ptg = subnet.parmTemplateGroup()
    builder_folder = ptg.find("folder1")
    new_ptg = hou.ParmTemplateGroup()
    if builder_folder is not None:
        new_ptg.append(builder_folder)

    tabs = hou.FolderParmTemplate(tabs_name, tabs_label, folder_type=hou.folderType.Tabs)
    for fname, flabel, entries in tab_specs:
        folder = hou.FolderParmTemplate(fname, flabel, folder_type=hou.folderType.Simple)
        for entry in entries:
            folder.addParmTemplate(entry)
        tabs.addParmTemplate(folder)
    new_ptg.append(tabs)
    subnet.setParmTemplateGroup(new_ptg)


# ==============================================================================
# 1. UNIVERSAL FOLIAGE SHADER
# ==============================================================================

def build_foliage_shader_subnet(parent_net, subnet_name: str = "ShaderFoliage"):
    """Build the MaterialX / Karma XPU universal foliage & botanical shader subnet."""
    import hou
    from soul_pipeline.universal_shaders import apply_mikkt_normalmap_preset

    subnet, subin, out_node, mat_props = _init_karma_material_subnet(parent_net, subnet_name)

    # ------------------------------------------------------------------
    # PARAMETER INTERFACE (5 TABS)
    # ------------------------------------------------------------------
    _build_tabbed_ptg(
        subnet,
        "tabs",
        "Foliage",
        [
            (
                "tab_base",
                "Base & Variation",
                [
                    _file_parm("basecolor_texture", "Base Color Texture"),
                    _toggle_parm("use_basecolor_texture", "Use Base Color Texture", False),
                    _color_parm("base_color", "Base Color / Tint", (0.22, 0.42, 0.14)),
                    hou.SeparatorParmTemplate("sep_bc_pv"),
                    _toggle_parm("use_color_primvar", "Multiply Vertex Color (displayColor)", False),
                    _string_parm(
                        "color_primvar_name",
                        "Color Primvar Name",
                        "displayColor",
                        hide_when="{ use_color_primvar == 0 }",
                    ),
                    hou.SeparatorParmTemplate("sep_var"),
                    _toggle_parm("enable_variation", "Enable Per-Leaf / Instance Variation", True),
                    _menu_parm(
                        "variation_source",
                        "Variation Source",
                        ("0", "1"),
                        ("World Cell Noise (Auto)", "Primvar Attribute"),
                        default=0,
                        hide_when="{ enable_variation == 0 }",
                    ),
                    _string_parm(
                        "variation_primvar_name",
                        "Variation Primvar Name",
                        "id",
                        hide_when="{ enable_variation == 0 } { variation_source != 1 }",
                    ),
                    _float_parm(
                        "variation_cell_scale",
                        "Cell Noise Scale",
                        2.5,
                        0.05,
                        25.0,
                        hide_when="{ enable_variation == 0 } { variation_source != 0 }",
                    ),
                    _float_parm(
                        "hue_variation",
                        "Hue Variation",
                        0.04,
                        0.0,
                        0.5,
                        hide_when="{ enable_variation == 0 }",
                    ),
                    _float_parm(
                        "sat_variation",
                        "Saturation Variation",
                        0.15,
                        0.0,
                        1.0,
                        hide_when="{ enable_variation == 0 }",
                    ),
                    _float_parm(
                        "val_variation",
                        "Value Variation",
                        0.2,
                        0.0,
                        1.0,
                        hide_when="{ enable_variation == 0 }",
                    ),
                    _float_parm(
                        "autumn_dry_amount",
                        "Autumn / Dry Leaf Amount",
                        0.0,
                        0.0,
                        1.0,
                        hide_when="{ enable_variation == 0 }",
                    ),
                    _color_parm(
                        "autumn_dry_color",
                        "Autumn / Dry Leaf Color",
                        (0.65, 0.38, 0.10),
                        hide_when="{ enable_variation == 0 }",
                    ),
                ],
            ),
            (
                "tab_trans",
                "Translucency & SSS",
                [
                    _toggle_parm("thin_walled", "Thin-Walled Geometry", True),
                    _float_parm("translucency_weight", "Translucency Weight", 0.45, 0.0, 1.0),
                    _menu_parm(
                        "translucency_mode",
                        "Translucency Color Source",
                        ("0", "1", "2"),
                        ("Auto-Tint from Base Color", "Translucency Texture Map", "Custom Color"),
                        default=0,
                    ),
                    _file_parm(
                        "translucency_texture",
                        "Translucency Texture",
                        hide_when="{ translucency_mode != 1 }",
                    ),
                    _color_parm(
                        "translucency_tint",
                        "Translucency Tint",
                        (0.85, 1.0, 0.35),
                        hide_when="{ translucency_mode == 2 }",
                    ),
                    _color_parm(
                        "translucency_color",
                        "Custom Translucency Color",
                        (0.45, 0.72, 0.15),
                        hide_when="{ translucency_mode != 2 }",
                    ),
                    _float_parm("subsurface_anisotropy", "Forward Scatter Anisotropy", 0.4, -1.0, 1.0),
                ],
            ),
            (
                "tab_rough",
                "Roughness & Specular",
                [
                    _file_parm("roughness_texture", "Roughness Texture"),
                    _toggle_parm("use_roughness_texture", "Use Roughness Texture", False),
                    _float_parm("roughness", "Roughness", 0.38, 0.0, 1.0),
                    _float_parm("roughness_scale", "Roughness Scale", 1.0, 0.0, 3.0),
                    hou.SeparatorParmTemplate("sep_spec"),
                    _float_parm("specular_weight", "Specular Weight", 0.6, 0.0, 1.0),
                    _float_parm("specular_ior", "Specular IOR", 1.45, 1.0, 2.5),
                    hou.SeparatorParmTemplate("sep_coat_fuzz"),
                    _float_parm("coat_weight", "Waxy Coat Weight", 0.15, 0.0, 1.0),
                    _float_parm("coat_roughness", "Waxy Coat Roughness", 0.2, 0.0, 1.0),
                    _float_parm("fuzz_weight", "Velvet Fuzz Weight", 0.0, 0.0, 1.0),
                    _float_parm("fuzz_roughness", "Velvet Fuzz Roughness", 0.5, 0.0, 1.0),
                ],
            ),
            (
                "tab_norm_op",
                "Normal & Opacity",
                [
                    _file_parm("normal_texture", "Normal Map Texture"),
                    _toggle_parm("use_normal_texture", "Use Normal Texture", False),
                    _float_parm("normal_scale", "Normal Scale", 1.0, 0.0, 5.0),
                    hou.SeparatorParmTemplate("sep_op"),
                    _file_parm("opacity_texture", "Opacity / Alpha Texture"),
                    _toggle_parm("use_opacity_texture", "Use Opacity Texture", False),
                    _toggle_parm("opacity_cutout", "Enable Cutout Alpha", True),
                    _float_parm(
                        "opacity_cutoff",
                        "Cutout Threshold",
                        0.5,
                        0.0,
                        1.0,
                        hide_when="{ opacity_cutout == 0 }",
                    ),
                    _float_parm(
                        "opacity_softness",
                        "Cutout Edge Softness",
                        0.02,
                        0.001,
                        0.5,
                        hide_when="{ opacity_cutout == 0 }",
                    ),
                    _float_parm("base_opacity", "Opacity Multiplier", 1.0, 0.0, 1.0),
                ],
            ),
            (
                "tab_uv_ao",
                "UV & AO",
                [
                    _float2_parm("uv_scale", "UV Scale", (1.0, 1.0)),
                    _float2_parm("uv_offset", "UV Offset", (0.0, 0.0)),
                    _float_parm("uv_rotate", "UV Rotate (Deg)", 0.0, -180.0, 180.0),
                    hou.SeparatorParmTemplate("sep_ao"),
                    _toggle_parm("use_ao_texture", "Use AO Texture", False),
                    _file_parm("ao_texture", "AO Texture", hide_when="{ use_ao_texture == 0 }"),
                    _toggle_parm("use_sp_mask_ao", "Use SP_Paint AO (mask_rgb.g)", False),
                    _float_parm("ao_strength", "AO Strength", 0.5, 0.0, 1.0),
                ],
            ),
        ],
    )

    # ------------------------------------------------------------------
    # UV TRANSFORM
    # ------------------------------------------------------------------
    texcoord = subnet.createNode("mtlxtexcoord", "uv_coord")
    with contextlib.suppress(Exception):
        texcoord.parm("signature").set("vector2")
    place2d = subnet.createNode("mtlxplace2d", "uv_transform")
    place2d.setInput(0, texcoord, 0)
    place2d.parm("scalex").setExpression('ch("../uv_scalex")')
    place2d.parm("scaley").setExpression('ch("../uv_scaley")')
    place2d.parm("offsetx").setExpression('ch("../uv_offsetx")')
    place2d.parm("offsety").setExpression('ch("../uv_offsety")')
    place2d.parm("rotate").setExpression('ch("../uv_rotate")')

    # ------------------------------------------------------------------
    # BASE COLOR + VERTEX COLOR
    # ------------------------------------------------------------------
    bc_const = subnet.createNode("mtlxconstant", "base_color_const")
    bc_const.parm("signature").set("color3")
    bc_const.parm("value_color3r").setExpression('ch("../base_colorr")')
    bc_const.parm("value_color3g").setExpression('ch("../base_colorg")')
    bc_const.parm("value_color3b").setExpression('ch("../base_colorb")')

    bc_tex = subnet.createNode("mtlximage", "basecolor_tex")
    bc_tex.parm("signature").set("color3")
    bc_tex.parm("file").setExpression('chs("../basecolor_texture")')
    _set_colorspace(bc_tex, "srgb_tx")
    bc_tex.setInput(3, place2d, 0)

    bc_tinted = subnet.createNode("mtlxmultiply", "basecolor_tex_tint")
    bc_tinted.parm("signature").set("color3")
    bc_tinted.setInput(0, bc_tex, 0)
    bc_tinted.setInput(1, bc_const, 0)

    bc_sw = subnet.createNode("mtlxswitch", "basecolor_switch")
    bc_sw.parm("signature").set("color3I")
    bc_sw.setInput(0, bc_const, 0)
    bc_sw.setInput(1, bc_tinted, 0)
    bc_sw.parm("which").setExpression('ch("../use_basecolor_texture")')

    bc_pv = subnet.createNode("mtlxgeompropvalue", "color_primvar")
    bc_pv.parm("signature").set("color3")
    bc_pv.parm("geomprop").setExpression('chs("../color_primvar_name")')
    bc_pv.parm("default_color3r").set(1.0)
    bc_pv.parm("default_color3g").set(1.0)
    bc_pv.parm("default_color3b").set(1.0)

    bc_pv_mult = subnet.createNode("mtlxmultiply", "basecolor_primvar_mult")
    bc_pv_mult.parm("signature").set("color3")
    bc_pv_mult.setInput(0, bc_sw, 0)
    bc_pv_mult.setInput(1, bc_pv, 0)

    bc_pv_sw = subnet.createNode("mtlxswitch", "basecolor_primvar_switch")
    bc_pv_sw.parm("signature").set("color3I")
    bc_pv_sw.setInput(0, bc_sw, 0)
    bc_pv_sw.setInput(1, bc_pv_mult, 0)
    bc_pv_sw.parm("which").setExpression('ch("../use_color_primvar")')

    # ------------------------------------------------------------------
    # PER-LEAF / INSTANCE VARIATION (HSV + AUTUMN/DRY BLEND)
    # ------------------------------------------------------------------
    var_pos = subnet.createNode("mtlxposition", "var_pos_world")
    var_pos.parm("space").set("world")

    var_pos_scale = subnet.createNode("mtlxmultiply", "var_pos_scale")
    var_pos_scale.parm("signature").set("vector3FA")
    var_pos_scale.setInput(0, var_pos, 0)
    var_pos_scale.parm("in2").setExpression('ch("../variation_cell_scale")')

    var_cell = subnet.createNode("mtlxcellnoise3d", "var_cell_noise")
    var_cell.setInput(0, var_pos_scale, 0)

    var_pv = subnet.createNode("mtlxgeompropvalue", "var_primvar")
    var_pv.parm("geomprop").setExpression('chs("../variation_primvar_name")')
    var_pv.parm("default").set(0.0)

    var_pv_mul = subnet.createNode("mtlxmultiply", "var_primvar_hash_mul")
    var_pv_mul.setInput(0, var_pv, 0)
    var_pv_mul.parm("in2").set(0.618034)

    var_pv_fract = subnet.createNode("mtlxfract", "var_primvar_fract")
    var_pv_fract.setInput(0, var_pv_mul, 0)

    var_hash_sw = subnet.createNode("mtlxswitch", "var_hash_switch")
    var_hash_sw.parm("signature").set("floatI")
    var_hash_sw.setInput(0, var_cell, 0)
    var_hash_sw.setInput(1, var_pv_fract, 0)
    var_hash_sw.parm("which").setExpression('ch("../variation_source")')

    const_half = subnet.createNode("mtlxconstant", "var_const_half")
    const_half.parm("value").set(0.5)
    const_one = subnet.createNode("mtlxconstant", "var_const_one")
    const_one.parm("value").set(1.0)
    const_two = subnet.createNode("mtlxconstant", "var_const_two")
    const_two.parm("value").set(2.0)

    var_sub = subnet.createNode("mtlxsubtract", "var_center_sub")
    var_sub.setInput(0, var_hash_sw, 0)
    var_sub.setInput(1, const_half, 0)

    var_signed = subnet.createNode("mtlxmultiply", "var_signed")
    var_signed.setInput(0, var_sub, 0)
    var_signed.setInput(1, const_two, 0)

    var_hue_off = subnet.createNode("mtlxmultiply", "var_hue_offset")
    var_hue_off.setInput(0, var_signed, 0)
    var_hue_off.parm("in2").setExpression('ch("../hue_variation")')

    var_sat_off = subnet.createNode("mtlxmultiply", "var_sat_offset")
    var_sat_off.setInput(0, var_signed, 0)
    var_sat_off.parm("in2").setExpression('ch("../sat_variation")')

    var_sat_mul = subnet.createNode("mtlxadd", "var_sat_mult")
    var_sat_mul.setInput(0, const_one, 0)
    var_sat_mul.setInput(1, var_sat_off, 0)

    var_val_off = subnet.createNode("mtlxmultiply", "var_val_offset")
    var_val_off.setInput(0, var_signed, 0)
    var_val_off.parm("in2").setExpression('ch("../val_variation")')

    var_val_mul = subnet.createNode("mtlxadd", "var_val_mult")
    var_val_mul.setInput(0, const_one, 0)
    var_val_mul.setInput(1, var_val_off, 0)

    var_hsv_amt = subnet.createNode("mtlxcombine3", "var_hsv_amount")
    var_hsv_amt.parm("signature").set("vector3")
    var_hsv_amt.setInput(0, var_hue_off, 0)
    var_hsv_amt.setInput(1, var_sat_mul, 0)
    var_hsv_amt.setInput(2, var_val_mul, 0)

    var_hsv = subnet.createNode("mtlxhsvadjust", "var_hsv_adjust")
    var_hsv.setInput(0, bc_pv_sw, 0)
    var_hsv.setInput(1, var_hsv_amt, 0)

    autumn_col = subnet.createNode("mtlxconstant", "autumn_dry_color_const")
    autumn_col.parm("signature").set("color3")
    autumn_col.parm("value_color3r").setExpression('ch("../autumn_dry_colorr")')
    autumn_col.parm("value_color3g").setExpression('ch("../autumn_dry_colorg")')
    autumn_col.parm("value_color3b").setExpression('ch("../autumn_dry_colorb")')

    autumn_fac = subnet.createNode("mtlxmultiply", "autumn_factor")
    autumn_fac.setInput(0, var_hash_sw, 0)
    autumn_fac.parm("in2").setExpression('ch("../autumn_dry_amount")')

    autumn_clamp = subnet.createNode("mtlxclamp", "autumn_clamp")
    autumn_clamp.setInput(0, autumn_fac, 0)
    autumn_clamp.parm("low").set(0.0)
    autumn_clamp.parm("high").set(1.0)

    autumn_mix = subnet.createNode("mtlxmix", "autumn_mix")
    autumn_mix.parm("signature").set("color3")
    autumn_mix.setInput(0, autumn_col, 0)
    autumn_mix.setInput(1, var_hsv, 0)
    autumn_mix.setInput(2, autumn_clamp, 0)

    var_sw = subnet.createNode("mtlxswitch", "var_enable_switch")
    var_sw.parm("signature").set("color3I")
    var_sw.setInput(0, bc_pv_sw, 0)
    var_sw.setInput(1, autumn_mix, 0)
    var_sw.parm("which").setExpression('ch("../enable_variation")')

    # ------------------------------------------------------------------
    # AO (TEXTURE + SP_PAINT mask_rgb.g)
    # ------------------------------------------------------------------
    ao_const = subnet.createNode("mtlxconstant", "ao_const_one")
    ao_const.parm("value").set(1.0)

    ao_tex = subnet.createNode("mtlximage", "ao_tex")
    ao_tex.parm("signature").set("default")
    ao_tex.parm("file").setExpression('chs("../ao_texture")')
    _set_colorspace(ao_tex, "Raw")
    ao_tex.setInput(3, place2d, 0)

    ao_tex_sw = subnet.createNode("mtlxswitch", "ao_tex_switch")
    ao_tex_sw.parm("signature").set("floatI")
    ao_tex_sw.setInput(0, ao_const, 0)
    ao_tex_sw.setInput(1, ao_tex, 0)
    ao_tex_sw.parm("which").setExpression('ch("../use_ao_texture")')

    sp_mask_rgb = subnet.createNode("mtlxgeompropvalue", "sp_mask_rgb")
    sp_mask_rgb.parm("signature").set("vector3")
    sp_mask_rgb.parm("geomprop").set("mask_rgb")
    sp_mask_rgb.parm("default_vector3x").set(1.0)
    sp_mask_rgb.parm("default_vector3y").set(1.0)
    sp_mask_rgb.parm("default_vector3z").set(0.5)

    sp_mask_sep = subnet.createNode("mtlxseparate3v", "sp_mask_rgb_sep")
    sp_mask_sep.setInput(0, sp_mask_rgb, 0)

    sp_ao_mul = subnet.createNode("mtlxmultiply", "sp_mask_ao_mult")
    sp_ao_mul.setInput(0, ao_tex_sw, 0)
    sp_ao_mul.setInput(1, sp_mask_sep, 1)

    sp_ao_sw = subnet.createNode("mtlxswitch", "sp_mask_ao_switch")
    sp_ao_sw.parm("signature").set("floatI")
    sp_ao_sw.setInput(0, ao_tex_sw, 0)
    sp_ao_sw.setInput(1, sp_ao_mul, 0)
    sp_ao_sw.parm("which").setExpression('ch("../use_sp_mask_ao")')

    ao_eff = subnet.createNode("mtlxmix", "ao_effective_mix")
    ao_eff.setInput(0, sp_ao_sw, 0)
    ao_eff.setInput(1, ao_const, 0)
    ao_eff.parm("mix").setExpression('ch("../ao_strength")')

    ao_mult = subnet.createNode("mtlxmultiply", "ao_mult")
    ao_mult.parm("signature").set("color3FA")
    ao_mult.setInput(0, var_sw, 0)
    ao_mult.setInput(1, ao_eff, 0)

    # ------------------------------------------------------------------
    # TRANSLUCENCY / SSS
    # ------------------------------------------------------------------
    trans_tint = subnet.createNode("mtlxconstant", "trans_tint_const")
    trans_tint.parm("signature").set("color3")
    trans_tint.parm("value_color3r").setExpression('ch("../translucency_tintr")')
    trans_tint.parm("value_color3g").setExpression('ch("../translucency_tintg")')
    trans_tint.parm("value_color3b").setExpression('ch("../translucency_tintb")')

    trans_auto = subnet.createNode("mtlxmultiply", "trans_auto_color")
    trans_auto.parm("signature").set("color3")
    trans_auto.setInput(0, ao_mult, 0)
    trans_auto.setInput(1, trans_tint, 0)

    trans_tex = subnet.createNode("mtlximage", "translucency_tex")
    trans_tex.parm("signature").set("color3")
    trans_tex.parm("file").setExpression('chs("../translucency_texture")')
    _set_colorspace(trans_tex, "srgb_tx")
    trans_tex.setInput(3, place2d, 0)

    trans_tex_tint = subnet.createNode("mtlxmultiply", "trans_tex_tint")
    trans_tex_tint.parm("signature").set("color3")
    trans_tex_tint.setInput(0, trans_tex, 0)
    trans_tex_tint.setInput(1, trans_tint, 0)

    trans_custom = subnet.createNode("mtlxconstant", "trans_custom_color")
    trans_custom.parm("signature").set("color3")
    trans_custom.parm("value_color3r").setExpression('ch("../translucency_colorr")')
    trans_custom.parm("value_color3g").setExpression('ch("../translucency_colorg")')
    trans_custom.parm("value_color3b").setExpression('ch("../translucency_colorb")')

    trans_sw = subnet.createNode("mtlxswitch", "trans_color_switch")
    trans_sw.parm("signature").set("color3I")
    trans_sw.setInput(0, trans_auto, 0)
    trans_sw.setInput(1, trans_tex_tint, 0)
    trans_sw.setInput(2, trans_custom, 0)
    trans_sw.parm("which").setExpression('ch("../translucency_mode")')

    # ------------------------------------------------------------------
    # ROUGHNESS
    # ------------------------------------------------------------------
    r_const = subnet.createNode("mtlxconstant", "roughness_const")
    r_const.parm("value").setExpression('ch("../roughness")')

    r_tex = subnet.createNode("mtlximage", "roughness_tex")
    r_tex.parm("signature").set("default")
    r_tex.parm("file").setExpression('chs("../roughness_texture")')
    _set_colorspace(r_tex, "Raw")
    r_tex.setInput(3, place2d, 0)

    r_mul = subnet.createNode("mtlxmultiply", "roughness_scale_mult")
    r_mul.setInput(0, r_tex, 0)
    r_mul.parm("in2").setExpression('ch("../roughness_scale")')

    r_sw = subnet.createNode("mtlxswitch", "roughness_switch")
    r_sw.parm("signature").set("floatI")
    r_sw.setInput(0, r_const, 0)
    r_sw.setInput(1, r_mul, 0)
    r_sw.parm("which").setExpression('ch("../use_roughness_texture")')

    # ------------------------------------------------------------------
    # NORMAL (MikkT)
    # ------------------------------------------------------------------
    geom_norm = subnet.createNode("mtlxnormal", "geom_normal")
    n_tex = subnet.createNode("mtlximage", "normal_tex")
    n_tex.parm("signature").set("vector3")
    n_tex.parm("file").setExpression('chs("../normal_texture")')
    _set_colorspace(n_tex, "Raw")
    n_tex.setInput(3, place2d, 0)

    n_map = subnet.createNode("mtlxnormalmap", "normal_map")
    apply_mikkt_normalmap_preset(n_map)
    n_map.setInput(0, n_tex, 0)
    n_map.parm("scale").setExpression('ch("../normal_scale")')

    n_sw = subnet.createNode("mtlxswitch", "normal_switch")
    n_sw.parm("signature").set("vector3I")
    n_sw.setInput(0, geom_norm, 0)
    n_sw.setInput(1, n_map, 0)
    n_sw.parm("which").setExpression('ch("../use_normal_texture")')

    # ------------------------------------------------------------------
    # OPACITY / CUTOUT
    # ------------------------------------------------------------------
    op_one = subnet.createNode("mtlxconstant", "opacity_const_one")
    op_one.parm("value").set(1.0)

    op_tex = subnet.createNode("mtlximage", "opacity_tex")
    op_tex.parm("signature").set("default")
    op_tex.parm("file").setExpression('chs("../opacity_texture")')
    _set_colorspace(op_tex, "Raw")
    op_tex.setInput(3, place2d, 0)

    op_cutout = subnet.createNode("mtlxsmoothstep", "opacity_cutout_ss")
    op_cutout.setInput(0, op_tex, 0)
    op_cutout.parm("low").setExpression('ch("../opacity_cutoff") - ch("../opacity_softness") * 0.5')
    op_cutout.parm("high").setExpression('ch("../opacity_cutoff") + ch("../opacity_softness") * 0.5')

    op_mode_sw = subnet.createNode("mtlxswitch", "opacity_mode_switch")
    op_mode_sw.parm("signature").set("floatI")
    op_mode_sw.setInput(0, op_tex, 0)
    op_mode_sw.setInput(1, op_cutout, 0)
    op_mode_sw.parm("which").setExpression('ch("../opacity_cutout")')

    op_use_sw = subnet.createNode("mtlxswitch", "opacity_use_switch")
    op_use_sw.parm("signature").set("floatI")
    op_use_sw.setInput(0, op_one, 0)
    op_use_sw.setInput(1, op_mode_sw, 0)
    op_use_sw.parm("which").setExpression('ch("../use_opacity_texture")')

    op_final = subnet.createNode("mtlxmultiply", "opacity_final")
    op_final.setInput(0, op_use_sw, 0)
    op_final.parm("in2").setExpression('ch("../base_opacity")')

    # ------------------------------------------------------------------
    # OPENPBR SURFACE
    # ------------------------------------------------------------------
    shader = subnet.createNode("mtlxopen_pbr_surface", "foliage_openpbr")
    shader.setInput(shader.inputIndex("base_color"), ao_mult, 0)
    shader.setInput(shader.inputIndex("specular_roughness"), r_sw, 0)
    shader.setInput(shader.inputIndex("subsurface_color"), trans_sw, 0)
    shader.setInput(shader.inputIndex("geometry_normal"), n_sw, 0)
    shader.setInput(shader.inputIndex("geometry_opacity"), op_final, 0)
    shader.parm("subsurface_weight").setExpression('ch("../translucency_weight")')
    shader.parm("subsurface_scatter_anisotropy").setExpression('ch("../subsurface_anisotropy")')
    shader.parm("specular_weight").setExpression('ch("../specular_weight")')
    shader.parm("specular_ior").setExpression('ch("../specular_ior")')
    shader.parm("coat_weight").setExpression('ch("../coat_weight")')
    shader.parm("coat_roughness").setExpression('ch("../coat_roughness")')
    shader.parm("fuzz_weight").setExpression('ch("../fuzz_weight")')
    shader.parm("fuzz_roughness").setExpression('ch("../fuzz_roughness")')
    with contextlib.suppress(Exception):
        shader.parm("geometry_thin_walled").setExpression('ch("../thin_walled")')

    out_node.setInput(0, shader, 0)

    # ------------------------------------------------------------------
    # NETWORK BOXES (ZERO UNBOXED NODES)
    # ------------------------------------------------------------------
    _make_box(subnet, "netbox_uv", "UV Transform", (0.32, 0.48, 0.35), [
        (texcoord, (0.0, 2.0)),
        (place2d, (3.0, 2.0)),
    ])
    _make_box(subnet, "netbox_basecolor", "Base Color & Vertex Color", (0.75, 0.45, 0.2), [
        (bc_const, (0.0, 9.0)),
        (bc_tex, (0.0, 6.5)),
        (bc_tinted, (3.0, 7.5)),
        (bc_sw, (6.0, 8.0)),
        (bc_pv, (3.0, 5.0)),
        (bc_pv_mult, (6.0, 5.5)),
        (bc_pv_sw, (9.0, 6.5)),
    ])
    _make_box(subnet, "netbox_variation", "Per-Leaf / Instance Variation", (0.45, 0.65, 0.3), [
        (var_pos, (13.5, 11.0)),
        (var_pos_scale, (16.5, 11.0)),
        (var_cell, (19.5, 11.0)),
        (var_pv, (13.5, 8.5)),
        (var_pv_mul, (16.5, 8.5)),
        (var_pv_fract, (19.5, 8.5)),
        (var_hash_sw, (22.5, 9.5)),
        (const_half, (22.5, 7.0)),
        (const_one, (22.5, 4.5)),
        (const_two, (22.5, 2.0)),
        (var_sub, (25.5, 9.5)),
        (var_signed, (28.5, 9.5)),
        (var_hue_off, (31.5, 11.5)),
        (var_sat_off, (31.5, 9.5)),
        (var_sat_mul, (34.5, 9.5)),
        (var_val_off, (31.5, 7.5)),
        (var_val_mul, (34.5, 7.5)),
        (var_hsv_amt, (37.5, 9.5)),
        (var_hsv, (40.5, 8.0)),
        (autumn_col, (37.5, 5.0)),
        (autumn_fac, (31.5, 4.0)),
        (autumn_clamp, (34.5, 4.0)),
        (autumn_mix, (43.5, 7.0)),
        (var_sw, (46.5, 7.0)),
    ])
    _make_box(subnet, "netbox_ao", "AO (Texture + SP_Paint mask_rgb.g)", (0.4, 0.35, 0.3), [
        (ao_const, (50.5, 10.0)),
        (ao_tex, (50.5, 7.5)),
        (ao_tex_sw, (53.5, 8.5)),
        (sp_mask_rgb, (50.5, 4.5)),
        (sp_mask_sep, (53.5, 4.5)),
        (sp_ao_mul, (56.5, 6.0)),
        (sp_ao_sw, (59.5, 7.0)),
        (ao_eff, (62.5, 7.0)),
        (ao_mult, (65.5, 7.0)),
    ])
    _make_box(subnet, "netbox_translucency", "Translucency & SSS", (0.8, 0.4, 0.35), [
        (trans_tint, (50.5, -1.0)),
        (trans_auto, (54.0, 0.0)),
        (trans_tex, (50.5, -3.5)),
        (trans_tex_tint, (54.0, -3.0)),
        (trans_custom, (54.0, -5.5)),
        (trans_sw, (58.0, -2.5)),
    ])
    _make_box(subnet, "netbox_roughness", "Roughness", (0.2, 0.55, 0.6), [
        (r_const, (0.0, -2.0)),
        (r_tex, (0.0, -4.5)),
        (r_mul, (3.0, -4.5)),
        (r_sw, (6.0, -3.0)),
    ])
    _make_box(subnet, "netbox_normal", "Normal Map (MikkT)", (0.5, 0.3, 0.7), [
        (geom_norm, (0.0, -9.0)),
        (n_tex, (0.0, -11.5)),
        (n_map, (3.0, -11.5)),
        (n_sw, (6.0, -10.0)),
    ])
    _make_box(subnet, "netbox_opacity", "Opacity & Cutout", (0.5, 0.4, 0.6), [
        (op_one, (13.5, -3.0)),
        (op_tex, (13.5, -5.5)),
        (op_cutout, (16.5, -5.5)),
        (op_mode_sw, (19.5, -4.5)),
        (op_use_sw, (22.5, -3.5)),
        (op_final, (25.5, -3.5)),
    ])
    _make_box(subnet, "netbox_output", "OpenPBR Surface & Outputs", (0.2, 0.5, 0.3), [
        (subin, (70.0, 6.0)),
        (mat_props, (70.0, 3.0)),
        (shader, (73.5, 4.5)),
        (out_node, (77.5, 4.5)),
    ])

    return subnet


# ==============================================================================
# 2. UNIVERSAL EMISSIVE / FLICKER LIGHT SHADER
# ==============================================================================

def build_universal_light_shader_subnet(parent_net, subnet_name: str = "ShaderUniversalLight"):
    """Build the universal Karma XPU emissive & animated flicker light shader subnet."""
    import hou

    subnet, subin, out_node, mat_props = _init_karma_material_subnet(parent_net, subnet_name)

    # ------------------------------------------------------------------
    # PARAMETER INTERFACE (5 TABS)
    # ------------------------------------------------------------------
    _anim_hide = "{ enable_animation == 0 }"
    _core_hide = "{ enable_core_glow == 0 }"
    _grid_hide = "{ grid_enable == 0 }"
    _grime_hide = "{ enable_grime == 0 }"

    _build_tabbed_ptg(
        subnet,
        "tabs",
        "Universal Light",
        [
            (
                "tab_light",
                "Light & Color",
                [
                    _menu_parm(
                        "light_type",
                        "Light Type",
                        ("0", "1", "2", "3", "4", "5", "6", "7"),
                        (
                            "Steady Practical / Softbox",
                            "Neon Tube / Sign",
                            "Faulty Fluorescent",
                            "Candle / Fire Ember",
                            "Warning Beacon / Strobe",
                            "Pulse / Sci-Fi Breathing",
                            "Welding Arc / Sparks",
                            "LED Matrix / Screen",
                        ),
                        default=0,
                    ),
                    _float_parm("intensity", "Intensity", 5.0, 0.0, 100.0),
                    _float_parm("exposure", "Exposure (Stops)", 0.0, -5.0, 10.0),
                    hou.SeparatorParmTemplate("sep_col"),
                    _menu_parm(
                        "color_mode",
                        "Color Source",
                        ("0", "1", "2"),
                        ("Blackbody Temperature (Kelvin)", "Custom RGB Color", "Texture Map"),
                        default=0,
                    ),
                    _float_parm(
                        "temperature",
                        "Temperature (K)",
                        3200.0,
                        1000.0,
                        15000.0,
                        hide_when="{ color_mode != 0 }",
                    ),
                    _color_parm(
                        "light_color",
                        "Light Color",
                        (1.0, 0.85, 0.65),
                        hide_when="{ color_mode != 1 }",
                    ),
                    _file_parm(
                        "emission_texture",
                        "Emission Texture",
                        hide_when="{ color_mode != 2 }",
                    ),
                    _color_parm("color_tint", "Color Tint", (1.0, 1.0, 1.0)),
                    _toggle_parm("use_color_primvar", "Multiply Vertex Color (displayColor)", False),
                    _string_parm(
                        "color_primvar_name",
                        "Color Primvar Name",
                        "displayColor",
                        hide_when="{ use_color_primvar == 0 }",
                    ),
                ],
            ),
            (
                "tab_anim",
                "Flicker & Animation",
                [
                    _toggle_parm("enable_animation", "Enable Flicker / Animation", True),
                    _float_parm("anim_speed", "Speed", 1.0, 0.01, 20.0, hide_when=_anim_hide),
                    _float_parm("flicker_amount", "Flicker Amount", 0.75, 0.0, 1.0, hide_when=_anim_hide),
                    _float_parm("min_brightness", "Min Brightness Floor", 0.05, 0.0, 1.0, hide_when=_anim_hide),
                    _float_parm("duty_cycle", "Duty Cycle / Stutter Threshold", 0.25, 0.01, 0.99, hide_when=_anim_hide),
                    _float_parm("time_offset", "Time Offset (sec)", 0.0, -100.0, 100.0, hide_when=_anim_hide),
                    _toggle_parm("per_instance_phase", "Per-Instance Phase Randomization", True, hide_when=_anim_hide),
                    _float_parm("fps", "FPS", 24.0, 1.0, 120.0, hide_when=_anim_hide),
                ],
            ),
            (
                "tab_core",
                "Core & Falloff",
                [
                    _toggle_parm("enable_core_glow", "Enable Fresnel Core Glow", True),
                    _color_parm("core_color", "Core Color", (1.0, 1.0, 1.0), hide_when=_core_hide),
                    _float_parm("core_strength", "Core Tint Strength", 0.5, 0.0, 1.0, hide_when=_core_hide),
                    _float_parm("core_power", "Core Falloff Power", 2.0, 0.1, 10.0, hide_when=_core_hide),
                    _float_parm("edge_fade", "Edge Luminance Fade", 0.0, 0.0, 1.0, hide_when=_core_hide),
                    hou.SeparatorParmTemplate("sep_grid"),
                    _toggle_parm("grid_enable", "Enable LED Pixel Grid", False),
                    _float2_parm("grid_scale", "LED Grid Scale", (32.0, 32.0), hide_when=_grid_hide),
                    _float_parm("grid_sharpness", "LED Grid Sharpness", 0.5, 0.0, 1.0, hide_when=_grid_hide),
                ],
            ),
            (
                "tab_housing",
                "Housing & Dirty Glass",
                [
                    _float_parm("surface_base_weight", "Housing Base Weight", 0.15, 0.0, 1.0),
                    _color_parm("surface_color", "Housing Base Color", (0.08, 0.08, 0.09)),
                    _float_parm("surface_roughness", "Glass / Housing Roughness", 0.2, 0.0, 1.0),
                    _float_parm("surface_coat_weight", "Glass Coat Weight", 0.6, 0.0, 1.0),
                    _float_parm("surface_coat_roughness", "Glass Coat Roughness", 0.08, 0.0, 1.0),
                    hou.SeparatorParmTemplate("sep_grime"),
                    _toggle_parm("enable_grime", "Enable Dirty Glass / Grime", False),
                    _float_parm("grime_amount", "Grime Amount", 0.4, 0.0, 1.0, hide_when=_grime_hide),
                    _float_parm("grime_scale", "Grime Noise Scale", 8.0, 0.1, 50.0, hide_when=_grime_hide),
                ],
            ),
            (
                "tab_mask",
                "Mask & Primvars",
                [
                    _toggle_parm("use_mask_texture", "Use Emission Mask Texture", False),
                    _file_parm("mask_texture", "Mask Texture", hide_when="{ use_mask_texture == 0 }"),
                    hou.SeparatorParmTemplate("sep_int_pv"),
                    _toggle_parm("use_intensity_primvar", "Multiply Intensity Primvar", False),
                    _string_parm(
                        "intensity_primvar_name",
                        "Intensity Primvar Name",
                        "emission",
                        hide_when="{ use_intensity_primvar == 0 }",
                    ),
                    hou.SeparatorParmTemplate("sep_l_uv"),
                    _float2_parm("uv_scale", "UV Scale", (1.0, 1.0)),
                    _float2_parm("uv_offset", "UV Offset", (0.0, 0.0)),
                ],
            ),
        ],
    )

    # ------------------------------------------------------------------
    # SHARED CONSTANTS & UV / POSITION
    # ------------------------------------------------------------------
    c_zero = subnet.createNode("mtlxconstant", "const_zero")
    c_zero.parm("value").set(0.0)
    c_one = subnet.createNode("mtlxconstant", "const_one")
    c_one.parm("value").set(1.0)
    c_half = subnet.createNode("mtlxconstant", "const_half")
    c_half.parm("value").set(0.5)

    uv_coord = subnet.createNode("mtlxtexcoord", "uv_coord")
    with contextlib.suppress(Exception):
        uv_coord.parm("signature").set("vector2")
    uv_place = subnet.createNode("mtlxplace2d", "uv_transform")
    uv_place.setInput(0, uv_coord, 0)
    uv_place.parm("scalex").setExpression('ch("../uv_scalex")')
    uv_place.parm("scaley").setExpression('ch("../uv_scaley")')
    uv_place.parm("offsetx").setExpression('ch("../uv_offsetx")')
    uv_place.parm("offsety").setExpression('ch("../uv_offsety")')

    pos_world = subnet.createNode("mtlxposition", "pos_world")
    pos_world.parm("space").set("world")
    pos_obj_fb = subnet.createNode("mtlxposition", "pos_obj_fallback")
    pos_obj_fb.parm("space").set("object")
    pos_rest = subnet.createNode("mtlxgeompropvalue", "pos_rest")
    pos_rest.parm("signature").set("vector3")
    pos_rest.parm("geomprop").set("rest")
    pos_rest.setInput(1, pos_obj_fb, 0)

    # ------------------------------------------------------------------
    # COLOR SOURCE (BLACKBODY / RGB / TEXTURE) + TINT + PRIMVAR
    # ------------------------------------------------------------------
    bb_node = subnet.createNode("mtlxblackbody", "color_blackbody")
    bb_node.parm("temperature").setExpression('ch("../temperature")')

    rgb_const = subnet.createNode("mtlxconstant", "color_rgb_const")
    rgb_const.parm("signature").set("color3")
    rgb_const.parm("value_color3r").setExpression('ch("../light_colorr")')
    rgb_const.parm("value_color3g").setExpression('ch("../light_colorg")')
    rgb_const.parm("value_color3b").setExpression('ch("../light_colorb")')

    em_tex = subnet.createNode("mtlximage", "emission_tex")
    em_tex.parm("signature").set("color3")
    em_tex.parm("file").setExpression('chs("../emission_texture")')
    _set_colorspace(em_tex, "srgb_tx")
    em_tex.setInput(3, uv_place, 0)

    col_sw = subnet.createNode("mtlxswitch", "color_mode_switch")
    col_sw.parm("signature").set("color3I")
    col_sw.setInput(0, bb_node, 0)
    col_sw.setInput(1, rgb_const, 0)
    col_sw.setInput(2, em_tex, 0)
    col_sw.parm("which").setExpression('ch("../color_mode")')

    tint_const = subnet.createNode("mtlxconstant", "color_tint_const")
    tint_const.parm("signature").set("color3")
    tint_const.parm("value_color3r").setExpression('ch("../color_tintr")')
    tint_const.parm("value_color3g").setExpression('ch("../color_tintg")')
    tint_const.parm("value_color3b").setExpression('ch("../color_tintb")')

    col_tinted = subnet.createNode("mtlxmultiply", "color_tinted")
    col_tinted.parm("signature").set("color3")
    col_tinted.setInput(0, col_sw, 0)
    col_tinted.setInput(1, tint_const, 0)

    col_pv = subnet.createNode("mtlxgeompropvalue", "color_primvar")
    col_pv.parm("signature").set("color3")
    col_pv.parm("geomprop").setExpression('chs("../color_primvar_name")')
    col_pv.parm("default_color3r").set(1.0)
    col_pv.parm("default_color3g").set(1.0)
    col_pv.parm("default_color3b").set(1.0)

    col_pv_mult = subnet.createNode("mtlxmultiply", "color_primvar_mult")
    col_pv_mult.parm("signature").set("color3")
    col_pv_mult.setInput(0, col_tinted, 0)
    col_pv_mult.setInput(1, col_pv, 0)

    col_pv_sw = subnet.createNode("mtlxswitch", "color_primvar_switch")
    col_pv_sw.parm("signature").set("color3I")
    col_pv_sw.setInput(0, col_tinted, 0)
    col_pv_sw.setInput(1, col_pv_mult, 0)
    col_pv_sw.parm("which").setExpression('ch("../use_color_primvar")')

    # ------------------------------------------------------------------
    # TIME, PHASE & 8 LIGHT TYPE MODULATION WAVES
    # ------------------------------------------------------------------
    time_node = subnet.createNode("mtlxtime", "time_sec")
    time_node.parm("fps").setExpression('ch("../fps")')

    t_speed = subnet.createNode("mtlxmultiply", "time_speed")
    t_speed.setInput(0, time_node, 0)
    t_speed.parm("in2").setExpression('ch("../anim_speed")')

    t_offset = subnet.createNode("mtlxadd", "time_offset_add")
    t_offset.setInput(0, t_speed, 0)
    t_offset.parm("in2").setExpression('ch("../time_offset")')

    phase_pos_mul = subnet.createNode("mtlxmultiply", "phase_pos_scale")
    phase_pos_mul.parm("signature").set("vector3FA")
    phase_pos_mul.setInput(0, pos_world, 0)
    phase_pos_mul.parm("in2").set(0.5)

    phase_cell = subnet.createNode("mtlxcellnoise3d", "phase_cell_noise")
    phase_cell.setInput(0, phase_pos_mul, 0)

    phase_scale = subnet.createNode("mtlxmultiply", "phase_scale")
    phase_scale.setInput(0, phase_cell, 0)
    phase_scale.parm("in2").set(37.0)

    phase_sw = subnet.createNode("mtlxswitch", "phase_enable_switch")
    phase_sw.parm("signature").set("floatI")
    phase_sw.setInput(0, c_zero, 0)
    phase_sw.setInput(1, phase_scale, 0)
    phase_sw.parm("which").setExpression('ch("../per_instance_phase")')

    t_phase = subnet.createNode("mtlxadd", "time_phase")
    t_phase.setInput(0, t_offset, 0)
    t_phase.setInput(1, phase_sw, 0)

    t_vec = subnet.createNode("mtlxcombine3", "time_vec")
    t_vec.parm("signature").set("vector3")
    t_vec.setInput(0, t_phase, 0)
    t_vec.setInput(1, c_zero, 0)
    t_vec.setInput(2, c_zero, 0)

    def _time_noise(tag: str, freq: float):
        mul = subnet.createNode("mtlxmultiply", f"{tag}_freq")
        mul.parm("signature").set("vector3FA")
        mul.setInput(0, t_vec, 0)
        mul.parm("in2").set(freq)
        ns = subnet.createNode("mtlxnoise3d", f"{tag}_noise")
        ns.setInput(2, mul, 0)
        return mul, ns

    # 1: Neon Tube (buzz + rare micro-dip)
    n1_hi_m, n1_hi = _time_noise("neon_hi", 18.0)
    n1_lo_m, n1_lo = _time_noise("neon_lo", 1.7)
    n1_hi_sc = subnet.createNode("mtlxmultiply", "neon_hi_scale")
    n1_hi_sc.setInput(0, n1_hi, 0)
    n1_hi_sc.parm("in2").set(0.15)
    n1_base = subnet.createNode("mtlxadd", "neon_base")
    n1_base.setInput(0, n1_hi_sc, 0)
    n1_base.parm("in2").set(0.85)
    n1_dip_ss = subnet.createNode("mtlxsmoothstep", "neon_dip_ss")
    n1_dip_ss.setInput(0, n1_lo, 0)
    n1_dip_ss.parm("low").set(0.70)
    n1_dip_ss.parm("high").set(0.78)
    n1_dip_sc = subnet.createNode("mtlxmultiply", "neon_dip_scale")
    n1_dip_sc.setInput(0, n1_dip_ss, 0)
    n1_dip_sc.parm("in2").set(-0.45)
    n1_add = subnet.createNode("mtlxadd", "neon_sum")
    n1_add.setInput(0, n1_base, 0)
    n1_add.setInput(1, n1_dip_sc, 0)
    wave_neon = subnet.createNode("mtlxclamp", "wave_neon")
    wave_neon.setInput(0, n1_add, 0)
    wave_neon.parm("low").set(0.0)
    wave_neon.parm("high").set(1.0)

    # 2: Faulty Fluorescent (stutter dropouts + dark pauses)
    n2_hi_m, n2_hi = _time_noise("fluor_hi", 14.0)
    n2_lo_m, n2_lo = _time_noise("fluor_lo", 2.5)
    n2_hi_sc = subnet.createNode("mtlxmultiply", "fluor_hi_scale")
    n2_hi_sc.setInput(0, n2_hi, 0)
    n2_hi_sc.parm("in2").set(0.6)
    n2_lo_sc = subnet.createNode("mtlxmultiply", "fluor_lo_scale")
    n2_lo_sc.setInput(0, n2_lo, 0)
    n2_lo_sc.parm("in2").set(0.4)
    n2_mix = subnet.createNode("mtlxadd", "fluor_sum")
    n2_mix.setInput(0, n2_hi_sc, 0)
    n2_mix.setInput(1, n2_lo_sc, 0)
    wave_fluor = subnet.createNode("mtlxsmoothstep", "wave_fluorescent")
    wave_fluor.setInput(0, n2_mix, 0)
    wave_fluor.parm("low").setExpression('ch("../duty_cycle")')
    wave_fluor.parm("high").setExpression('ch("../duty_cycle") + 0.08')

    # 3: Candle / Fire Ember
    n3_lo_m, n3_lo = _time_noise("candle_lo", 3.5)
    n3_hi_m, n3_hi = _time_noise("candle_hi", 11.0)
    n3_lo_sc = subnet.createNode("mtlxmultiply", "candle_lo_scale")
    n3_lo_sc.setInput(0, n3_lo, 0)
    n3_lo_sc.parm("in2").set(0.30)
    n3_hi_sc = subnet.createNode("mtlxmultiply", "candle_hi_scale")
    n3_hi_sc.setInput(0, n3_hi, 0)
    n3_hi_sc.parm("in2").set(0.25)
    n3_sum = subnet.createNode("mtlxadd", "candle_sum")
    n3_sum.setInput(0, n3_lo_sc, 0)
    n3_sum.setInput(1, n3_hi_sc, 0)
    n3_bias = subnet.createNode("mtlxadd", "candle_bias")
    n3_bias.setInput(0, n3_sum, 0)
    n3_bias.parm("in2").set(0.55)
    wave_candle = subnet.createNode("mtlxclamp", "wave_candle")
    wave_candle.setInput(0, n3_bias, 0)
    wave_candle.parm("low").set(0.0)
    wave_candle.parm("high").set(1.0)

    # 4: Warning Beacon / Strobe
    n4_fr = subnet.createNode("mtlxfract", "strobe_fract")
    n4_fr.setInput(0, t_phase, 0)
    n4_ss = subnet.createNode("mtlxsmoothstep", "strobe_ss")
    n4_ss.setInput(0, n4_fr, 0)
    n4_ss.parm("low").setExpression('max(0.0, ch("../duty_cycle") - 0.04)')
    n4_ss.parm("high").setExpression('min(1.0, ch("../duty_cycle") + 0.04)')
    wave_strobe = subnet.createNode("mtlxsubtract", "wave_strobe")
    wave_strobe.setInput(0, c_one, 0)
    wave_strobe.setInput(1, n4_ss, 0)

    # 5: Pulse / Sci-Fi Breathing
    n5_mul = subnet.createNode("mtlxmultiply", "pulse_rad")
    n5_mul.setInput(0, t_phase, 0)
    n5_mul.parm("in2").set(6.283185)
    n5_sin = subnet.createNode("mtlxsin", "pulse_sin")
    n5_sin.setInput(0, n5_mul, 0)
    n5_sc = subnet.createNode("mtlxmultiply", "pulse_scale")
    n5_sc.setInput(0, n5_sin, 0)
    n5_sc.parm("in2").set(0.5)
    wave_pulse = subnet.createNode("mtlxadd", "wave_pulse")
    wave_pulse.setInput(0, n5_sc, 0)
    wave_pulse.parm("in2").set(0.5)

    # 6: Welding Arc / Sparks
    n6_hi_m, n6_hi = _time_noise("weld_hi", 28.0)
    n6_lo_m, n6_lo = _time_noise("weld_lo", 3.0)
    n6_gate = subnet.createNode("mtlxsmoothstep", "weld_gate")
    n6_gate.setInput(0, n6_lo, 0)
    n6_gate.parm("low").set(0.35)
    n6_gate.parm("high").set(0.65)
    n6_mul = subnet.createNode("mtlxmultiply", "weld_prod")
    n6_mul.setInput(0, n6_hi, 0)
    n6_mul.setInput(1, n6_gate, 0)
    n6_clp = subnet.createNode("mtlxclamp", "weld_clamp")
    n6_clp.setInput(0, n6_mul, 0)
    n6_clp.parm("low").set(0.0)
    n6_clp.parm("high").set(1.0)
    n6_pow = subnet.createNode("mtlxpower", "weld_pow")
    n6_pow.setInput(0, n6_clp, 0)
    n6_pow.parm("in2").set(2.5)
    wave_weld = subnet.createNode("mtlxmultiply", "wave_welding")
    wave_weld.setInput(0, n6_pow, 0)
    wave_weld.parm("in2").set(2.5)

    # Switch 0..7 light types (0=Steady, 7=LED Matrix steady base)
    wave_sw = subnet.createNode("mtlxswitch", "light_type_switch")
    wave_sw.parm("signature").set("floatI")
    wave_sw.setInput(0, c_one, 0)
    wave_sw.setInput(1, wave_neon, 0)
    wave_sw.setInput(2, wave_fluor, 0)
    wave_sw.setInput(3, wave_candle, 0)
    wave_sw.setInput(4, wave_strobe, 0)
    wave_sw.setInput(5, wave_pulse, 0)
    wave_sw.setInput(6, wave_weld, 0)
    wave_sw.setInput(7, c_one, 0)
    wave_sw.parm("which").setExpression('ch("../light_type")')

    min_br = subnet.createNode("mtlxconstant", "min_brightness_const")
    min_br.parm("value").setExpression('ch("../min_brightness")')

    mod_raw = subnet.createNode("mtlxmix", "mod_floor_mix")
    mod_raw.setInput(0, c_one, 0)
    mod_raw.setInput(1, min_br, 0)
    mod_raw.setInput(2, wave_sw, 0)

    mod_depth = subnet.createNode("mtlxmix", "mod_flicker_depth")
    mod_depth.setInput(0, mod_raw, 0)
    mod_depth.setInput(1, c_one, 0)
    mod_depth.parm("mix").setExpression('ch("../flicker_amount")')

    mod_en_sw = subnet.createNode("mtlxswitch", "anim_enable_switch")
    mod_en_sw.parm("signature").set("floatI")
    mod_en_sw.setInput(0, c_one, 0)
    mod_en_sw.setInput(1, mod_depth, 0)
    mod_en_sw.parm("which").setExpression('ch("../enable_animation")')

    # ------------------------------------------------------------------
    # FRESNEL CORE GLOW & LED PIXEL GRID
    # ------------------------------------------------------------------
    n_world = subnet.createNode("mtlxnormal", "core_normal_world")
    n_world.parm("space").set("world")
    n_norm = subnet.createNode("mtlxnormalize", "core_normal_unit")
    n_norm.setInput(0, n_world, 0)

    v_dir = subnet.createNode("mtlxviewdirection", "core_viewdir")
    v_dir.parm("space").set("world")
    v_norm = subnet.createNode("mtlxnormalize", "core_viewdir_unit")
    v_norm.setInput(0, v_dir, 0)

    ndotv = subnet.createNode("mtlxdotproduct", "core_ndotv")
    ndotv.parm("signature").set("vector3")
    ndotv.setInput(0, n_norm, 0)
    ndotv.setInput(1, v_norm, 0)

    ndotv_abs = subnet.createNode("mtlxabsval", "core_ndotv_abs")
    ndotv_abs.setInput(0, ndotv, 0)

    ndotv_clp = subnet.createNode("mtlxclamp", "core_ndotv_clamp")
    ndotv_clp.setInput(0, ndotv_abs, 0)
    ndotv_clp.parm("low").set(0.0)
    ndotv_clp.parm("high").set(1.0)

    core_fac = subnet.createNode("mtlxpower", "core_factor")
    core_fac.setInput(0, ndotv_clp, 0)
    core_fac.parm("in2").setExpression('ch("../core_power")')

    core_col = subnet.createNode("mtlxconstant", "core_color_const")
    core_col.parm("signature").set("color3")
    core_col.parm("value_color3r").setExpression('ch("../core_colorr")')
    core_col.parm("value_color3g").setExpression('ch("../core_colorg")')
    core_col.parm("value_color3b").setExpression('ch("../core_colorb")')

    core_tint_amt = subnet.createNode("mtlxmultiply", "core_tint_amount")
    core_tint_amt.setInput(0, core_fac, 0)
    core_tint_amt.parm("in2").setExpression('ch("../core_strength")')

    core_col_mix = subnet.createNode("mtlxmix", "core_color_mix")
    core_col_mix.parm("signature").set("color3")
    core_col_mix.setInput(0, core_col, 0)
    core_col_mix.setInput(1, col_pv_sw, 0)
    core_col_mix.setInput(2, core_tint_amt, 0)

    core_col_sw = subnet.createNode("mtlxswitch", "core_color_switch")
    core_col_sw.parm("signature").set("color3I")
    core_col_sw.setInput(0, col_pv_sw, 0)
    core_col_sw.setInput(1, core_col_mix, 0)
    core_col_sw.parm("which").setExpression('ch("../enable_core_glow")')

    edge_fade_mix = subnet.createNode("mtlxmix", "edge_fade_mix")
    edge_fade_mix.setInput(0, core_fac, 0)
    edge_fade_mix.setInput(1, c_one, 0)
    edge_fade_mix.parm("mix").setExpression('ch("../edge_fade")')

    edge_fade_sw = subnet.createNode("mtlxswitch", "edge_fade_switch")
    edge_fade_sw.parm("signature").set("floatI")
    edge_fade_sw.setInput(0, c_one, 0)
    edge_fade_sw.setInput(1, edge_fade_mix, 0)
    edge_fade_sw.parm("which").setExpression('ch("../enable_core_glow")')

    # LED Pixel Grid
    grid_mul = subnet.createNode("mtlxmultiply", "grid_uv_scale")
    grid_mul.parm("signature").set("vector2")
    grid_mul.setInput(0, uv_place, 0)
    grid_mul.parm("in2_vector2x").setExpression('ch("../grid_scalex")')
    grid_mul.parm("in2_vector2y").setExpression('ch("../grid_scaley")')

    grid_fr = subnet.createNode("mtlxfract", "grid_uv_fract")
    grid_fr.parm("signature").set("vector2")
    grid_fr.setInput(0, grid_mul, 0)

    grid_sep = subnet.createNode("mtlxseparate2", "grid_uv_sep")
    grid_sep.setInput(0, grid_fr, 0)

    grid_dx = subnet.createNode("mtlxsubtract", "grid_dx")
    grid_dx.setInput(0, grid_sep, 0)
    grid_dx.setInput(1, c_half, 0)
    grid_adx = subnet.createNode("mtlxabsval", "grid_abs_dx")
    grid_adx.setInput(0, grid_dx, 0)

    grid_dy = subnet.createNode("mtlxsubtract", "grid_dy")
    grid_dy.setInput(0, grid_sep, 1)
    grid_dy.setInput(1, c_half, 0)
    grid_ady = subnet.createNode("mtlxabsval", "grid_abs_dy")
    grid_ady.setInput(0, grid_dy, 0)

    grid_max = subnet.createNode("mtlxmax", "grid_edge_dist")
    grid_max.setInput(0, grid_adx, 0)
    grid_max.setInput(1, grid_ady, 0)

    grid_ss = subnet.createNode("mtlxsmoothstep", "grid_cell_ss")
    grid_ss.setInput(0, grid_max, 0)
    grid_ss.parm("low").setExpression('0.45 - ch("../grid_sharpness") * 0.15')
    grid_ss.parm("high").setExpression('0.50 - ch("../grid_sharpness") * 0.04')

    grid_inv = subnet.createNode("mtlxsubtract", "grid_mask")
    grid_inv.setInput(0, c_one, 0)
    grid_inv.setInput(1, grid_ss, 0)

    grid_active = subnet.createNode("mtlxconstant", "grid_active_flag")
    grid_active.parm("value").setExpression('if(ch("../grid_enable") == 1 || ch("../light_type") == 7, 1.0, 0.0)')

    grid_sw = subnet.createNode("mtlxswitch", "grid_enable_switch")
    grid_sw.parm("signature").set("floatI")
    grid_sw.setInput(0, c_one, 0)
    grid_sw.setInput(1, grid_inv, 0)
    _set_switch_which(grid_sw, grid_active, 0)

    # ------------------------------------------------------------------
    # DIRTY GLASS / GRIME + MASK + INTENSITY PRIMVAR
    # ------------------------------------------------------------------
    grime_pos_mul = subnet.createNode("mtlxmultiply", "grime_pos_scale")
    grime_pos_mul.parm("signature").set("vector3FA")
    grime_pos_mul.setInput(0, pos_rest, 0)
    grime_pos_mul.parm("in2").setExpression('ch("../grime_scale")')

    grime_noise = subnet.createNode("mtlxnoise3d", "grime_noise")
    grime_noise.setInput(2, grime_pos_mul, 0)

    grime_clp = subnet.createNode("mtlxclamp", "grime_clamp")
    grime_clp.setInput(0, grime_noise, 0)
    grime_clp.parm("low").set(0.0)
    grime_clp.parm("high").set(1.0)

    grime_amt = subnet.createNode("mtlxmultiply", "grime_scaled")
    grime_amt.setInput(0, grime_clp, 0)
    grime_amt.parm("in2").setExpression('ch("../grime_amount")')

    grime_inv = subnet.createNode("mtlxsubtract", "grime_atten")
    grime_inv.setInput(0, c_one, 0)
    grime_inv.setInput(1, grime_amt, 0)

    grime_atten_sw = subnet.createNode("mtlxswitch", "grime_atten_switch")
    grime_atten_sw.parm("signature").set("floatI")
    grime_atten_sw.setInput(0, c_one, 0)
    grime_atten_sw.setInput(1, grime_inv, 0)
    grime_atten_sw.parm("which").setExpression('ch("../enable_grime")')

    grime_r_off = subnet.createNode("mtlxmultiply", "grime_rough_offset")
    grime_r_off.setInput(0, grime_amt, 0)
    grime_r_off.parm("in2").set(0.5)

    r_base = subnet.createNode("mtlxconstant", "surface_roughness_const")
    r_base.parm("value").setExpression('ch("../surface_roughness")')

    grime_r_add = subnet.createNode("mtlxadd", "grime_rough_add")
    grime_r_add.setInput(0, r_base, 0)
    grime_r_add.setInput(1, grime_r_off, 0)

    grime_r_clp = subnet.createNode("mtlxclamp", "grime_rough_clamp")
    grime_r_clp.setInput(0, grime_r_add, 0)
    grime_r_clp.parm("low").set(0.0)
    grime_r_clp.parm("high").set(1.0)

    grime_r_sw = subnet.createNode("mtlxswitch", "grime_rough_switch")
    grime_r_sw.parm("signature").set("floatI")
    grime_r_sw.setInput(0, r_base, 0)
    grime_r_sw.setInput(1, grime_r_clp, 0)
    grime_r_sw.parm("which").setExpression('ch("../enable_grime")')

    mask_tex = subnet.createNode("mtlximage", "mask_tex")
    mask_tex.parm("signature").set("default")
    mask_tex.parm("file").setExpression('chs("../mask_texture")')
    _set_colorspace(mask_tex, "Raw")
    mask_tex.setInput(3, uv_place, 0)

    mask_sw = subnet.createNode("mtlxswitch", "mask_tex_switch")
    mask_sw.parm("signature").set("floatI")
    mask_sw.setInput(0, c_one, 0)
    mask_sw.setInput(1, mask_tex, 0)
    mask_sw.parm("which").setExpression('ch("../use_mask_texture")')

    int_pv = subnet.createNode("mtlxgeompropvalue", "intensity_primvar")
    int_pv.parm("geomprop").setExpression('chs("../intensity_primvar_name")')
    int_pv.parm("default").set(1.0)

    int_pv_sw = subnet.createNode("mtlxswitch", "intensity_primvar_switch")
    int_pv_sw.parm("signature").set("floatI")
    int_pv_sw.setInput(0, c_one, 0)
    int_pv_sw.setInput(1, int_pv, 0)
    int_pv_sw.parm("which").setExpression('ch("../use_intensity_primvar")')

    # Final Luminance = intensity * 2^exposure * mod_en_sw * edge_fade_sw * grid_sw * grime_atten_sw * mask_sw * int_pv_sw
    lum_base = subnet.createNode("mtlxconstant", "luminance_base")
    lum_base.parm("value").setExpression('ch("../intensity") * pow(2.0, ch("../exposure"))')

    lum_m1 = subnet.createNode("mtlxmultiply", "lum_mul_anim")
    lum_m1.setInput(0, lum_base, 0)
    lum_m1.setInput(1, mod_en_sw, 0)

    lum_m2 = subnet.createNode("mtlxmultiply", "lum_mul_edge_fade")
    lum_m2.setInput(0, lum_m1, 0)
    lum_m2.setInput(1, edge_fade_sw, 0)

    lum_m3 = subnet.createNode("mtlxmultiply", "lum_mul_grid")
    lum_m3.setInput(0, lum_m2, 0)
    lum_m3.setInput(1, grid_sw, 0)

    lum_m4 = subnet.createNode("mtlxmultiply", "lum_mul_grime")
    lum_m4.setInput(0, lum_m3, 0)
    lum_m4.setInput(1, grime_atten_sw, 0)

    lum_m5 = subnet.createNode("mtlxmultiply", "lum_mul_mask")
    lum_m5.setInput(0, lum_m4, 0)
    lum_m5.setInput(1, mask_sw, 0)

    lum_final = subnet.createNode("mtlxmultiply", "lum_final")
    lum_final.setInput(0, lum_m5, 0)
    lum_final.setInput(1, int_pv_sw, 0)

    # ------------------------------------------------------------------
    # OPENPBR SURFACE
    # ------------------------------------------------------------------
    shader = subnet.createNode("mtlxopen_pbr_surface", "light_openpbr")
    shader.parm("base_weight").setExpression('ch("../surface_base_weight")')
    shader.parm("base_colorr").setExpression('ch("../surface_colorr")')
    shader.parm("base_colorg").setExpression('ch("../surface_colorg")')
    shader.parm("base_colorb").setExpression('ch("../surface_colorb")')
    shader.setInput(shader.inputIndex("specular_roughness"), grime_r_sw, 0)
    shader.parm("coat_weight").setExpression('ch("../surface_coat_weight")')
    shader.parm("coat_roughness").setExpression('ch("../surface_coat_roughness")')
    shader.setInput(shader.inputIndex("emission_luminance"), lum_final, 0)
    shader.setInput(shader.inputIndex("emission_color"), core_col_sw, 0)

    out_node.setInput(0, shader, 0)

    # ------------------------------------------------------------------
    # NETWORK BOXES (ZERO UNBOXED NODES)
    # ------------------------------------------------------------------
    _make_box(subnet, "netbox_color", "Color Source & UV", (0.8, 0.55, 0.2), [
        (c_zero, (0.0, 12.0)),
        (c_one, (0.0, 10.0)),
        (c_half, (0.0, 8.0)),
        (uv_coord, (0.0, 5.5)),
        (uv_place, (3.0, 5.5)),
        (bb_node, (6.0, 10.0)),
        (rgb_const, (6.0, 8.0)),
        (em_tex, (6.0, 5.5)),
        (col_sw, (9.5, 8.0)),
        (tint_const, (9.5, 5.5)),
        (col_tinted, (12.5, 7.0)),
        (col_pv, (12.5, 4.5)),
        (col_pv_mult, (15.5, 5.5)),
        (col_pv_sw, (18.5, 6.5)),
    ])
    _make_box(subnet, "netbox_time_flicker", "Time, Phase & 8 Light Type Waves", (0.65, 0.35, 0.7), [
        (pos_world, (0.0, -1.0)),
        (phase_pos_mul, (3.0, -1.0)),
        (phase_cell, (6.0, -1.0)),
        (phase_scale, (9.0, -1.0)),
        (phase_sw, (12.0, -1.0)),
        (time_node, (3.0, -3.5)),
        (t_speed, (6.0, -3.5)),
        (t_offset, (9.0, -3.5)),
        (t_phase, (15.0, -2.5)),
        (t_vec, (18.0, -2.5)),
        # 1 Neon
        (n1_hi_m, (21.5, 4.0)), (n1_hi, (24.5, 4.0)), (n1_hi_sc, (27.5, 4.0)), (n1_base, (30.5, 4.0)),
        (n1_lo_m, (21.5, 2.0)), (n1_lo, (24.5, 2.0)), (n1_dip_ss, (27.5, 2.0)), (n1_dip_sc, (30.5, 2.0)),
        (n1_add, (33.5, 3.0)), (wave_neon, (36.5, 3.0)),
        # 2 Fluorescent
        (n2_hi_m, (21.5, -0.5)), (n2_hi, (24.5, -0.5)), (n2_hi_sc, (27.5, -0.5)),
        (n2_lo_m, (21.5, -2.5)), (n2_lo, (24.5, -2.5)), (n2_lo_sc, (27.5, -2.5)),
        (n2_mix, (30.5, -1.5)), (wave_fluor, (33.5, -1.5)),
        # 3 Candle
        (n3_lo_m, (21.5, -5.0)), (n3_lo, (24.5, -5.0)), (n3_lo_sc, (27.5, -5.0)),
        (n3_hi_m, (21.5, -7.0)), (n3_hi, (24.5, -7.0)), (n3_hi_sc, (27.5, -7.0)),
        (n3_sum, (30.5, -6.0)), (n3_bias, (33.5, -6.0)), (wave_candle, (36.5, -6.0)),
        # 4 Strobe
        (n4_fr, (21.5, -9.5)), (n4_ss, (24.5, -9.5)), (wave_strobe, (27.5, -9.5)),
        # 5 Pulse
        (n5_mul, (21.5, -12.0)), (n5_sin, (24.5, -12.0)), (n5_sc, (27.5, -12.0)), (wave_pulse, (30.5, -12.0)),
        # 6 Welding
        (n6_hi_m, (21.5, -14.5)), (n6_hi, (24.5, -14.5)),
        (n6_lo_m, (21.5, -16.5)), (n6_lo, (24.5, -16.5)), (n6_gate, (27.5, -16.5)),
        (n6_mul, (30.5, -15.5)), (n6_clp, (33.5, -15.5)), (n6_pow, (36.5, -15.5)), (wave_weld, (39.5, -15.5)),
        # Combiner
        (wave_sw, (43.5, -5.0)),
        (min_br, (43.5, -9.0)),
        (mod_raw, (46.5, -6.0)),
        (mod_depth, (49.5, -6.0)),
        (mod_en_sw, (52.5, -6.0)),
    ])
    _make_box(subnet, "netbox_core_grid", "Fresnel Core Glow & LED Grid", (0.25, 0.55, 0.7), [
        (n_world, (23.0, 12.5)), (n_norm, (26.0, 12.5)),
        (v_dir, (23.0, 10.5)), (v_norm, (26.0, 10.5)),
        (ndotv, (29.0, 11.5)), (ndotv_abs, (32.0, 11.5)), (ndotv_clp, (35.0, 11.5)), (core_fac, (38.0, 11.5)),
        (core_col, (38.0, 9.0)), (core_tint_amt, (41.0, 10.5)), (core_col_mix, (44.0, 9.5)), (core_col_sw, (47.0, 9.5)),
        (edge_fade_mix, (41.0, 12.5)), (edge_fade_sw, (44.0, 12.5)),
        # Grid
        (grid_mul, (51.0, 12.5)), (grid_fr, (54.0, 12.5)), (grid_sep, (57.0, 12.5)),
        (grid_dx, (60.0, 13.5)), (grid_adx, (63.0, 13.5)),
        (grid_dy, (60.0, 11.5)), (grid_ady, (63.0, 11.5)),
        (grid_max, (66.0, 12.5)), (grid_ss, (69.0, 12.5)), (grid_inv, (72.0, 12.5)),
        (grid_active, (72.0, 10.0)), (grid_sw, (75.0, 11.5)),
    ])
    _make_box(subnet, "netbox_grime_mask", "Dirty Glass Grime, Mask & Luminance", (0.55, 0.4, 0.25), [
        (pos_obj_fb, (56.0, 3.0)), (pos_rest, (59.0, 3.0)), (grime_pos_mul, (62.0, 3.0)),
        (grime_noise, (65.0, 3.0)), (grime_clp, (68.0, 3.0)), (grime_amt, (71.0, 3.0)),
        (grime_inv, (74.0, 4.0)), (grime_atten_sw, (77.0, 4.0)),
        (grime_r_off, (74.0, 1.5)), (r_base, (74.0, -0.5)), (grime_r_add, (77.0, 0.5)),
        (grime_r_clp, (80.0, 0.5)), (grime_r_sw, (83.0, 0.5)),
        (mask_tex, (59.0, -4.5)), (mask_sw, (62.5, -4.5)),
        (int_pv, (59.0, -7.5)), (int_pv_sw, (62.5, -7.5)),
        (lum_base, (66.5, -5.0)), (lum_m1, (69.5, -5.0)), (lum_m2, (72.5, -5.0)),
        (lum_m3, (75.5, -5.0)), (lum_m4, (78.5, -5.0)), (lum_m5, (81.5, -5.0)),
        (lum_final, (84.5, -5.0)),
    ])
    _make_box(subnet, "netbox_output", "OpenPBR Surface & Outputs", (0.2, 0.5, 0.3), [
        (subin, (89.0, 3.5)),
        (mat_props, (89.0, 0.5)),
        (shader, (92.5, 2.0)),
        (out_node, (96.5, 2.0)),
    ])

    return subnet


# ==============================================================================
# 3. PRESET REGISTRY & EXPORTER
# ==============================================================================

def list_specialized_shader_presets(output_dir=None) -> list:
    """Return metadata dicts for all registered specialized shader presets."""
    base = presets_dir(output_dir)
    rows = []
    for spec in SPECIALIZED_SHADER_PRESETS:
        json_path = base / spec["json_filename"]
        cpio_path = base / spec["cpio_filename"]
        valid_format = False
        if json_path.is_file():
            try:
                data = json.loads(json_path.read_text(encoding="utf-8"))
                valid_format = data.get("soul_format") == FORMAT
            except (ValueError, OSError, AttributeError):
                valid_format = False
        rows.append(
            {
                "key": spec["key"],
                "name": spec["name"],
                "label": spec["label"],
                "json_path": str(json_path),
                "cpio_path": str(cpio_path),
                "exists": json_path.is_file() and cpio_path.is_file() and valid_format,
            }
        )
    return rows


def get_specialized_shader_preset(key_or_name: str, output_dir=None):
    """Look up a specialized shader preset by key or preset name."""
    if not key_or_name:
        return None
    spec = _PRESET_LOOKUP.get(str(key_or_name).strip().casefold())
    if spec is None:
        return None
    base = presets_dir(output_dir)
    json_path = base / spec["json_filename"]
    cpio_path = base / spec["cpio_filename"]
    return {
        "key": spec["key"],
        "name": spec["name"],
        "label": spec["label"],
        "json_path": str(json_path),
        "cpio_path": str(cpio_path),
        "exists": json_path.is_file() and cpio_path.is_file(),
    }


def load_specialized_shader_preset(key_or_name: str, target, position=None, output_dir=None):
    """Load the saved specialized shader preset into *target* via `material_networks.load`."""
    from soul_pipeline import material_networks

    entry = get_specialized_shader_preset(key_or_name, output_dir=output_dir)
    if entry is None:
        raise ValueError(f"Unknown specialized shader preset: {key_or_name!r}")
    json_path = Path(entry["json_path"])
    if not json_path.is_file():
        raise FileNotFoundError(f"Specialized shader preset file not found: {json_path}")
    return material_networks.load(json_path, target, position=position)


def export_specialized_shader_presets(output_dir=None) -> dict:
    """Build and export all specialized shader presets to `presets/` (JSON + `.cpio`)."""
    import hou
    from soul_pipeline import material_networks

    out_dir = presets_dir(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    stage = hou.node("/stage")
    staging_net = stage.createNode("materiallibrary", "staging_export_specialized")
    exported = {}
    try:
        builders = (
            ("foliage", "ShaderFoliage", build_foliage_shader_subnet),
            ("universal_light", "ShaderUniversalLight", build_universal_light_shader_subnet),
        )
        for key, name, builder_fn in builders:
            subnet = builder_fn(staging_net, subnet_name=name)
            json_path = out_dir / f"{name}.json"
            cpio_path = out_dir / f"{name}.cpio"
            material_networks.save([subnet], json_path)
            staging_net.saveItemsToFile((subnet,), str(cpio_path))
            exported[f"{key}_json"] = str(json_path)
            exported[f"{key}_cpio"] = str(cpio_path)
        return exported
    finally:
        staging_net.destroy()
