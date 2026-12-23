"""ShaderMix subnet generator and preset exporter for SoulAssetLib.

Provides:
- build_shadermix_normal_subnet: MaterialX VOP subnet mixing 2 shaders via Normal/Slope,
  Primvars, or Textures with dual-frequency (Macro + Micro) noise breakup and height blend.
- build_shadermix_edgewear_subnet: MaterialX VOP subnet for edge wear / chipping using
  Karma curvature (convex peaks / concave crevices), built-in wear substrate, and dual-frequency breakup.
- export_presets: Exports both presets (ShaderMixNormal and ShaderMixEdgeWear) to the addon presets/ directory.
"""

from pathlib import Path
import textwrap
import hou

FORMAT = "soul-native-material-network-v1"


# ==============================================================================
# 1. SHADER MIX NORMAL (SLOPE / ATTRIB / TEXTURE MIXER)
# ==============================================================================

def build_shadermix_normal_subnet(parent_net, subnet_name="ShaderMixNormal"):
    """Builds and wires the complete ShaderMixNormal VOP subnetwork inside parent_net."""
    subnet = parent_net.createNode("subnet", subnet_name)

    # Clean up default input orphan (inputs are driven by explicit subnetconnectors)
    subin = subnet.node("subinput1")
    if subin is not None:
        subin.destroy()

    # ------------------------------------------------------------------
    # PARAMETER TEMPLATES
    # ------------------------------------------------------------------
    ptg = subnet.parmTemplateGroup()
    for p in subnet.parms():
        try:
            ptg.remove(p.name())
        except Exception:
            pass

    # TAB 1: General Blend & Mode
    tab_blend = hou.FolderParmTemplate("tab_blend", "Blend Settings")
    tab_blend.addParmTemplate(
        hou.MenuParmTemplate(
            "blend_mode",
            "Blend Mode",
            menu_items=("0", "1", "2", "3", "4", "5", "6"),
            menu_labels=(
                "Normal / Slope (World Up)",
                "Geometry Attribute / Primvar",
                "Texture Map",
                "External Mask Input",
                "Multiply (Normal * Attribute)",
                "Multiply (Normal * Texture)",
                "Combined (Normal * Attrib * Texture)",
            ),
            default_value=0,
        )
    )
    tab_blend.addParmTemplate(
        hou.MenuParmTemplate(
            "blend_type",
            "Blend Type",
            menu_items=("0", "1"),
            menu_labels=("Smooth Blend", "Height Blend (Modulated)"),
            default_value=0,
        )
    )
    tab_blend.addParmTemplate(
        hou.ToggleParmTemplate("invert_mask", "Invert Mask", default_value=False)
    )
    tab_blend.addParmTemplate(
        hou.FloatParmTemplate(
            "mask_mult", "Mask Intensity", 1, default_value=(1.0,), min=0.0, max=2.0
        )
    )
    tab_blend.addParmTemplate(hou.SeparatorParmTemplate("sep_view"))
    tab_blend.addParmTemplate(
        hou.MenuParmTemplate(
            "view_mode",
            "View / Debug Mode",
            menu_items=("0", "1", "2", "3"),
            menu_labels=(
                "Blended Material (Final Result)",
                "Shader 1 Only (Base)",
                "Shader 2 Only (Top)",
                "Blend Mask Preview (B&W)",
            ),
            default_value=0,
        )
    )
    ptg.append(tab_blend)

    # TAB 2: Normal / Slope Mask
    tab_slope = hou.FolderParmTemplate("tab_slope", "Normal / Slope")
    tab_slope.addParmTemplate(
        hou.MenuParmTemplate(
            "normal_space",
            "Normal Coordinate Space",
            menu_items=("0", "1"),
            menu_labels=("World Space", "Object Space"),
            default_value=0,
        )
    )
    tab_slope.addParmTemplate(
        hou.FloatParmTemplate("up_vector", "Up Vector", 3, default_value=(0.0, 1.0, 0.0))
    )
    tab_slope.addParmTemplate(
        hou.FloatParmTemplate(
            "slope_angle",
            "Slope Angle (Deg)",
            1,
            default_value=(45.0,),
            min=0.0,
            max=180.0,
        )
    )
    tab_slope.addParmTemplate(
        hou.FloatParmTemplate(
            "slope_falloff",
            "Slope Falloff",
            1,
            default_value=(0.2,),
            min=0.001,
            max=1.0,
        )
    )
    ptg.append(tab_slope)

    # TAB 2b: Creep, Crevice & Exclude (Salt / Snow Layer Accumulation)
    tab_salt = hou.FolderParmTemplate("tab_salt", "Creep & Crevice")
    tab_salt.addParmTemplate(
        hou.ToggleParmTemplate("enable_creep", "Capillary Ground Creep", default_value=False)
    )
    _creep_h = hou.FloatParmTemplate(
        "creep_height", "Creep Height", 1, default_value=(0.35,), min=0.01, max=5.0
    )
    _creep_h.setConditional(hou.parmCondType.HideWhen, "{ enable_creep == 0 }")
    tab_salt.addParmTemplate(_creep_h)
    _creep_s = hou.FloatParmTemplate(
        "creep_strength", "Creep Strength", 1, default_value=(0.85,), min=0.0, max=1.0
    )
    _creep_s.setConditional(hou.parmCondType.HideWhen, "{ enable_creep == 0 }")
    tab_salt.addParmTemplate(_creep_s)

    tab_salt.addParmTemplate(hou.SeparatorParmTemplate("sep_crevice"))
    tab_salt.addParmTemplate(
        hou.ToggleParmTemplate("enable_crevice", "Crevice & Joint Boost", default_value=False)
    )
    _crev_r = hou.FloatParmTemplate(
        "crevice_radius", "Crevice Radius", 1, default_value=(0.08,), min=0.001, max=1.0
    )
    _crev_r.setConditional(hou.parmCondType.HideWhen, "{ enable_crevice == 0 }")
    tab_salt.addParmTemplate(_crev_r)
    _crev_s = hou.FloatParmTemplate(
        "crevice_strength", "Crevice Strength", 1, default_value=(0.5,), min=0.0, max=1.0
    )
    _crev_s.setConditional(hou.parmCondType.HideWhen, "{ enable_crevice == 0 }")
    tab_salt.addParmTemplate(_crev_s)
    _crev_smp = hou.IntParmTemplate("crevice_samples", "Crevice Samples", 1, default_value=(16,))
    _crev_smp.setConditional(hou.parmCondType.HideWhen, "{ enable_crevice == 0 }")
    tab_salt.addParmTemplate(_crev_smp)

    tab_salt.addParmTemplate(hou.SeparatorParmTemplate("sep_exclude"))
    tab_salt.addParmTemplate(
        hou.ToggleParmTemplate("enable_exclude_mask", "Enable Exclude Mask Primvar", default_value=False)
    )
    _excl_n = hou.StringParmTemplate(
        "exclude_mask_name", "Exclude Mask Primvar Name", 1, default_value=("mask_exclude",)
    )
    _excl_n.setConditional(hou.parmCondType.HideWhen, "{ enable_exclude_mask == 0 }")
    tab_salt.addParmTemplate(_excl_n)
    ptg.append(tab_salt)

    # TAB 3: Geometry Attribute / Primvar
    tab_attrib = hou.FolderParmTemplate("tab_attrib", "Attribute / Primvar")
    _attr_n = hou.StringParmTemplate(
        "attrib_name", "Attribute / Primvar Name", 1, default_value=("mask",)
    )
    _attr_n.setConditional(hou.parmCondType.HideWhen, "{ blend_mode != 1 blend_mode != 4 blend_mode != 6 }")
    tab_attrib.addParmTemplate(_attr_n)
    _attr_d = hou.FloatParmTemplate(
        "attrib_default", "Default Fallback Value", 1, default_value=(0.0,)
    )
    _attr_d.setConditional(hou.parmCondType.HideWhen, "{ blend_mode != 1 blend_mode != 4 blend_mode != 6 }")
    tab_attrib.addParmTemplate(_attr_d)
    ptg.append(tab_attrib)

    # TAB 4: Texture Map Mask
    tab_tex = hou.FolderParmTemplate("tab_tex", "Texture Map")
    _mtex_cond = "{ blend_mode != 2 blend_mode != 5 blend_mode != 6 }"
    _mtex_f = hou.StringParmTemplate(
        "mask_texture_file",
        "Texture File",
        1,
        default_value=("",),
        string_type=hou.stringParmType.FileReference,
    )
    _mtex_f.setConditional(hou.parmCondType.HideWhen, _mtex_cond)
    tab_tex.addParmTemplate(_mtex_f)
    _mtex_t = hou.FloatParmTemplate("mask_uv_tiling", "UV Tiling", 2, default_value=(1.0, 1.0))
    _mtex_t.setConditional(hou.parmCondType.HideWhen, _mtex_cond)
    tab_tex.addParmTemplate(_mtex_t)
    _mtex_o = hou.FloatParmTemplate("mask_uv_offset", "UV Offset", 2, default_value=(0.0, 0.0))
    _mtex_o.setConditional(hou.parmCondType.HideWhen, _mtex_cond)
    tab_tex.addParmTemplate(_mtex_o)
    ptg.append(tab_tex)

    # TAB 5: Breakup & Edge Controls (High & Low Detail)
    tab_edge = hou.FolderParmTemplate("tab_edge", "Breakup & Edge Control")
    tab_edge.addParmTemplate(
        hou.ToggleParmTemplate(
            "noise_enable", "Enable Noise Breakup", default_value=True
        )
    )
    _n_cond = "{ noise_enable == 0 }"
    _n_sp = hou.MenuParmTemplate(
        "noise_space",
        "Noise Space",
        menu_items=("0", "1"),
        menu_labels=("World Space", "Object Space (Rest)"),
        default_value=0,
    )
    _n_sp.setConditional(hou.parmCondType.HideWhen, _n_cond)
    tab_edge.addParmTemplate(_n_sp)
    tab_edge.addParmTemplate(hou.SeparatorParmTemplate("sep_low"))
    _n_lf = hou.FloatParmTemplate(
        "noise_low_freq", "Low Detail Freq (Macro)", 1, default_value=(2.0,), min=0.1, max=50.0
    )
    _n_lf.setConditional(hou.parmCondType.HideWhen, _n_cond)
    tab_edge.addParmTemplate(_n_lf)
    _n_la = hou.FloatParmTemplate(
        "noise_low_amount", "Low Detail Amount", 1, default_value=(0.25,), min=0.0, max=1.0
    )
    _n_la.setConditional(hou.parmCondType.HideWhen, _n_cond)
    tab_edge.addParmTemplate(_n_la)
    tab_edge.addParmTemplate(hou.SeparatorParmTemplate("sep_high"))
    _n_hf = hou.FloatParmTemplate(
        "noise_high_freq", "High Detail Freq (Micro)", 1, default_value=(15.0,), min=1.0, max=100.0
    )
    _n_hf.setConditional(hou.parmCondType.HideWhen, _n_cond)
    tab_edge.addParmTemplate(_n_hf)
    _n_ha = hou.FloatParmTemplate(
        "noise_high_amount", "High Detail Amount", 1, default_value=(0.1,), min=0.0, max=1.0
    )
    _n_ha.setConditional(hou.parmCondType.HideWhen, _n_cond)
    tab_edge.addParmTemplate(_n_ha)
    tab_edge.addParmTemplate(hou.SeparatorParmTemplate("sep_edge"))
    tab_edge.addParmTemplate(
        hou.FloatParmTemplate(
            "edge_bias",
            "Edge Expand / Contract",
            1,
            default_value=(0.0,),
            min=-1.0,
            max=1.0,
        )
    )
    tab_edge.addParmTemplate(
        hou.FloatParmTemplate(
            "edge_softness",
            "Edge Softness / Feather",
            1,
            default_value=(0.1,),
            min=0.001,
            max=1.0,
        )
    )
    ptg.append(tab_edge)

    # TAB 6: Height Blend Controls
    tab_height = hou.FolderParmTemplate("tab_height", "Height Blend")
    _hb_cond = "{ blend_type == 0 }"
    _h_src = hou.MenuParmTemplate(
        "height_source",
        "Height Map Source",
        menu_items=("0", "1"),
        menu_labels=("Input Port (base_height_in)", "Embedded Texture Map"),
        default_value=0,
    )
    _h_src.setConditional(hou.parmCondType.HideWhen, _hb_cond)
    tab_height.addParmTemplate(_h_src)
    _h_tex = hou.StringParmTemplate(
        "height_texture_file",
        "Base Height Texture",
        1,
        default_value=("",),
        string_type=hou.stringParmType.FileReference,
    )
    _h_tex.setConditional(hou.parmCondType.HideWhen, "{ blend_type == 0 } { height_source != 1 }")
    tab_height.addParmTemplate(_h_tex)
    _h_tile = hou.FloatParmTemplate(
        "height_uv_tiling", "Height UV Tiling", 2, default_value=(1.0, 1.0)
    )
    _h_tile.setConditional(hou.parmCondType.HideWhen, "{ blend_type == 0 } { height_source != 1 }")
    tab_height.addParmTemplate(_h_tile)
    _h_mode = hou.MenuParmTemplate(
        "height_mode",
        "Growth / Settle Mode",
        menu_items=("0", "1"),
        menu_labels=(
            "Grow on Peaks First (Snow / Dust)",
            "Settle in Crevices First (Moss / Dirt / Mud)",
        ),
        default_value=0,
    )
    _h_mode.setConditional(hou.parmCondType.HideWhen, _hb_cond)
    tab_height.addParmTemplate(_h_mode)
    _h_con = hou.FloatParmTemplate(
        "height_contrast",
        "Height Transition Contrast",
        1,
        default_value=(0.15,),
        min=0.01,
        max=1.0,
    )
    _h_con.setConditional(hou.parmCondType.HideWhen, _hb_cond)
    tab_height.addParmTemplate(_h_con)
    ptg.append(tab_height)

    # TAB 7: Built-in Top Layer (Snow / Salt / Dust / Moss)
    tab_layer = hou.FolderParmTemplate("tab_layer", "Top Layer Material")
    tab_layer.addParmTemplate(
        hou.MenuParmTemplate(
            "top_layer_source",
            "Top Layer Source",
            menu_items=("0", "1"),
            menu_labels=("External Shader 2 (Input)", "Built-in Snow / Salt Layer"),
            default_value=0,
        )
    )
    _tl_cond = "{ top_layer_source == 0 }"

    def _add_tl(tmpl):
        tmpl.setConditional(hou.parmCondType.HideWhen, _tl_cond)
        tab_layer.addParmTemplate(tmpl)

    _add_tl(
        hou.FloatParmTemplate(
            "layer_color",
            "Layer Color",
            3,
            default_value=(0.92, 0.95, 0.98),
            look=hou.parmLook.ColorSquare,
            naming_scheme=hou.parmNamingScheme.RGBA,
        )
    )
    _add_tl(
        hou.FloatParmTemplate("layer_roughness", "Layer Roughness", 1, default_value=(0.45,), min=0.0, max=1.0)
    )
    _add_tl(
        hou.FloatParmTemplate("layer_sss_weight", "Subsurface Weight", 1, default_value=(0.35,), min=0.0, max=1.0)
    )
    _add_tl(
        hou.FloatParmTemplate(
            "layer_sss_color",
            "Subsurface Color",
            3,
            default_value=(0.72, 0.85, 0.98),
            look=hou.parmLook.ColorSquare,
            naming_scheme=hou.parmNamingScheme.RGBA,
        )
    )
    _add_tl(
        hou.FloatParmTemplate("layer_coat_weight", "Sparkle Coat Weight", 1, default_value=(0.15,), min=0.0, max=1.0)
    )
    _add_tl(
        hou.FloatParmTemplate("layer_coat_roughness", "Sparkle Coat Roughness", 1, default_value=(0.1,), min=0.0, max=1.0)
    )
    _add_tl(
        hou.FloatParmTemplate("layer_bump_strength", "Micro-Noise Bump Strength", 1, default_value=(0.15,), min=0.0, max=1.0)
    )
    _add_tl(
        hou.FloatParmTemplate("layer_bump_freq", "Micro-Noise Bump Freq", 1, default_value=(35.0,), min=1.0, max=200.0)
    )
    _add_tl(
        hou.FloatParmTemplate("layer_disp_amount", "Layer Displacement Amount", 1, default_value=(0.0,), min=0.0, max=0.2)
    )
    ptg.append(tab_layer)

    subnet.setParmTemplateGroup(ptg)

    # ------------------------------------------------------------------
    # INPUT & OUTPUT CONNECTORS
    # ------------------------------------------------------------------
    c_s1 = subnet.createNode("subnetconnector", "in_shader1")
    c_s1.parm("connectorkind").set("input")
    c_s1.parm("parmname").set("shader1")
    c_s1.parm("parmlabel").set("Shader 1 (Base)")
    c_s1.parm("parmtype").set("surface")

    c_s2 = subnet.createNode("subnetconnector", "in_shader2")
    c_s2.parm("connectorkind").set("input")
    c_s2.parm("parmname").set("shader2")
    c_s2.parm("parmlabel").set("Shader 2 (Top)")
    c_s2.parm("parmtype").set("surface")

    c_d1 = subnet.createNode("subnetconnector", "in_disp1")
    c_d1.parm("connectorkind").set("input")
    c_d1.parm("parmname").set("disp1")
    c_d1.parm("parmlabel").set("Displacement 1 (Base)")
    c_d1.parm("parmtype").set("displacement")

    c_d2 = subnet.createNode("subnetconnector", "in_disp2")
    c_d2.parm("connectorkind").set("input")
    c_d2.parm("parmname").set("disp2")
    c_d2.parm("parmlabel").set("Displacement 2 (Top)")
    c_d2.parm("parmtype").set("displacement")

    c_h = subnet.createNode("subnetconnector", "in_base_height")
    c_h.parm("connectorkind").set("input")
    c_h.parm("parmname").set("base_height_in")
    c_h.parm("parmlabel").set("Base Height Map (Float)")
    c_h.parm("parmtype").set("float")
    c_h.parm("floatdef").set(0.0)

    c_m = subnet.createNode("subnetconnector", "in_mask")
    c_m.parm("connectorkind").set("input")
    c_m.parm("parmname").set("mask_in")
    c_m.parm("parmlabel").set("External Mask (Float)")
    c_m.parm("parmtype").set("float")
    c_m.parm("floatdef").set(1.0)

    # ------------------------------------------------------------------
    # MASK GENERATORS
    # ------------------------------------------------------------------
    norm_node = subnet.createNode("mtlxnormal", "slope_normal")
    norm_node.parm("space").setExpression(
        "ifs(ch('../normal_space') == 0, 'world', 'object')"
    )

    const_up = subnet.createNode("mtlxconstant", "up_vector_const")
    const_up.parm("signature").set("vector3")
    const_up.parm("value_vector3x").setExpression('ch("../up_vectorx")')
    const_up.parm("value_vector3y").setExpression('ch("../up_vectory")')
    const_up.parm("value_vector3z").setExpression('ch("../up_vectorz")')

    slope_dot = subnet.createNode("mtlxdotproduct", "slope_dot")
    slope_dot.parm("signature").set("vector3")
    slope_dot.setInput(0, norm_node, 0)
    slope_dot.setInput(1, const_up, 0)

    slope_ss = subnet.createNode("mtlxsmoothstep", "slope_smoothstep")
    slope_ss.setInput(0, slope_dot, 0)
    slope_ss.parm("low").setExpression(
        'cos(ch("../slope_angle")) - ch("../slope_falloff")*0.5'
    )
    slope_ss.parm("high").setExpression(
        'cos(ch("../slope_angle")) + ch("../slope_falloff")*0.5'
    )

    attrib_node = subnet.createNode("mtlxgeompropvalue", "attrib_mask")
    attrib_node.parm("geomprop").setExpression('chs("../attrib_name")')
    attrib_node.parm("default").setExpression('ch("../attrib_default")')

    tc_node = subnet.createNode("mtlxtexcoord", "mask_uv")
    tc_node.parm("signature").set("vector2")

    tile_node = subnet.createNode("mtlxmultiply", "mask_tile")
    tile_node.parm("signature").set("vector2")
    tile_node.setInput(0, tc_node, 0)
    tile_node.parm("in2_vector2x").setExpression('ch("../mask_uv_tilingx")')
    tile_node.parm("in2_vector2y").setExpression('ch("../mask_uv_tilingy")')

    offset_node = subnet.createNode("mtlxadd", "mask_offset")
    offset_node.parm("signature").set("vector2")
    offset_node.setInput(0, tile_node, 0)
    offset_node.parm("in2_vector2x").setExpression('ch("../mask_uv_offsetx")')
    offset_node.parm("in2_vector2y").setExpression('ch("../mask_uv_offsety")')

    tex_node = subnet.createNode("mtlximage", "mask_texture")
    tex_node.parm("signature").set("default")
    tex_node.parm("file").setExpression('chs("../mask_texture_file")')
    tex_node.setInput(3, offset_node, 0)

    mult_norm_attrib = subnet.createNode("mtlxmultiply", "mult_norm_attrib")
    mult_norm_attrib.setInput(0, slope_ss, 0)
    mult_norm_attrib.setInput(1, attrib_node, 0)

    mult_norm_tex = subnet.createNode("mtlxmultiply", "mult_norm_tex")
    mult_norm_tex.setInput(0, slope_ss, 0)
    mult_norm_tex.setInput(1, tex_node, 0)

    mult_all = subnet.createNode("mtlxmultiply", "mult_all")
    mult_all.setInput(0, mult_norm_attrib, 0)
    mult_all.setInput(1, tex_node, 0)

    sw_blend_mode = subnet.createNode("mtlxswitch", "sw_blend_mode")
    sw_blend_mode.setInput(0, slope_ss, 0)
    sw_blend_mode.setInput(1, attrib_node, 0)
    sw_blend_mode.setInput(2, tex_node, 0)
    sw_blend_mode.setInput(3, c_m, 0)
    sw_blend_mode.setInput(4, mult_norm_attrib, 0)
    sw_blend_mode.setInput(5, mult_norm_tex, 0)
    sw_blend_mode.setInput(6, mult_all, 0)
    sw_blend_mode.parm("which").setExpression('ch("../blend_mode")')

    mask_mult_node = subnet.createNode("mtlxmultiply", "mask_intensity")
    mask_mult_node.setInput(0, sw_blend_mode, 0)
    mask_mult_node.parm("in2").setExpression('ch("../mask_mult")')

    const_one = subnet.createNode("mtlxconstant", "const_one")
    const_one.parm("value").set(1.0)

    sub_invert = subnet.createNode("mtlxsubtract", "sub_invert")
    sub_invert.setInput(0, const_one, 0)
    sub_invert.setInput(1, mask_mult_node, 0)

    mix_invert = subnet.createNode("mtlxmix", "mix_invert")
    mix_invert.setInput(0, sub_invert, 0)
    mix_invert.setInput(1, mask_mult_node, 0)
    mix_invert.parm("mix").setExpression('ch("../invert_mask")')

    # ------------------------------------------------------------------
    # DUAL NOISE BREAKUP (MACRO LOW + MICRO HIGH DETAIL) & REST SPACE
    # ------------------------------------------------------------------
    pos_world = subnet.createNode("mtlxposition", "pos_world")
    pos_world.parm("space").set("world")

    pos_obj_fb = subnet.createNode("mtlxposition", "pos_obj_fallback")
    pos_obj_fb.parm("space").set("object")

    pos_rest = subnet.createNode("mtlxgeompropvalue", "pos_rest")
    pos_rest.parm("signature").set("vector3")
    pos_rest.parm("geomprop").set("rest")
    pos_rest.setInput(1, pos_obj_fb, 0)

    pos_node = subnet.createNode("mtlxswitch", "pos_breakup")
    pos_node.parm("signature").set("vector3I")
    pos_node.setInput(0, pos_world, 0)
    pos_node.setInput(1, pos_rest, 0)
    pos_node.parm("which").setExpression('ch("../noise_space")')

    const_half = subnet.createNode("mtlxconstant", "const_half")
    const_half.parm("value").set(0.5)

    const_two = subnet.createNode("mtlxconstant", "const_two")
    const_two.parm("value").set(2.0)

    # ------------------------------------------------------------------
    # SALT / SNOW LAYER FEATURES: CAPILLARY CREEP, CREVICE BOOST, EXCLUDE
    # ------------------------------------------------------------------
    creep_sep = subnet.createNode("mtlxseparate3v", "creep_pos_sep")
    creep_sep.setInput(0, pos_rest, 0)

    creep_ss = subnet.createNode("mtlxsmoothstep", "creep_smoothstep")
    creep_ss.setInput(0, creep_sep, 1)  # Y component
    creep_ss.parm("low").set(0.0)
    creep_ss.parm("high").setExpression('max(0.001, ch("../creep_height"))')

    creep_inv = subnet.createNode("mtlxsubtract", "creep_invert")
    creep_inv.setInput(0, const_one, 0)
    creep_inv.setInput(1, creep_ss, 0)

    creep_scaled = subnet.createNode("mtlxmultiply", "creep_scaled")
    creep_scaled.setInput(0, creep_inv, 0)
    creep_scaled.parm("in2").setExpression('ch("../creep_strength")')

    creep_combined = subnet.createNode("mtlxmax", "creep_combined")
    creep_combined.setInput(0, mix_invert, 0)
    creep_combined.setInput(1, creep_scaled, 0)

    creep_sw = subnet.createNode("mtlxswitch", "creep_switch")
    creep_sw.parm("signature").set("floatI")
    creep_sw.setInput(0, mix_invert, 0)
    creep_sw.setInput(1, creep_combined, 0)
    creep_sw.parm("which").setExpression('ch("../enable_creep")')

    # Crevice & Joint Boost via kma_curvature concave output
    crev_curv = subnet.createNode("kma_curvature", "crevice_curvature")
    crev_curv.setInput(0, norm_node, 0)
    crev_curv.parm("samples").setExpression('ch("../crevice_samples")')
    crev_curv.parm("maxdistance").setExpression('ch("../crevice_radius")')

    crev_sub = subnet.createNode("mtlxsubtract", "crevice_sub_half")
    crev_sub.setInput(0, const_half, 0)
    crev_sub.setInput(1, crev_curv, 2)  # concave output

    crev_mul2 = subnet.createNode("mtlxmultiply", "crevice_mul_two")
    crev_mul2.setInput(0, crev_sub, 0)
    crev_mul2.setInput(1, const_two, 0)

    crev_clamp = subnet.createNode("mtlxclamp", "crevice_clamp")
    crev_clamp.setInput(0, crev_mul2, 0)
    crev_clamp.parm("low").set(0.0)
    crev_clamp.parm("high").set(1.0)

    crev_scaled = subnet.createNode("mtlxmultiply", "crevice_scaled")
    crev_scaled.setInput(0, crev_clamp, 0)
    crev_scaled.parm("in2").setExpression('ch("../crevice_strength")')

    crev_add = subnet.createNode("mtlxadd", "crevice_add")
    crev_add.setInput(0, creep_sw, 0)
    crev_add.setInput(1, crev_scaled, 0)

    crev_add_clamp = subnet.createNode("mtlxclamp", "crevice_add_clamp")
    crev_add_clamp.setInput(0, crev_add, 0)
    crev_add_clamp.parm("low").set(0.0)
    crev_add_clamp.parm("high").set(1.0)

    crev_sw = subnet.createNode("mtlxswitch", "crevice_switch")
    crev_sw.parm("signature").set("floatI")
    crev_sw.setInput(0, creep_sw, 0)
    crev_sw.setInput(1, crev_add_clamp, 0)
    crev_sw.parm("which").setExpression('ch("../enable_crevice")')

    # Exclude Mask Primvar: mask * clamp(1.0 - exclude, 0, 1)
    excl_pv = subnet.createNode("mtlxgeompropvalue", "exclude_mask_primvar")
    excl_pv.parm("geomprop").setExpression('chs("../exclude_mask_name")')
    excl_pv.parm("default").set(0.0)

    excl_inv = subnet.createNode("mtlxsubtract", "exclude_mask_invert")
    excl_inv.setInput(0, const_one, 0)
    excl_inv.setInput(1, excl_pv, 0)

    excl_clamp = subnet.createNode("mtlxclamp", "exclude_mask_clamp")
    excl_clamp.setInput(0, excl_inv, 0)
    excl_clamp.parm("low").set(0.0)
    excl_clamp.parm("high").set(1.0)

    excl_mult = subnet.createNode("mtlxmultiply", "exclude_mask_mult")
    excl_mult.setInput(0, crev_sw, 0)
    excl_mult.setInput(1, excl_clamp, 0)

    excl_sw = subnet.createNode("mtlxswitch", "exclude_mask_switch")
    excl_sw.parm("signature").set("floatI")
    excl_sw.setInput(0, crev_sw, 0)
    excl_sw.setInput(1, excl_mult, 0)
    excl_sw.parm("which").setExpression('ch("../enable_exclude_mask")')

    # Low Freq Noise (Macro)
    scale_pos_low = subnet.createNode("mtlxmultiply", "scale_pos_low")
    scale_pos_low.parm("signature").set("vector3FA")
    scale_pos_low.setInput(0, pos_node, 0)
    scale_pos_low.parm("in2").setExpression('ch("../noise_low_freq")')

    noise_low = subnet.createNode("mtlxnoise3d", "noise_low")
    noise_low.setInput(2, scale_pos_low, 0)

    noise_low_center = subnet.createNode("mtlxsubtract", "noise_low_center")
    noise_low_center.setInput(0, noise_low, 0)
    noise_low_center.setInput(1, const_half, 0)

    noise_low_scaled = subnet.createNode("mtlxmultiply", "noise_low_scaled")
    noise_low_scaled.setInput(0, noise_low_center, 0)
    noise_low_scaled.parm("in2").setExpression('ch("../noise_low_amount")')

    # High Freq Noise (Micro)
    scale_pos_high = subnet.createNode("mtlxmultiply", "scale_pos_high")
    scale_pos_high.parm("signature").set("vector3FA")
    scale_pos_high.setInput(0, pos_node, 0)
    scale_pos_high.parm("in2").setExpression('ch("../noise_high_freq")')

    noise_high = subnet.createNode("mtlxnoise3d", "noise_high")
    noise_high.setInput(2, scale_pos_high, 0)

    noise_high_center = subnet.createNode("mtlxsubtract", "noise_high_center")
    noise_high_center.setInput(0, noise_high, 0)
    noise_high_center.setInput(1, const_half, 0)

    noise_high_scaled = subnet.createNode("mtlxmultiply", "noise_high_scaled")
    noise_high_scaled.setInput(0, noise_high_center, 0)
    noise_high_scaled.parm("in2").setExpression('ch("../noise_high_amount")')

    # Combine Dual Noises
    noise_combined = subnet.createNode("mtlxadd", "noise_combined")
    noise_combined.setInput(0, noise_low_scaled, 0)
    noise_combined.setInput(1, noise_high_scaled, 0)

    mask_noisy = subnet.createNode("mtlxadd", "mask_plus_noise")
    mask_noisy.setInput(0, excl_sw, 0)
    mask_noisy.setInput(1, noise_combined, 0)

    mix_noise_toggle = subnet.createNode("mtlxmix", "mix_noise_toggle")
    mix_noise_toggle.setInput(0, mask_noisy, 0)
    mix_noise_toggle.setInput(1, excl_sw, 0)
    mix_noise_toggle.parm("mix").setExpression('ch("../noise_enable")')

    # ------------------------------------------------------------------
    # EDGE CONTROL & CLAMPING
    # ------------------------------------------------------------------
    edge_ss = subnet.createNode("mtlxsmoothstep", "edge_smoothstep")
    edge_ss.setInput(0, mix_noise_toggle, 0)
    edge_ss.parm("low").setExpression(
        '(0.5 - ch("../edge_bias")*0.5) - ch("../edge_softness")*0.5'
    )
    edge_ss.parm("high").setExpression(
        '(0.5 - ch("../edge_bias")*0.5) + ch("../edge_softness")*0.5'
    )

    mask_smooth = subnet.createNode("mtlxclamp", "mask_smooth_clamped")
    mask_smooth.setInput(0, edge_ss, 0)
    mask_smooth.parm("low").set(0.0)
    mask_smooth.parm("high").set(1.0)

    # ------------------------------------------------------------------
    # HEIGHT BLEND LOGIC
    # ------------------------------------------------------------------
    ht_tile = subnet.createNode("mtlxmultiply", "ht_tile")
    ht_tile.parm("signature").set("vector2")
    ht_tile.setInput(0, tc_node, 0)
    ht_tile.parm("in2_vector2x").setExpression('ch("../height_uv_tilingx")')
    ht_tile.parm("in2_vector2y").setExpression('ch("../height_uv_tilingy")')

    ht_img = subnet.createNode("mtlximage", "height_texture")
    ht_img.parm("signature").set("default")
    ht_img.parm("file").setExpression('chs("../height_texture_file")')
    ht_img.setInput(3, ht_tile, 0)

    sw_height_src = subnet.createNode("mtlxswitch", "sw_height_src")
    sw_height_src.setInput(0, c_h, 0)
    sw_height_src.setInput(1, ht_img, 0)
    sw_height_src.parm("which").setExpression('ch("../height_source")')

    ht_invert = subnet.createNode("mtlxsubtract", "ht_invert")
    ht_invert.setInput(0, const_one, 0)
    ht_invert.setInput(1, sw_height_src, 0)

    mix_ht_mode = subnet.createNode("mtlxmix", "mix_ht_mode")
    mix_ht_mode.setInput(0, ht_invert, 0)
    mix_ht_mode.setInput(1, sw_height_src, 0)
    mix_ht_mode.parm("mix").setExpression('ch("../height_mode")')

    ht_add = subnet.createNode("mtlxadd", "ht_add")
    ht_add.setInput(0, mask_smooth, 0)
    ht_add.setInput(1, mix_ht_mode, 0)

    ht_target = subnet.createNode("mtlxsubtract", "ht_target")
    ht_target.setInput(0, ht_add, 0)
    ht_target.setInput(1, const_half, 0)

    ht_ss = subnet.createNode("mtlxsmoothstep", "ht_smoothstep")
    ht_ss.setInput(0, ht_target, 0)
    ht_ss.parm("low").setExpression('0.5 - ch("../height_contrast")*0.5')
    ht_ss.parm("high").setExpression('0.5 + ch("../height_contrast")*0.5')

    mask_height_clamped = subnet.createNode("mtlxclamp", "mask_height_clamped")
    mask_height_clamped.setInput(0, ht_ss, 0)
    mask_height_clamped.parm("low").set(0.0)
    mask_height_clamped.parm("high").set(1.0)

    mix_blend_type = subnet.createNode("mtlxmix", "mix_blend_type")
    mix_blend_type.setInput(0, mask_height_clamped, 0)
    mix_blend_type.setInput(1, mask_smooth, 0)
    mix_blend_type.parm("mix").setExpression('ch("../blend_type")')

    final_mask = mix_blend_type

    # ------------------------------------------------------------------
    # BUILT-IN SNOW / SALT LAYER SURFACE & DISPLACEMENT (OPTIONAL)
    # ------------------------------------------------------------------
    layer_bump_scale_pos = subnet.createNode("mtlxmultiply", "layer_bump_scale_pos")
    layer_bump_scale_pos.parm("signature").set("vector3FA")
    layer_bump_scale_pos.setInput(0, pos_rest, 0)
    layer_bump_scale_pos.parm("in2").setExpression('ch("../layer_bump_freq")')

    layer_bump_noise = subnet.createNode("mtlxnoise3d", "layer_bump_noise")
    layer_bump_noise.setInput(2, layer_bump_scale_pos, 0)

    layer_bump = subnet.createNode("mtlxbump", "layer_bump")
    layer_bump.setInput(0, layer_bump_noise, 0)
    layer_bump.parm("scale").setExpression('ch("../layer_bump_strength")')
    layer_bump.setInput(2, norm_node, 0)

    builtin_layer_surf = subnet.createNode("mtlxopen_pbr_surface", "builtin_layer_surface")
    builtin_layer_surf.parm("base_colorr").setExpression('ch("../layer_colorr")')
    builtin_layer_surf.parm("base_colorg").setExpression('ch("../layer_colorg")')
    builtin_layer_surf.parm("base_colorb").setExpression('ch("../layer_colorb")')
    builtin_layer_surf.parm("specular_roughness").setExpression('ch("../layer_roughness")')
    builtin_layer_surf.parm("subsurface_weight").setExpression('ch("../layer_sss_weight")')
    builtin_layer_surf.parm("subsurface_colorr").setExpression('ch("../layer_sss_colorr")')
    builtin_layer_surf.parm("subsurface_colorg").setExpression('ch("../layer_sss_colorg")')
    builtin_layer_surf.parm("subsurface_colorb").setExpression('ch("../layer_sss_colorb")')
    builtin_layer_surf.parm("coat_weight").setExpression('ch("../layer_coat_weight")')
    builtin_layer_surf.parm("coat_roughness").setExpression('ch("../layer_coat_roughness")')
    builtin_layer_surf.setInput(builtin_layer_surf.inputIndex("geometry_normal"), layer_bump, 0)

    layer_disp_mult = subnet.createNode("mtlxmultiply", "layer_disp_mult")
    layer_disp_mult.setInput(0, final_mask, 0)
    layer_disp_mult.parm("in2").setExpression('ch("../layer_disp_amount")')

    builtin_layer_disp = subnet.createNode("mtlxdisplacement", "builtin_layer_disp")
    builtin_layer_disp.setInput(0, layer_disp_mult, 0)

    mix_top_surface = subnet.createNode("mtlxmix", "mix_top_surface")
    mix_top_surface.setInput(0, builtin_layer_surf, 0)  # fg (top_layer_source=1)
    mix_top_surface.setInput(1, c_s2, 0)                # bg (top_layer_source=0)
    mix_top_surface.parm("mix").setExpression('ch("../top_layer_source")')

    mix_top_disp = subnet.createNode("mtlxmix", "mix_top_disp")
    mix_top_disp.setInput(0, builtin_layer_disp, 0)  # fg (top_layer_source=1)
    mix_top_disp.setInput(1, c_d2, 0)                # bg (top_layer_source=0)
    mix_top_disp.parm("mix").setExpression('ch("../top_layer_source")')

    # ------------------------------------------------------------------
    # SURFACE SHADER MIX & VIEW MODES
    # ------------------------------------------------------------------
    const_zero = subnet.createNode("mtlxconstant", "const_zero")
    const_zero.parm("value").set(0.0)

    sw_view_mask = subnet.createNode("mtlxswitch", "sw_view_mask")
    sw_view_mask.setInput(0, final_mask, 0)
    sw_view_mask.setInput(1, const_zero, 0)
    sw_view_mask.setInput(2, const_one, 0)
    sw_view_mask.setInput(3, final_mask, 0)
    sw_view_mask.parm("which").setExpression('ch("../view_mode")')

    mix_surface = subnet.createNode("mtlxmix", "mix_surface")
    mix_surface.setInput(0, mix_top_surface, 0)
    mix_surface.setInput(1, c_s1, 0)
    mix_surface.setInput(2, sw_view_mask, 0)

    # OpenPBR-compatible unlit B&W mask preview (Karma XPU safe!)
    preview_mask_rgb = subnet.createNode("mtlxcombine3", "preview_mask_rgb")
    preview_mask_rgb.parm("signature").set("color3")
    preview_mask_rgb.setInput(0, final_mask, 0)
    preview_mask_rgb.setInput(1, final_mask, 0)
    preview_mask_rgb.setInput(2, final_mask, 0)

    preview_unlit = subnet.createNode("mtlxopen_pbr_surface", "preview_unlit")
    preview_unlit.parm("base_weight").set(0.0)
    preview_unlit.parm("specular_weight").set(0.0)
    preview_unlit.parm("emission_luminance").set(1.0)
    preview_unlit.setInput(preview_unlit.inputIndex("emission_color"), preview_mask_rgb, 0)

    mix_view_final = subnet.createNode("mtlxmix", "mix_view_final")
    mix_view_final.setInput(0, preview_unlit, 0)
    mix_view_final.setInput(1, mix_surface, 0)
    mix_view_final.parm("mix").setExpression(
        'if(ch("../view_mode") == 3, 1.0, 0.0)'
    )

    # ------------------------------------------------------------------
    # DISPLACEMENT MIXING
    # ------------------------------------------------------------------
    mix_disp = subnet.createNode("mtlxmix", "mix_displacement")
    mix_disp.setInput(0, mix_top_disp, 0)
    mix_disp.setInput(1, c_d1, 0)
    mix_disp.setInput(2, final_mask, 0)

    # ------------------------------------------------------------------
    # MATERIAL SUBNET OUTPUT NODE
    # ------------------------------------------------------------------
    out_node = subnet.node("suboutput1")
    if out_node is None:
        out_node = subnet.createNode("suboutput", "output")
    else:
        out_node.setName("output")
    out_node.parm("name1").set("surface")
    out_node.parm("name2").set("displacement")
    out_node.parm("name3").set("mask_out")
    out_node.setInput(0, mix_view_final, 0)
    out_node.setInput(1, mix_disp, 0)
    out_node.setInput(2, final_mask, 0)

    # ------------------------------------------------------------------
    # COLOR-CODING & NETWORK BOXES
    # ------------------------------------------------------------------
    _organize_and_frame_normal_network(
        subnet=subnet,
        nodes={
            # Slope
            "slope_normal": norm_node,
            "up_vector_const": const_up,
            "slope_dot": slope_dot,
            "slope_smoothstep": slope_ss,
            # Attrib
            "attrib_mask": attrib_node,
            # Texture
            "mask_uv": tc_node,
            "mask_tile": tile_node,
            "mask_offset": offset_node,
            "mask_texture": tex_node,
            # Combiner & Invert
            "in_mask": c_m,
            "mult_norm_attrib": mult_norm_attrib,
            "mult_norm_tex": mult_norm_tex,
            "mult_all": mult_all,
            "sw_blend_mode": sw_blend_mode,
            "mask_intensity": mask_mult_node,
            "const_one": const_one,
            "sub_invert": sub_invert,
            "mix_invert": mix_invert,
            # Dual Noise Breakup & Rest Space
            "pos_world": pos_world,
            "pos_obj_fallback": pos_obj_fb,
            "pos_rest": pos_rest,
            "pos_breakup": pos_node,
            "const_half": const_half,
            "const_two": const_two,
            # Creep, Crevice & Exclude
            "creep_pos_sep": creep_sep,
            "creep_smoothstep": creep_ss,
            "creep_invert": creep_inv,
            "creep_scaled": creep_scaled,
            "creep_combined": creep_combined,
            "creep_switch": creep_sw,
            "crevice_curvature": crev_curv,
            "crevice_sub_half": crev_sub,
            "crevice_mul_two": crev_mul2,
            "crevice_clamp": crev_clamp,
            "crevice_scaled": crev_scaled,
            "crevice_add": crev_add,
            "crevice_add_clamp": crev_add_clamp,
            "crevice_switch": crev_sw,
            "exclude_mask_primvar": excl_pv,
            "exclude_mask_invert": excl_inv,
            "exclude_mask_clamp": excl_clamp,
            "exclude_mask_mult": excl_mult,
            "exclude_mask_switch": excl_sw,
            "scale_pos_low": scale_pos_low,
            "noise_low": noise_low,
            "noise_low_center": noise_low_center,
            "noise_low_scaled": noise_low_scaled,
            "scale_pos_high": scale_pos_high,
            "noise_high": noise_high,
            "noise_high_center": noise_high_center,
            "noise_high_scaled": noise_high_scaled,
            "noise_combined": noise_combined,
            "mask_plus_noise": mask_noisy,
            "mix_noise_toggle": mix_noise_toggle,
            # Edge
            "edge_smoothstep": edge_ss,
            "mask_smooth_clamped": mask_smooth,
            # Height
            "in_base_height": c_h,
            "ht_tile": ht_tile,
            "height_texture": ht_img,
            "sw_height_src": sw_height_src,
            "ht_invert": ht_invert,
            "mix_ht_mode": mix_ht_mode,
            "ht_add": ht_add,
            "ht_target": ht_target,
            "ht_ss": ht_ss,
            "mask_height_clamped": mask_height_clamped,
            "mix_blend_type": mix_blend_type,
            # Built-in Top Layer
            "layer_bump_scale_pos": layer_bump_scale_pos,
            "layer_bump_noise": layer_bump_noise,
            "layer_bump": layer_bump,
            "builtin_layer_surface": builtin_layer_surf,
            "layer_disp_mult": layer_disp_mult,
            "builtin_layer_disp": builtin_layer_disp,
            "mix_top_surface": mix_top_surface,
            "mix_top_disp": mix_top_disp,
            # Mixing & Preview
            "in_shader1": c_s1,
            "in_shader2": c_s2,
            "in_disp1": c_d1,
            "in_disp2": c_d2,
            "const_zero": const_zero,
            "sw_view_mask": sw_view_mask,
            "mix_surface": mix_surface,
            "preview_mask_rgb": preview_mask_rgb,
            "preview_unlit": preview_unlit,
            "mix_view_final": mix_view_final,
            "mix_displacement": mix_disp,
            # Outputs
            "output": out_node,
        },
    )

    subnet.setMaterialFlag(True)
    return subnet


def _organize_and_frame_normal_network(subnet, nodes):
    """Colors nodes and arranges ShaderMixNormal into styled network boxes."""
    col_input = hou.Color((0.25, 0.65, 0.8))
    col_output = hou.Color((0.2, 0.75, 0.45))
    col_generator = hou.Color((0.35, 0.65, 0.45))
    col_math = hou.Color((0.75, 0.55, 0.3))
    col_filter = hou.Color((0.3, 0.6, 0.85))
    col_mix = hou.Color((0.85, 0.6, 0.2))
    col_const = hou.Color((0.55, 0.55, 0.6))
    col_preview = hou.Color((0.95, 0.8, 0.25))

    color_map = {
        "in_shader1": col_input, "in_shader2": col_input, "in_disp1": col_input,
        "in_disp2": col_input, "in_base_height": col_input, "in_mask": col_input,
        "output": col_output,
        "slope_normal": col_generator, "attrib_mask": col_generator, "mask_texture": col_generator,
        "noise_low": col_generator, "noise_high": col_generator, "height_texture": col_generator,
        "up_vector_const": col_const, "mask_uv": col_const, "mask_tile": col_const,
        "mask_offset": col_const, "pos_breakup": col_const, "scale_pos_low": col_const,
        "scale_pos_high": col_const, "const_one": col_const, "const_half": col_const,
        "const_zero": col_const, "ht_tile": col_const,
        "slope_dot": col_math, "mult_norm_attrib": col_math, "mult_norm_tex": col_math,
        "mult_all": col_math, "mask_intensity": col_math, "sub_invert": col_math,
        "noise_low_center": col_math, "noise_low_scaled": col_math,
        "noise_high_center": col_math, "noise_high_scaled": col_math,
        "noise_combined": col_math, "mask_plus_noise": col_math,
        "ht_invert": col_math, "ht_add": col_math, "ht_target": col_math,
        "slope_smoothstep": col_filter, "edge_smoothstep": col_filter,
        "mask_smooth_clamped": col_filter, "ht_ss": col_filter, "mask_height_clamped": col_filter,
        "sw_blend_mode": col_mix, "mix_invert": col_mix, "mix_noise_toggle": col_mix,
        "sw_height_src": col_mix, "mix_ht_mode": col_mix, "mix_blend_type": col_mix,
        "sw_view_mask": col_mix, "mix_surface": col_mix, "mix_view_final": col_mix,
        "mix_displacement": col_mix, "preview_unlit": col_preview,
    }

    for name, node in nodes.items():
        if node and name in color_map:
            node.setColor(color_map[name])

    for b in list(subnet.networkBoxes()):
        b.destroy()

    def make_box(name: str, comment: str, color_rgb: tuple, node_positions: list):
        valid = [(nodes.get(n_name), pos) for n_name, pos in node_positions if nodes.get(n_name) is not None]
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

    # 1. Slope Mask Box
    make_box(
        "netbox_slope",
        "Normal / Slope Mask",
        (0.45, 0.35, 0.65),
        [
            ("slope_normal", (0.0, 16.5)),
            ("up_vector_const", (0.0, 14.0)),
            ("slope_dot", (3.5, 15.25)),
            ("slope_smoothstep", (7.0, 15.25)),
        ],
    )

    # 2. Attribute Mask Box
    make_box(
        "netbox_attrib",
        "Primvar / Attribute Mask",
        (0.25, 0.55, 0.5),
        [("attrib_mask", (7.0, 9.5))],
    )

    # 3. Texture Mask Box
    make_box(
        "netbox_texture",
        "Texture Map Mask",
        (0.35, 0.5, 0.35),
        [
            ("mask_uv", (0.0, 3.5)),
            ("mask_tile", (3.0, 3.5)),
            ("mask_offset", (6.0, 3.5)),
            ("mask_texture", (9.0, 3.5)),
        ],
    )

    # 4. Mask Combiner & Invert Box
    make_box(
        "netbox_combiner",
        "Mask Combiner & Invert",
        (0.3, 0.45, 0.55),
        [
            ("in_mask", (13.5, 3.5)),
            ("mult_norm_attrib", (13.5, 12.0)),
            ("mult_norm_tex", (13.5, 9.5)),
            ("mult_all", (13.5, 7.0)),
            ("sw_blend_mode", (17.5, 9.5)),
            ("mask_intensity", (21.0, 9.5)),
            ("const_one", (21.0, 6.5)),
            ("sub_invert", (24.0, 6.5)),
            ("mix_invert", (27.0, 9.5)),
        ],
    )

    # 5. Dual Noise Breakup Box (Macro + Micro) + Rest Space & Creep/Crevice/Exclude
    make_box(
        "netbox_noise",
        "Creep/Crevice/Exclude & Dual-Frequency Noise Breakup",
        (0.7, 0.45, 0.25),
        [
            ("pos_world", (31.5, 22.0)),
            ("pos_obj_fallback", (31.5, 19.5)),
            ("pos_rest", (35.0, 19.5)),
            ("pos_breakup", (38.5, 17.5)),
            ("const_half", (31.5, 10.5)),
            ("const_two", (31.5, 8.0)),
            # Creep
            ("creep_pos_sep", (35.0, 26.5)),
            ("creep_smoothstep", (38.5, 26.5)),
            ("creep_invert", (41.5, 26.5)),
            ("creep_scaled", (44.5, 26.5)),
            ("creep_combined", (48.0, 26.5)),
            ("creep_switch", (51.5, 26.5)),
            # Crevice
            ("crevice_curvature", (35.0, 23.0)),
            ("crevice_sub_half", (38.5, 23.0)),
            ("crevice_mul_two", (41.5, 23.0)),
            ("crevice_clamp", (44.5, 23.0)),
            ("crevice_scaled", (48.0, 23.0)),
            ("crevice_add", (51.5, 23.0)),
            ("crevice_add_clamp", (54.5, 23.0)),
            ("crevice_switch", (57.5, 23.0)),
            # Exclude
            ("exclude_mask_primvar", (35.0, 14.0)),
            ("exclude_mask_invert", (38.5, 14.0)),
            ("exclude_mask_clamp", (41.5, 14.0)),
            ("exclude_mask_mult", (44.5, 14.0)),
            ("exclude_mask_switch", (48.0, 14.0)),
            # Low branch
            ("scale_pos_low", (41.5, 17.5)),
            ("noise_low", (44.5, 17.5)),
            ("noise_low_center", (48.0, 17.5)),
            ("noise_low_scaled", (51.5, 17.5)),
            # High branch
            ("scale_pos_high", (41.5, 11.0)),
            ("noise_high", (44.5, 11.0)),
            ("noise_high_center", (48.0, 11.0)),
            ("noise_high_scaled", (51.5, 11.0)),
            # Combine
            ("noise_combined", (54.5, 13.5)),
            ("mask_plus_noise", (57.5, 11.0)),
            ("mix_noise_toggle", (60.5, 10.0)),
        ],
    )

    # 6. Edge Control Box
    make_box(
        "netbox_edge",
        "Edge Control & Clamping",
        (0.25, 0.5, 0.65),
        [
            ("edge_smoothstep", (65.0, 10.0)),
            ("mask_smooth_clamped", (68.5, 10.0)),
        ],
    )

    # 7. Height Blend Box
    make_box(
        "netbox_height",
        "Height-Aware Blend (Modulated)",
        (0.65, 0.45, 0.25),
        [
            ("in_base_height", (73.0, 5.0)),
            ("ht_tile", (73.0, 2.0)),
            ("height_texture", (76.0, 2.0)),
            ("sw_height_src", (79.5, 3.5)),
            ("ht_invert", (83.0, 2.0)),
            ("mix_ht_mode", (86.5, 3.5)),
            ("ht_add", (90.0, 7.5)),
            ("ht_target", (93.0, 7.5)),
            ("ht_ss", (96.0, 7.5)),
            ("mask_height_clamped", (99.0, 7.5)),
            ("mix_blend_type", (102.5, 9.0)),
        ],
    )

    # 8. Mixing & Preview Box (with Built-in Snow/Salt Layer)
    make_box(
        "netbox_mix_preview",
        "Surface & Displacement Mixing (Built-in Snow/Salt Layer)",
        (0.75, 0.55, 0.2),
        [
            ("layer_bump_scale_pos", (107.0, 19.0)),
            ("layer_bump_noise", (110.0, 19.0)),
            ("layer_bump", (113.0, 19.0)),
            ("builtin_layer_surface", (116.5, 19.0)),
            ("layer_disp_mult", (110.0, -2.0)),
            ("builtin_layer_disp", (113.5, -2.0)),
            ("in_shader1", (107.0, 13.5)),
            ("in_shader2", (107.0, 11.0)),
            ("in_disp1", (107.0, 3.5)),
            ("in_disp2", (107.0, 1.0)),
            ("mix_top_surface", (119.5, 12.0)),
            ("mix_top_disp", (116.5, 1.0)),
            ("const_zero", (107.0, 8.0)),
            ("sw_view_mask", (110.5, 9.0)),
            ("mix_surface", (123.0, 12.0)),
            ("preview_mask_rgb", (119.5, 16.5)),
            ("preview_unlit", (123.0, 16.5)),
            ("mix_view_final", (127.0, 13.0)),
            ("mix_displacement", (123.0, 2.0)),
        ],
    )

    # 9. Material Outputs Box
    make_box(
        "netbox_outputs",
        "Material Outputs",
        (0.15, 0.5, 0.3),
        [
            ("output", (132.5, 13.0)),
        ],
    )


# ==============================================================================
# 2. SHADER MIX EDGE WEAR (KARMA CURVATURE CHIPPING & WEAR MIXER)
# ==============================================================================

_EDGEWEAR_FIND_SURF_PY = """\
def _find_surf(n, depth=0, seen=None):
    if n is None or depth > 4:
        return None
    if seen is None:
        seen = set()
    if n in seen:
        return None
    seen.add(n)
    if n.parm("basecolor_texture") is not None:
        return n
    tn = n.type().name()
    if "open_pbr_surface" in tn or "standard_surface" in tn:
        return n
    if tn == "subnetconnector" and n.parent() is not None:
        idx = -1
        pn = n.parm("parmname").eval() if n.parm("parmname") else ""
        p = n.parent()
        if hasattr(p, "inputNames") and pn in p.inputNames():
            idx = p.inputNames().index(pn)
        if idx >= 0 and idx < len(p.inputs()):
            r = _find_surf(p.inputs()[idx], depth + 1, seen)
            if r is not None:
                return r
    for c in n.children():
        if c.type().name() == "suboutput" and c.inputs():
            r = _find_surf(c.inputs()[0], depth + 1, seen)
            if r is not None:
                return r
    for c in n.children():
        ctn = c.type().name()
        if "open_pbr_surface" in ctn or "standard_surface" in ctn:
            return c
    if "mtlxmix" in tn or "mtlxswitch" in tn:
        inps = n.inputs()
        for idx in (1, 0):
            if idx < len(inps) and inps[idx] is not None:
                r = _find_surf(inps[idx], depth + 1, seen)
                if r is not None:
                    return r
    return None
"""

_EDGEWEAR_FIND_PORT_IMG_PY = """\
def _find_port_img(surf, port_name):
    src = None
    for c in surf.inputConnections():
        if c.inputName() == port_name:
            src = c.inputNode()
            break
    if src is None:
        return None
    q = [src]
    vis = set()
    while q and len(vis) < 16:
        cur = q.pop(0)
        if cur is None or cur in vis:
            continue
        vis.add(cur)
        tn = cur.type().name()
        if "mtlximage" in tn or "kma_hextiled_" in tn:
            if cur.parm("file") and cur.evalParm("file"):
                return cur
        if "mtlxswitch" in tn and cur.parm("which"):
            w = int(cur.evalParm("which"))
            conns = [c.inputNode() for c in cur.inputConnections() if c.inputIndex() == w]
            for nxt in conns:
                q.append(nxt)
        else:
            for c in cur.inputConnections():
                q.append(c.inputNode())
    return None
"""


def _edgewear_expr(body: str) -> str:
    """Wrap an upstream-inspection body in a self-contained Houdini Python parm expression."""
    lines = ["def _edgewear_eval():"]
    for ln in _EDGEWEAR_FIND_SURF_PY.strip().splitlines():
        lines.append("    " + ln)
    for ln in _EDGEWEAR_FIND_PORT_IMG_PY.strip().splitlines():
        lines.append("    " + ln)
    lines.append("    me = hou.pwd().parent()")
    lines.append("    s = _find_surf(me.input(0))")
    for ln in textwrap.dedent(body).strip().splitlines():
        lines.append("    " + ln)
    lines.append("return _edgewear_eval()")
    return "\n".join(lines)


def build_shadermix_edgewear_subnet(parent_net, subnet_name="ShaderMixEdgeWear"):
    """Builds the complete ShaderMixEdgeWear VOP subnetwork utilizing Karma curvature."""
    subnet = parent_net.createNode("subnet", subnet_name)

    # Clean up default input orphan (inputs are driven by explicit subnetconnectors)
    subin = subnet.node("subinput1")
    if subin is not None:
        subin.destroy()

    # ------------------------------------------------------------------
    # PARAMETER TEMPLATES
    # ------------------------------------------------------------------
    ptg = subnet.parmTemplateGroup()
    for p in subnet.parms():
        try:
            ptg.remove(p.name())
        except Exception:
            pass

    # TAB 1: General Wear Settings
    tab_gen = hou.FolderParmTemplate("tab_gen", "Edge Wear Settings")
    tab_gen.addParmTemplate(
        hou.MenuParmTemplate(
            "blend_type",
            "Chipping Style",
            menu_items=("0", "1"),
            menu_labels=("Smooth Wear Blend", "Height-Modulated Chipping"),
            default_value=0,
        )
    )
    tab_gen.addParmTemplate(
        hou.ToggleParmTemplate("invert_mask", "Invert Wear Mask", default_value=False)
    )
    tab_gen.addParmTemplate(
        hou.FloatParmTemplate(
            "wear_intensity", "Wear Intensity Multiplier", 1, default_value=(1.0,), min=0.0, max=2.0
        )
    )
    tab_gen.addParmTemplate(hou.SeparatorParmTemplate("sep_view"))
    tab_gen.addParmTemplate(
        hou.MenuParmTemplate(
            "view_mode",
            "View / Debug Mode",
            menu_items=("0", "1", "2", "3"),
            menu_labels=(
                "Blended Surface (Final Result)",
                "Base Shader Only",
                "Wear Layer Only",
                "Edge Wear Mask Preview (B&W)",
            ),
            default_value=0,
        )
    )
    ptg.append(tab_gen)

    # TAB 2: Curvature & Edge Detection
    tab_curv = hou.FolderParmTemplate("tab_curv", "Curvature & Edge Detection")
    tab_curv.addParmTemplate(
        hou.MenuParmTemplate(
            "curvature_source",
            "Curvature Source",
            menu_items=("0", "1", "2", "3"),
            menu_labels=(
                "Karma Raytraced Curvature",
                "SP_Paint (mask_rgb.b)",
                "Primvar Attribute",
                "Combined (Raytraced + Primvar)",
            ),
            default_value=0,
        )
    )
    _cpv_parm = hou.StringParmTemplate(
        "curv_primvar_name", "Curvature Primvar Name", 1, default_value=("curvature",)
    )
    _cpv_parm.setConditional(hou.parmCondType.HideWhen, "{ curvature_source != 2 curvature_source != 3 }")
    tab_curv.addParmTemplate(_cpv_parm)
    tab_curv.addParmTemplate(
        hou.MenuParmTemplate(
            "curvature_mode",
            "Curvature Detection Target",
            menu_items=("0", "1", "2"),
            menu_labels=(
                "Convex Edges (Chipping / Wear on Ridges)",
                "Concave Crevices (Dirt / Cavity Accumulation)",
                "Combined Curvature",
            ),
            default_value=0,
        )
    )
    _kma_curv_cond = "{ curvature_source != 0 curvature_source != 3 }"
    _wr = hou.FloatParmTemplate(
        "wear_radius", "Wear Radius / Edge Width", 1, default_value=(0.05,), min=0.001, max=1.0
    )
    _wr.setConditional(hou.parmCondType.HideWhen, _kma_curv_cond)
    tab_curv.addParmTemplate(_wr)
    _ws = hou.FloatParmTemplate(
        "wear_scale", "Curvature Scale", 1, default_value=(1.5,), min=0.1, max=10.0
    )
    _ws.setConditional(hou.parmCondType.HideWhen, _kma_curv_cond)
    tab_curv.addParmTemplate(_ws)
    _wb = hou.FloatParmTemplate(
        "wear_bias", "Curvature Bias / Contrast", 1, default_value=(0.5,), min=0.0, max=1.0
    )
    _wb.setConditional(hou.parmCondType.HideWhen, _kma_curv_cond)
    tab_curv.addParmTemplate(_wb)
    _cs = hou.IntParmTemplate("curv_samples", "Curvature Quality Samples", 1, default_value=(32,))
    _cs.setConditional(hou.parmCondType.HideWhen, _kma_curv_cond)
    tab_curv.addParmTemplate(_cs)
    tab_curv.addParmTemplate(hou.SeparatorParmTemplate("sep_dir_bias"))
    tab_curv.addParmTemplate(
        hou.ToggleParmTemplate("enable_dir_bias", "Enable Directional Bias", default_value=False)
    )
    _db_cond = "{ enable_dir_bias == 0 }"
    _db_vec = hou.FloatParmTemplate("dir_bias_vec", "Bias Direction", 3, default_value=(0.0, 1.0, 0.0))
    _db_vec.setConditional(hou.parmCondType.HideWhen, _db_cond)
    tab_curv.addParmTemplate(_db_vec)
    _db_ang = hou.FloatParmTemplate(
        "dir_bias_angle", "Bias Angle (Deg)", 1, default_value=(60.0,), min=0.0, max=180.0
    )
    _db_ang.setConditional(hou.parmCondType.HideWhen, _db_cond)
    tab_curv.addParmTemplate(_db_ang)
    _db_str = hou.FloatParmTemplate(
        "dir_bias_strength", "Bias Strength", 1, default_value=(0.7,), min=0.0, max=1.0
    )
    _db_str.setConditional(hou.parmCondType.HideWhen, _db_cond)
    tab_curv.addParmTemplate(_db_str)
    tab_curv.addParmTemplate(hou.SeparatorParmTemplate("sep_limit"))
    tab_curv.addParmTemplate(
        hou.MenuParmTemplate(
            "mask_limiting_mode",
            "Area Limiter",
            menu_items=("0", "1"),
            menu_labels=("Curvature Only (All Edges)", "Multiply by Primvar Attribute"),
            default_value=0,
        )
    )
    limit_attr_parm = hou.StringParmTemplate(
        "limit_attrib_name", "Limiting Attribute Name", 1, default_value=("wear_mask",)
    )
    limit_attr_parm.setConditional(hou.parmCondType.HideWhen, "{ mask_limiting_mode == 0 }")
    tab_curv.addParmTemplate(limit_attr_parm)
    ptg.append(tab_curv)

    # TAB 3: Dual Breakup (High / Low Detail)
    tab_edge = hou.FolderParmTemplate("tab_edge", "Breakup & Edge Control")
    tab_edge.addParmTemplate(
        hou.ToggleParmTemplate("noise_enable", "Enable Edge Noise Breakup", default_value=True)
    )
    _en_cond = "{ noise_enable == 0 }"
    _en_sp = hou.MenuParmTemplate(
        "noise_space",
        "Noise Space",
        menu_items=("0", "1"),
        menu_labels=("World Space", "Object Space (Rest)"),
        default_value=0,
    )
    _en_sp.setConditional(hou.parmCondType.HideWhen, _en_cond)
    tab_edge.addParmTemplate(_en_sp)
    tab_edge.addParmTemplate(hou.SeparatorParmTemplate("sep_macro"))
    _en_lf = hou.FloatParmTemplate(
        "noise_low_freq", "Low Detail Freq (Macro)", 1, default_value=(4.0,), min=0.1, max=50.0
    )
    _en_lf.setConditional(hou.parmCondType.HideWhen, _en_cond)
    tab_edge.addParmTemplate(_en_lf)
    _en_la = hou.FloatParmTemplate(
        "noise_low_amount", "Low Detail Amount", 1, default_value=(0.3,), min=0.0, max=1.0
    )
    _en_la.setConditional(hou.parmCondType.HideWhen, _en_cond)
    tab_edge.addParmTemplate(_en_la)
    tab_edge.addParmTemplate(hou.SeparatorParmTemplate("sep_micro"))
    _en_hf = hou.FloatParmTemplate(
        "noise_high_freq", "High Detail Freq (Micro / Chipping)", 1, default_value=(25.0,), min=1.0, max=100.0
    )
    _en_hf.setConditional(hou.parmCondType.HideWhen, _en_cond)
    tab_edge.addParmTemplate(_en_hf)
    _en_ha = hou.FloatParmTemplate(
        "noise_high_amount", "High Detail Amount", 1, default_value=(0.15,), min=0.0, max=1.0
    )
    _en_ha.setConditional(hou.parmCondType.HideWhen, _en_cond)
    tab_edge.addParmTemplate(_en_ha)
    tab_edge.addParmTemplate(hou.SeparatorParmTemplate("sep_edge_adjust"))
    tab_edge.addParmTemplate(
        hou.FloatParmTemplate(
            "edge_bias", "Edge Threshold / Expand", 1, default_value=(0.15,), min=0.0, max=1.0
        )
    )
    tab_edge.addParmTemplate(
        hou.FloatParmTemplate(
            "edge_softness", "Edge Softness / Feather", 1, default_value=(0.10,), min=0.001, max=1.0
        )
    )
    ptg.append(tab_edge)

    # TAB 4: Wear Layer Material (Adjusted Main Shader or Simple Diffuse)
    tab_sub = hou.FolderParmTemplate("tab_sub", "Wear Layer Material")
    tab_sub.addParmTemplate(
        hou.MenuParmTemplate(
            "wear_mode",
            "Wear Material Mode",
            menu_items=("0", "1"),
            menu_labels=("Adjusted Main Shader (Unified)", "Simple Diffuse (Toon / Outline)"),
            default_value=0,
        )
    )

    def _add_wear_parm(parm_tmpl, hide_expr="{ wear_mode != 0 }"):
        parm_tmpl.setConditional(hou.parmCondType.HideWhen, hide_expr)
        tab_sub.addParmTemplate(parm_tmpl)

    _add_wear_parm(hou.SeparatorParmTemplate("sep_wear_color"))
    _add_wear_parm(
        hou.FloatParmTemplate("wear_saturation", "Wear Saturation", 1, default_value=(0.25,), min=0.0, max=2.0)
    )
    _add_wear_parm(
        hou.FloatParmTemplate("wear_brightness", "Wear Brightness / Gain", 1, default_value=(1.35,), min=0.0, max=4.0)
    )
    _add_wear_parm(
        hou.FloatParmTemplate("wear_contrast", "Wear Contrast", 1, default_value=(1.0,), min=0.0, max=3.0)
    )
    _add_wear_parm(
        hou.FloatParmTemplate("wear_hue", "Wear Hue Shift (Deg)", 1, default_value=(0.0,), min=-180.0, max=180.0)
    )
    _add_wear_parm(
        hou.FloatParmTemplate(
            "wear_tint",
            "Wear Color Tint",
            3,
            default_value=(1.0, 1.0, 1.0),
            look=hou.parmLook.ColorSquare,
            naming_scheme=hou.parmNamingScheme.RGBA,
        )
    )
    _add_wear_parm(
        hou.FloatParmTemplate(
            "wear_fallback_color",
            "Fallback Color (No Base Color)",
            3,
            default_value=(0.35, 0.35, 0.35),
            look=hou.parmLook.ColorSquare,
            naming_scheme=hou.parmNamingScheme.RGBA,
        )
    )

    _add_wear_parm(hou.SeparatorParmTemplate("sep_wear_metal"))
    _add_wear_parm(
        hou.MenuParmTemplate(
            "wear_metalness_mode",
            "Metalness Adjust Mode",
            menu_items=("0", "1"),
            menu_labels=("Offset Base Metalness", "Override Metalness"),
            default_value=0,
        )
    )
    _add_wear_parm(
        hou.FloatParmTemplate("wear_metalness_offset", "Metalness Offset", 1, default_value=(0.5,), min=-1.0, max=1.0),
        hide_expr="{ wear_mode != 0 } { wear_metalness_mode != 0 }",
    )
    _add_wear_parm(
        hou.FloatParmTemplate("wear_metalness", "Wear Metalness Override", 1, default_value=(0.85,), min=0.0, max=1.0),
        hide_expr="{ wear_mode != 0 } { wear_metalness_mode != 1 }",
    )

    _add_wear_parm(hou.SeparatorParmTemplate("sep_wear_rough"))
    _add_wear_parm(
        hou.MenuParmTemplate(
            "wear_roughness_mode",
            "Roughness Adjust Mode",
            menu_items=("0", "1"),
            menu_labels=("Offset Base Roughness", "Override Roughness"),
            default_value=0,
        )
    )
    _add_wear_parm(
        hou.FloatParmTemplate("wear_roughness_offset", "Roughness Offset", 1, default_value=(-0.15,), min=-1.0, max=1.0),
        hide_expr="{ wear_mode != 0 } { wear_roughness_mode != 0 }",
    )
    _add_wear_parm(
        hou.FloatParmTemplate("wear_roughness", "Wear Roughness Override", 1, default_value=(0.35,), min=0.0, max=1.0),
        hide_expr="{ wear_mode != 0 } { wear_roughness_mode != 1 }",
    )

    _add_wear_parm(hou.SeparatorParmTemplate("sep_wear_other"))
    _add_wear_parm(
        hou.FloatParmTemplate("wear_specular", "Wear Specular Weight", 1, default_value=(1.0,), min=0.0, max=1.0)
    )
    _add_wear_parm(
        hou.ToggleParmTemplate("wear_inherit_normal", "Inherit Base Normal Map", default_value=True)
    )
    _add_wear_parm(
        hou.FloatParmTemplate("wear_edge_bump", "Chipped Edge Bump Relief", 1, default_value=(0.0,), min=0.0, max=1.0)
    )
    _add_wear_parm(hou.SeparatorParmTemplate("sep_wear_pv"))
    _add_wear_parm(
        hou.ToggleParmTemplate("wear_use_color_primvar", "Multiply Vertex Color (displayColor)", default_value=False)
    )
    _add_wear_parm(
        hou.StringParmTemplate("wear_color_primvar_name", "Color Primvar Name", 1, default_value=("displayColor",)),
        hide_expr="{ wear_mode != 0 } { wear_use_color_primvar == 0 }",
    )

    # Simple Diffuse (Toon / Outline) controls
    _add_wear_parm(hou.SeparatorParmTemplate("sep_diffuse"), hide_expr="{ wear_mode != 1 }")
    _add_wear_parm(
        hou.FloatParmTemplate(
            "diffuse_color",
            "Diffuse / Outline Color",
            3,
            default_value=(0.04, 0.04, 0.04),
            look=hou.parmLook.ColorSquare,
            naming_scheme=hou.parmNamingScheme.RGBA,
        ),
        hide_expr="{ wear_mode != 1 }",
    )
    _add_wear_parm(
        hou.ToggleParmTemplate("diffuse_unlit", "Unlit Flat Shading (Toon Ink)", default_value=True),
        hide_expr="{ wear_mode != 1 }",
    )
    _add_wear_parm(
        hou.FloatParmTemplate("diffuse_roughness", "Diffuse Roughness (Oren-Nayar)", 1, default_value=(0.5,), min=0.0, max=1.0),
        hide_expr="{ wear_mode != 1 } { diffuse_unlit == 1 }",
    )
    ptg.append(tab_sub)

    # TAB 5: Height Blend Controls
    tab_height = hou.FolderParmTemplate("tab_height", "Height-Modulated Chipping")
    _ew_hb_cond = "{ blend_type == 0 }"
    _ew_hf = hou.StringParmTemplate(
        "height_texture_file",
        "Base Height Texture",
        1,
        default_value=("",),
        string_type=hou.stringParmType.FileReference,
    )
    _ew_hf.setConditional(hou.parmCondType.HideWhen, _ew_hb_cond)
    tab_height.addParmTemplate(_ew_hf)
    _ew_ht = hou.FloatParmTemplate("height_uv_tiling", "Height UV Tiling", 2, default_value=(1.0, 1.0))
    _ew_ht.setConditional(hou.parmCondType.HideWhen, _ew_hb_cond)
    tab_height.addParmTemplate(_ew_ht)
    _ew_hc = hou.FloatParmTemplate(
        "height_contrast", "Height Transition Contrast", 1, default_value=(0.15,), min=0.01, max=1.0
    )
    _ew_hc.setConditional(hou.parmCondType.HideWhen, _ew_hb_cond)
    tab_height.addParmTemplate(_ew_hc)
    ptg.append(tab_height)

    subnet.setParmTemplateGroup(ptg)

    # ------------------------------------------------------------------
    # INPUT & OUTPUT CONNECTORS (SHADER1 & DISP1 ONLY)
    # ------------------------------------------------------------------
    # In 0: shader1 (surface) - MANDATORY Primary Input
    c_s1 = subnet.createNode("subnetconnector", "in_shader1")
    c_s1.parm("connectorkind").set("input")
    c_s1.parm("parmname").set("shader1")
    c_s1.parm("parmlabel").set("Base Shader (Surface)")
    c_s1.parm("parmtype").set("surface")

    # In 1: disp1 (displacement) - Optional
    c_d1 = subnet.createNode("subnetconnector", "in_disp1")
    c_d1.parm("connectorkind").set("input")
    c_d1.parm("parmname").set("disp1")
    c_d1.parm("parmlabel").set("Base Displacement")
    c_d1.parm("parmtype").set("displacement")

    # ------------------------------------------------------------------
    # KARMA CURVATURE & EDGE DETECTION
    # ------------------------------------------------------------------
    geom_norm = subnet.createNode("mtlxnormal", "geom_normal")
    geom_norm.parm("space").set("world")

    kma_curv = subnet.createNode("kma_curvature", "kma_curvature")
    kma_curv.setInput(0, geom_norm, 0)
    kma_curv.parm("samples").setExpression('ch("../curv_samples")')
    kma_curv.parm("maxdistance").setExpression('ch("../wear_radius")')
    kma_curv.parm("convexscale").setExpression('ch("../wear_scale")')
    kma_curv.parm("convexbias").setExpression('ch("../wear_bias")')
    kma_curv.parm("concavescale").setExpression('ch("../wear_scale")')
    kma_curv.parm("concavebias").setExpression('ch("../wear_bias")')

    # Constants for normalization: 0.5 center and 2.0 multiplier
    const_half = subnet.createNode("mtlxconstant", "const_half")
    const_half.parm("value").set(0.5)

    const_two = subnet.createNode("mtlxconstant", "const_two")
    const_two.parm("value").set(2.0)

    # 1. Convex normalization: max(0, (convex - 0.5) * 2.0) -> 0.0 on flat geometry
    sub_half_conv = subnet.createNode("mtlxsubtract", "sub_half_conv")
    sub_half_conv.setInput(0, kma_curv, 1)  # output 1: Convex
    sub_half_conv.setInput(1, const_half, 0)

    mult_two_conv = subnet.createNode("mtlxmultiply", "mult_two_conv")
    mult_two_conv.setInput(0, sub_half_conv, 0)
    mult_two_conv.setInput(1, const_two, 0)

    curv_convex_norm = subnet.createNode("mtlxclamp", "curv_convex_norm")
    curv_convex_norm.setInput(0, mult_two_conv, 0)
    curv_convex_norm.parm("low").set(0.0)
    curv_convex_norm.parm("high").set(1.0)

    # 2. Concave normalization: max(0, (0.5 - concave) * 2.0) -> 0.0 on flat geometry
    sub_half_conc = subnet.createNode("mtlxsubtract", "sub_half_conc")
    sub_half_conc.setInput(0, const_half, 0)
    sub_half_conc.setInput(1, kma_curv, 2)  # output 2: Concave

    mult_two_conc = subnet.createNode("mtlxmultiply", "mult_two_conc")
    mult_two_conc.setInput(0, sub_half_conc, 0)
    mult_two_conc.setInput(1, const_two, 0)

    curv_concave_norm = subnet.createNode("mtlxclamp", "curv_concave_norm")
    curv_concave_norm.setInput(0, mult_two_conc, 0)
    curv_concave_norm.parm("low").set(0.0)
    curv_concave_norm.parm("high").set(1.0)

    # 3. Combined curvature normalization: abs((curvature - 0.5) * 2.0) -> 0.0 on flat geometry
    sub_half_comb = subnet.createNode("mtlxsubtract", "sub_half_comb")
    sub_half_comb.setInput(0, kma_curv, 0)  # output 0: Signed Curvature
    sub_half_comb.setInput(1, const_half, 0)

    mult_two_comb = subnet.createNode("mtlxmultiply", "mult_two_comb")
    mult_two_comb.setInput(0, sub_half_comb, 0)
    mult_two_comb.setInput(1, const_two, 0)

    abs_comb = subnet.createNode("mtlxabsval", "abs_comb")
    abs_comb.setInput(0, mult_two_comb, 0)

    curv_comb_norm = subnet.createNode("mtlxclamp", "curv_comb_norm")
    curv_comb_norm.setInput(0, abs_comb, 0)
    curv_comb_norm.parm("low").set(0.0)
    curv_comb_norm.parm("high").set(1.0)

    # Switch Curvature Output: Convex (0), Concave (1), Combined (2)
    sw_curv_kma = subnet.createNode("mtlxswitch", "sw_curv_mode")
    sw_curv_kma.setInput(0, curv_convex_norm, 0)  # 0: Convex Edges
    sw_curv_kma.setInput(1, curv_concave_norm, 0)  # 1: Concave Crevices
    sw_curv_kma.setInput(2, curv_comb_norm, 0)     # 2: Combined Curvature
    sw_curv_kma.parm("which").setExpression('ch("../curvature_mode")')

    # Helper to normalize a 0.5-centered scalar curvature attribute into convex/concave/combined
    def _ew_norm_scalar_curv(tag, src_node, src_out):
        sub_c = subnet.createNode("mtlxsubtract", f"{tag}_sub_conv")
        sub_c.setInput(0, src_node, src_out)
        sub_c.setInput(1, const_half, 0)
        mul_c = subnet.createNode("mtlxmultiply", f"{tag}_mul_conv")
        mul_c.setInput(0, sub_c, 0)
        mul_c.setInput(1, const_two, 0)
        clp_c = subnet.createNode("mtlxclamp", f"{tag}_conv_norm")
        clp_c.setInput(0, mul_c, 0)
        clp_c.parm("low").set(0.0)
        clp_c.parm("high").set(1.0)

        sub_v = subnet.createNode("mtlxsubtract", f"{tag}_sub_conc")
        sub_v.setInput(0, const_half, 0)
        sub_v.setInput(1, src_node, src_out)
        mul_v = subnet.createNode("mtlxmultiply", f"{tag}_mul_conc")
        mul_v.setInput(0, sub_v, 0)
        mul_v.setInput(1, const_two, 0)
        clp_v = subnet.createNode("mtlxclamp", f"{tag}_conc_norm")
        clp_v.setInput(0, mul_v, 0)
        clp_v.parm("low").set(0.0)
        clp_v.parm("high").set(1.0)

        abs_c = subnet.createNode("mtlxabsval", f"{tag}_abs_comb")
        abs_c.setInput(0, mul_c, 0)
        clp_a = subnet.createNode("mtlxclamp", f"{tag}_comb_norm")
        clp_a.setInput(0, abs_c, 0)
        clp_a.parm("low").set(0.0)
        clp_a.parm("high").set(1.0)

        sw = subnet.createNode("mtlxswitch", f"{tag}_curv_sw")
        sw.setInput(0, clp_c, 0)
        sw.setInput(1, clp_v, 0)
        sw.setInput(2, clp_a, 0)
        sw.parm("which").setExpression('ch("../curvature_mode")')
        return [sub_c, mul_c, clp_c, sub_v, mul_v, clp_v, abs_c, clp_a, sw], sw

    # Curvature Source 1: SP_Paint mask_rgb.b
    ew_sp_mask = subnet.createNode("mtlxgeompropvalue", "sp_mask_rgb")
    ew_sp_mask.parm("signature").set("vector3")
    ew_sp_mask.parm("geomprop").set("mask_rgb")
    ew_sp_mask.parm("default_vector3x").set(0.5)
    ew_sp_mask.parm("default_vector3y").set(1.0)
    ew_sp_mask.parm("default_vector3z").set(0.5)

    ew_sp_sep = subnet.createNode("mtlxseparate3v", "sp_mask_rgb_sep")
    ew_sp_sep.setInput(0, ew_sp_mask, 0)
    ew_sp_nodes, ew_sp_curv_sw = _ew_norm_scalar_curv("sp", ew_sp_sep, 2)

    # Curvature Source 2: Explicit Primvar Attribute
    ew_pv_curv = subnet.createNode("mtlxgeompropvalue", "curv_primvar")
    ew_pv_curv.parm("geomprop").setExpression('chs("../curv_primvar_name")')
    ew_pv_curv.parm("default").set(0.5)
    ew_pv_nodes, ew_pv_curv_sw = _ew_norm_scalar_curv("pv", ew_pv_curv, 0)

    # Curvature Source 3: Combined (Raytraced + Primvar)
    ew_curv_comb = subnet.createNode("mtlxmax", "curv_source_combined")
    ew_curv_comb.setInput(0, sw_curv_kma, 0)
    ew_curv_comb.setInput(1, ew_pv_curv_sw, 0)

    sw_curv_mode = subnet.createNode("mtlxswitch", "sw_curv_source")
    sw_curv_mode.setInput(0, sw_curv_kma, 0)     # 0: Karma Raytraced
    sw_curv_mode.setInput(1, ew_sp_curv_sw, 0)   # 1: SP_Paint mask_rgb.b
    sw_curv_mode.setInput(2, ew_pv_curv_sw, 0)   # 2: Primvar Attribute
    sw_curv_mode.setInput(3, ew_curv_comb, 0)    # 3: Combined (Raytraced + Primvar)
    sw_curv_mode.parm("which").setExpression('ch("../curvature_source")')

    # Directional Bias (from EdgeDamage HDA)
    dir_bias_const = subnet.createNode("mtlxconstant", "dir_bias_vec_const")
    dir_bias_const.parm("signature").set("vector3")
    dir_bias_const.parm("value_vector3x").setExpression('ch("../dir_bias_vecx")')
    dir_bias_const.parm("value_vector3y").setExpression('ch("../dir_bias_vecy")')
    dir_bias_const.parm("value_vector3z").setExpression('ch("../dir_bias_vecz")')

    dir_bias_norm = subnet.createNode("mtlxnormalize", "dir_bias_vec_norm")
    dir_bias_norm.setInput(0, dir_bias_const, 0)

    dir_bias_dot = subnet.createNode("mtlxdotproduct", "dir_bias_dot")
    dir_bias_dot.parm("signature").set("vector3")
    dir_bias_dot.setInput(0, geom_norm, 0)
    dir_bias_dot.setInput(1, dir_bias_norm, 0)

    dir_bias_ss = subnet.createNode("mtlxsmoothstep", "dir_bias_smoothstep")
    dir_bias_ss.setInput(0, dir_bias_dot, 0)
    dir_bias_ss.parm("low").setExpression('cos(ch("../dir_bias_angle")) - 0.2')
    dir_bias_ss.parm("high").setExpression('cos(ch("../dir_bias_angle")) + 0.2')

    const_one = subnet.createNode("mtlxconstant", "const_one")
    const_one.parm("value").set(1.0)

    dir_bias_mix = subnet.createNode("mtlxmix", "dir_bias_mix")
    dir_bias_mix.setInput(0, dir_bias_ss, 0)  # fg (strength=1)
    dir_bias_mix.setInput(1, const_one, 0)    # bg (strength=0)
    dir_bias_mix.parm("mix").setExpression('ch("../dir_bias_strength")')

    dir_bias_mult = subnet.createNode("mtlxmultiply", "dir_bias_mult")
    dir_bias_mult.setInput(0, sw_curv_mode, 0)
    dir_bias_mult.setInput(1, dir_bias_mix, 0)

    sw_dir_bias = subnet.createNode("mtlxswitch", "sw_dir_bias")
    sw_dir_bias.setInput(0, sw_curv_mode, 0)
    sw_dir_bias.setInput(1, dir_bias_mult, 0)
    sw_dir_bias.parm("which").setExpression('ch("../enable_dir_bias")')

    # Limiting Mask (External Port or Primvar Attribute)
    attrib_limit = subnet.createNode("mtlxgeompropvalue", "attrib_limit")
    attrib_limit.parm("geomprop").setExpression('chs("../limit_attrib_name")')
    attrib_limit.parm("default").set(1.0)

    mult_curv_attrib = subnet.createNode("mtlxmultiply", "mult_curv_attrib")
    mult_curv_attrib.setInput(0, sw_dir_bias, 0)
    mult_curv_attrib.setInput(1, attrib_limit, 0)

    sw_mask_limit = subnet.createNode("mtlxswitch", "sw_mask_limit")
    sw_mask_limit.setInput(0, sw_dir_bias, 0)
    sw_mask_limit.setInput(1, mult_curv_attrib, 0)
    sw_mask_limit.parm("which").setExpression('ch("../mask_limiting_mode")')

    # Wear Intensity & Invert
    mask_mult_node = subnet.createNode("mtlxmultiply", "mask_intensity")
    mask_mult_node.setInput(0, sw_mask_limit, 0)
    mask_mult_node.parm("in2").setExpression('ch("../wear_intensity")')

    sub_invert = subnet.createNode("mtlxsubtract", "sub_invert")
    sub_invert.setInput(0, const_one, 0)
    sub_invert.setInput(1, mask_mult_node, 0)

    mix_invert = subnet.createNode("mtlxmix", "mix_invert")
    mix_invert.setInput(0, sub_invert, 0)
    mix_invert.setInput(1, mask_mult_node, 0)
    mix_invert.parm("mix").setExpression('ch("../invert_mask")')

    # ------------------------------------------------------------------
    # DUAL NOISE BREAKUP (MACRO LOW + MICRO HIGH DETAIL) & REST SPACE
    # ------------------------------------------------------------------
    pos_world = subnet.createNode("mtlxposition", "pos_world")
    pos_world.parm("space").set("world")

    pos_obj_fb = subnet.createNode("mtlxposition", "pos_obj_fallback")
    pos_obj_fb.parm("space").set("object")

    pos_rest = subnet.createNode("mtlxgeompropvalue", "pos_rest")
    pos_rest.parm("signature").set("vector3")
    pos_rest.parm("geomprop").set("rest")
    pos_rest.setInput(1, pos_obj_fb, 0)

    pos_node = subnet.createNode("mtlxswitch", "pos_breakup")
    pos_node.parm("signature").set("vector3I")
    pos_node.setInput(0, pos_world, 0)
    pos_node.setInput(1, pos_rest, 0)
    pos_node.parm("which").setExpression('ch("../noise_space")')

    # Low Freq (Macro Peeling)
    scale_pos_low = subnet.createNode("mtlxmultiply", "scale_pos_low")
    scale_pos_low.parm("signature").set("vector3FA")
    scale_pos_low.setInput(0, pos_node, 0)
    scale_pos_low.parm("in2").setExpression('ch("../noise_low_freq")')

    noise_low = subnet.createNode("mtlxnoise3d", "noise_low")
    noise_low.setInput(2, scale_pos_low, 0)

    noise_low_center = subnet.createNode("mtlxsubtract", "noise_low_center")
    noise_low_center.setInput(0, noise_low, 0)
    noise_low_center.setInput(1, const_half, 0)

    noise_low_scaled = subnet.createNode("mtlxmultiply", "noise_low_scaled")
    noise_low_scaled.setInput(0, noise_low_center, 0)
    noise_low_scaled.parm("in2").setExpression('ch("../noise_low_amount")')

    # High Freq (Micro Chipping)
    scale_pos_high = subnet.createNode("mtlxmultiply", "scale_pos_high")
    scale_pos_high.parm("signature").set("vector3FA")
    scale_pos_high.setInput(0, pos_node, 0)
    scale_pos_high.parm("in2").setExpression('ch("../noise_high_freq")')

    noise_high = subnet.createNode("mtlxnoise3d", "noise_high")
    noise_high.setInput(2, scale_pos_high, 0)

    noise_high_center = subnet.createNode("mtlxsubtract", "noise_high_center")
    noise_high_center.setInput(0, noise_high, 0)
    noise_high_center.setInput(1, const_half, 0)

    noise_high_scaled = subnet.createNode("mtlxmultiply", "noise_high_scaled")
    noise_high_scaled.setInput(0, noise_high_center, 0)
    noise_high_scaled.parm("in2").setExpression('ch("../noise_high_amount")')

    # Combine Dual Noises: Low + High
    noise_combined = subnet.createNode("mtlxadd", "noise_combined")
    noise_combined.setInput(0, noise_low_scaled, 0)
    noise_combined.setInput(1, noise_high_scaled, 0)

    # Noise factor: 1.0 + noise_combined (modulates curvature without leaking onto flat surfaces)
    noise_factor = subnet.createNode("mtlxadd", "noise_factor")
    noise_factor.setInput(0, const_one, 0)
    noise_factor.setInput(1, noise_combined, 0)

    mask_noisy = subnet.createNode("mtlxmultiply", "mask_plus_noise")
    mask_noisy.setInput(0, mix_invert, 0)
    mask_noisy.setInput(1, noise_factor, 0)

    mix_noise_toggle = subnet.createNode("mtlxmix", "mix_noise_toggle")
    mix_noise_toggle.setInput(0, mask_noisy, 0)
    mix_noise_toggle.setInput(1, mix_invert, 0)
    mix_noise_toggle.parm("mix").setExpression('ch("../noise_enable")')

    # ------------------------------------------------------------------
    # EDGE CONTROL & CLAMPING
    # ------------------------------------------------------------------
    edge_ss = subnet.createNode("mtlxsmoothstep", "edge_smoothstep")
    edge_ss.setInput(0, mix_noise_toggle, 0)
    edge_ss.parm("low").setExpression(
        'max(0.001, ch("../edge_bias") - ch("../edge_softness")*0.5)'
    )
    edge_ss.parm("high").setExpression(
        'ch("../edge_bias") + ch("../edge_softness")*0.5'
    )

    mask_smooth = subnet.createNode("mtlxclamp", "mask_smooth_clamped")
    mask_smooth.setInput(0, edge_ss, 0)
    mask_smooth.parm("low").set(0.0)
    mask_smooth.parm("high").set(1.0)

    # ------------------------------------------------------------------
    # HEIGHT BLEND LOGIC (CHIPPING)
    # ------------------------------------------------------------------
    tc_node = subnet.createNode("mtlxtexcoord", "mask_uv")
    tc_node.parm("signature").set("vector2")

    ht_tile = subnet.createNode("mtlxmultiply", "ht_tile")
    ht_tile.parm("signature").set("vector2")
    ht_tile.setInput(0, tc_node, 0)
    ht_tile.parm("in2_vector2x").setExpression('ch("../height_uv_tilingx")')
    ht_tile.parm("in2_vector2y").setExpression('ch("../height_uv_tilingy")')

    ht_img = subnet.createNode("mtlximage", "height_texture")
    ht_img.parm("signature").set("default")
    ht_img.parm("file").setExpression('chs("../height_texture_file")')
    ht_img.setInput(3, ht_tile, 0)

    ht_add = subnet.createNode("mtlxadd", "ht_add")
    ht_add.setInput(0, mask_smooth, 0)
    ht_add.setInput(1, ht_img, 0)

    ht_target = subnet.createNode("mtlxsubtract", "ht_target")
    ht_target.setInput(0, ht_add, 0)
    ht_target.setInput(1, const_half, 0)

    ht_ss = subnet.createNode("mtlxsmoothstep", "ht_smoothstep")
    ht_ss.setInput(0, ht_target, 0)
    ht_ss.parm("low").setExpression('0.5 - ch("../height_contrast")*0.5')
    ht_ss.parm("high").setExpression('0.5 + ch("../height_contrast")*0.5')

    mask_height_clamped = subnet.createNode("mtlxclamp", "mask_height_clamped")
    mask_height_clamped.setInput(0, ht_ss, 0)
    mask_height_clamped.parm("low").set(0.0)
    mask_height_clamped.parm("high").set(1.0)

    mix_blend_type = subnet.createNode("mtlxmix", "mix_blend_type")
    mix_blend_type.setInput(0, mask_height_clamped, 0)
    mix_blend_type.setInput(1, mask_smooth, 0)
    mix_blend_type.parm("mix").setExpression('ch("../blend_type")')

    final_mask = mix_blend_type

    # ------------------------------------------------------------------
    # WEAR LAYER: ADJUSTED MAIN SHADER (UNIFIED) & SIMPLE DIFFUSE (TOON)
    # ------------------------------------------------------------------
    # Sample UV / Texture / Constant parameters from Base Shader input (shader1)
    wear_uv_coord = subnet.createNode("mtlxtexcoord", "wear_uv_coord")
    wear_uv_coord.parm("signature").set("vector2")

    wear_place2d = subnet.createNode("mtlxplace2d", "wear_place2d")
    wear_place2d.setInput(0, wear_uv_coord, 0)

    def _uv_expr(uv_parm, default_val):
        return _edgewear_expr(
            f"""
    if s is None:
        return {default_val}
    if s.parm("basecolor_texture") is not None:
        return s.evalParm({uv_parm!r}) if s.parm({uv_parm!r}) else {default_val}
    img = _find_port_img(s, "base_color")
    if img is not None:
        for c in img.inputConnections():
            if c.inputName() == "texcoord":
                tc = c.inputNode()
                if tc is not None and tc.parm({uv_parm!r}):
                    return tc.evalParm({uv_parm!r})
    return {default_val}
"""
        )

    wear_place2d.parm("scalex").setExpression(_uv_expr("scalex", 1.0), hou.exprLanguage.Python)
    wear_place2d.parm("scaley").setExpression(_uv_expr("scaley", 1.0), hou.exprLanguage.Python)
    wear_place2d.parm("offsetx").setExpression(_uv_expr("offsetx", 0.0), hou.exprLanguage.Python)
    wear_place2d.parm("offsety").setExpression(_uv_expr("offsety", 0.0), hou.exprLanguage.Python)
    wear_place2d.parm("rotate").setExpression(_uv_expr("rotate", 0.0), hou.exprLanguage.Python)

    def _tex_expr(tex_parm, toggle_parm, port_name):
        return _edgewear_expr(
            f"""
    if s is None:
        return ""
    if s.parm("basecolor_texture") is not None:
        if s.parm({tex_parm!r}):
            use_it = True if not s.parm({toggle_parm!r}) else bool(s.evalParm({toggle_parm!r}))
            return s.evalParm({tex_parm!r}) if use_it else ""
        return ""
    img = _find_port_img(s, {port_name!r})
    if img is not None and img.parm("file"):
        return img.evalParm("file")
    return ""
"""
        )

    # 1) Base Color (sampled from shader1 or fallback, then ColorCorrect + Tint)
    wear_bc_tex = subnet.createNode("mtlximage", "wear_basecolor_tex")
    wear_bc_tex.parm("signature").set("color3")
    wear_bc_tex.setInput(3, wear_place2d, 0)
    wear_bc_tex.parm("file").setExpression(
        _tex_expr("basecolor_texture", "use_basecolor_texture", "base_color"),
        hou.exprLanguage.Python,
    )

    wear_bc_const = subnet.createNode("mtlxconstant", "wear_basecolor_const")
    wear_bc_const.parm("signature").set("color3")
    for ch_idx, ch_suffix in enumerate(("r", "g", "b")):
        wear_bc_const.parm(f"value_color3{ch_suffix}").setExpression(
            _edgewear_expr(
                f"""
    fb = me.evalParm("wear_fallback_color{ch_suffix}")
    if s is None:
        return fb
    for tname in ("base_color", "basecolor"):
        pt = s.parmTuple(tname)
        if pt is not None and len(pt) > {ch_idx}:
            return pt.eval()[{ch_idx}]
    return fb
"""
            ),
            hou.exprLanguage.Python,
        )

    sw_wear_bc_src = subnet.createNode("mtlxswitch", "sw_wear_basecolor_src")
    sw_wear_bc_src.parm("signature").set("color3")
    sw_wear_bc_src.setInput(0, wear_bc_const, 0)
    sw_wear_bc_src.setInput(1, wear_bc_tex, 0)
    sw_wear_bc_src.parm("which").setExpression(
        '1 if hou.node("../wear_basecolor_tex").evalParm("file") else 0',
        hou.exprLanguage.Python,
    )

    wear_bc_pv = subnet.createNode("mtlxgeompropvalue", "wear_color_primvar")
    wear_bc_pv.parm("signature").set("color3")
    wear_bc_pv.parm("geomprop").setExpression('chs("../wear_color_primvar_name")')
    wear_bc_pv.parm("default_color3r").set(1.0)
    wear_bc_pv.parm("default_color3g").set(1.0)
    wear_bc_pv.parm("default_color3b").set(1.0)

    wear_bc_pv_mult = subnet.createNode("mtlxmultiply", "wear_color_primvar_mult")
    wear_bc_pv_mult.parm("signature").set("color3")
    wear_bc_pv_mult.setInput(0, sw_wear_bc_src, 0)
    wear_bc_pv_mult.setInput(1, wear_bc_pv, 0)

    sw_wear_bc_pv = subnet.createNode("mtlxswitch", "sw_wear_color_primvar")
    sw_wear_bc_pv.parm("signature").set("color3I")
    sw_wear_bc_pv.setInput(0, sw_wear_bc_src, 0)
    sw_wear_bc_pv.setInput(1, wear_bc_pv_mult, 0)
    sw_wear_bc_pv.parm("which").setExpression('ch("../wear_use_color_primvar")')

    wear_color_cc = subnet.createNode("mtlxcolorcorrect", "wear_color_cc")
    wear_color_cc.setInput(0, sw_wear_bc_pv, 0)
    wear_color_cc.parm("hue").setExpression('ch("../wear_hue") / 360.0')
    wear_color_cc.parm("saturation").setExpression('ch("../wear_saturation")')
    wear_color_cc.parm("gain").setExpression('ch("../wear_brightness")')
    wear_color_cc.parm("contrast").setExpression('ch("../wear_contrast")')

    wear_color_tint = subnet.createNode("mtlxmultiply", "wear_color_tint")
    wear_color_tint.parm("signature").set("color3")
    wear_color_tint.setInput(0, wear_color_cc, 0)
    wear_color_tint.parm("in2_color3r").setExpression('ch("../wear_tintr")')
    wear_color_tint.parm("in2_color3g").setExpression('ch("../wear_tintg")')
    wear_color_tint.parm("in2_color3b").setExpression('ch("../wear_tintb")')

    # 2) Roughness (sampled from shader1 + Offset or Override)
    wear_rough_tex = subnet.createNode("mtlximage", "wear_rough_tex")
    wear_rough_tex.parm("signature").set("default")
    wear_rough_tex.setInput(3, wear_place2d, 0)
    wear_rough_tex.parm("file").setExpression(
        _tex_expr("roughness_texture", "use_roughness_texture", "specular_roughness"),
        hou.exprLanguage.Python,
    )

    wear_rough_scale = subnet.createNode("mtlxmultiply", "wear_rough_scale")
    wear_rough_scale.setInput(0, wear_rough_tex, 0)
    wear_rough_scale.parm("in2").setExpression(
        _edgewear_expr('return s.evalParm("roughness_scale") if (s and s.parm("roughness_scale")) else 1.0'),
        hou.exprLanguage.Python,
    )

    wear_rough_const = subnet.createNode("mtlxconstant", "wear_rough_const")
    wear_rough_const.parm("value").setExpression(
        _edgewear_expr('return s.evalParm("specular_roughness") if (s and s.parm("specular_roughness")) else 0.5'),
        hou.exprLanguage.Python,
    )

    sw_wear_rough_src = subnet.createNode("mtlxswitch", "sw_wear_rough_src")
    sw_wear_rough_src.setInput(0, wear_rough_const, 0)
    sw_wear_rough_src.setInput(1, wear_rough_scale, 0)
    sw_wear_rough_src.parm("which").setExpression(
        '1 if hou.node("../wear_rough_tex").evalParm("file") else 0',
        hou.exprLanguage.Python,
    )

    wear_rough_offset_add = subnet.createNode("mtlxadd", "wear_rough_offset_add")
    wear_rough_offset_add.setInput(0, sw_wear_rough_src, 0)
    wear_rough_offset_add.parm("in2").setExpression('ch("../wear_roughness_offset")')

    wear_rough_offset_clamp = subnet.createNode("mtlxclamp", "wear_rough_offset_clamp")
    wear_rough_offset_clamp.setInput(0, wear_rough_offset_add, 0)
    wear_rough_offset_clamp.parm("low").set(0.0)
    wear_rough_offset_clamp.parm("high").set(1.0)

    wear_rough_override = subnet.createNode("mtlxconstant", "wear_rough_override")
    wear_rough_override.parm("value").setExpression('ch("../wear_roughness")')

    sw_wear_rough_mode = subnet.createNode("mtlxswitch", "sw_wear_rough_mode")
    sw_wear_rough_mode.setInput(0, wear_rough_offset_clamp, 0)
    sw_wear_rough_mode.setInput(1, wear_rough_override, 0)
    sw_wear_rough_mode.parm("which").setExpression('ch("../wear_roughness_mode")')

    # 3) Metalness (sampled from shader1 + Offset or Override)
    wear_metal_tex = subnet.createNode("mtlximage", "wear_metal_tex")
    wear_metal_tex.parm("signature").set("default")
    wear_metal_tex.setInput(3, wear_place2d, 0)
    wear_metal_tex.parm("file").setExpression(
        _tex_expr("metalness_texture", "use_metalness_texture", "base_metalness"),
        hou.exprLanguage.Python,
    )

    wear_metal_scale = subnet.createNode("mtlxmultiply", "wear_metal_scale")
    wear_metal_scale.setInput(0, wear_metal_tex, 0)
    wear_metal_scale.parm("in2").setExpression(
        _edgewear_expr('return s.evalParm("metalness_scale") if (s and s.parm("metalness_scale")) else 1.0'),
        hou.exprLanguage.Python,
    )

    wear_metal_const = subnet.createNode("mtlxconstant", "wear_metal_const")
    wear_metal_const.parm("value").setExpression(
        _edgewear_expr('return s.evalParm("base_metalness") if (s and s.parm("base_metalness")) else 0.0'),
        hou.exprLanguage.Python,
    )

    sw_wear_metal_src = subnet.createNode("mtlxswitch", "sw_wear_metal_src")
    sw_wear_metal_src.setInput(0, wear_metal_const, 0)
    sw_wear_metal_src.setInput(1, wear_metal_scale, 0)
    sw_wear_metal_src.parm("which").setExpression(
        '1 if hou.node("../wear_metal_tex").evalParm("file") else 0',
        hou.exprLanguage.Python,
    )

    wear_metal_offset_add = subnet.createNode("mtlxadd", "wear_metal_offset_add")
    wear_metal_offset_add.setInput(0, sw_wear_metal_src, 0)
    wear_metal_offset_add.parm("in2").setExpression('ch("../wear_metalness_offset")')

    wear_metal_offset_clamp = subnet.createNode("mtlxclamp", "wear_metal_offset_clamp")
    wear_metal_offset_clamp.setInput(0, wear_metal_offset_add, 0)
    wear_metal_offset_clamp.parm("low").set(0.0)
    wear_metal_offset_clamp.parm("high").set(1.0)

    wear_metal_override = subnet.createNode("mtlxconstant", "wear_metal_override")
    wear_metal_override.parm("value").setExpression('ch("../wear_metalness")')

    sw_wear_metal_mode = subnet.createNode("mtlxswitch", "sw_wear_metal_mode")
    sw_wear_metal_mode.setInput(0, wear_metal_offset_clamp, 0)
    sw_wear_metal_mode.setInput(1, wear_metal_override, 0)
    sw_wear_metal_mode.parm("which").setExpression('ch("../wear_metalness_mode")')

    # 4) Inherited Normal Map (optional)
    wear_norm_tex = subnet.createNode("mtlximage", "wear_norm_tex")
    wear_norm_tex.parm("signature").set("vector3")
    wear_norm_tex.setInput(3, wear_place2d, 0)
    wear_norm_tex.parm("file").setExpression(
        _tex_expr("normal_texture", "use_normal_texture", "geometry_normal"),
        hou.exprLanguage.Python,
    )

    wear_norm_map = subnet.createNode("mtlxnormalmap", "wear_norm_map")
    wear_norm_map.setInput(0, wear_norm_tex, 0)
    wear_norm_map.setInput(2, geom_norm, 0)
    wear_norm_map.parm("scale").setExpression(
        _edgewear_expr(
            """
    if s is None:
        return 1.0
    if s.parm("normal_scale"):
        return s.evalParm("normal_scale")
    for c in s.inputConnections():
        if c.inputName() == "geometry_normal":
            nm = c.inputNode()
            if nm is not None and nm.parm("scale"):
                return nm.evalParm("scale")
    return 1.0
"""
        ),
        hou.exprLanguage.Python,
    )

    sw_wear_norm_src = subnet.createNode("mtlxswitch", "sw_wear_norm_src")
    sw_wear_norm_src.parm("signature").set("vector3")
    sw_wear_norm_src.setInput(0, geom_norm, 0)
    sw_wear_norm_src.setInput(1, wear_norm_map, 0)
    sw_wear_norm_src.parm("which").setExpression(
        '1 if (hou.pwd().parent().evalParm("wear_inherit_normal") and hou.node("../wear_norm_tex").evalParm("file")) else 0',
        hou.exprLanguage.Python,
    )

    # Chipped Paint Edge Bump relief driven by final_mask
    wear_edge_bump = subnet.createNode("mtlxbump", "wear_edge_bump")
    wear_edge_bump.setInput(0, final_mask, 0)
    wear_edge_bump.parm("scale").setExpression('ch("../wear_edge_bump")')
    wear_edge_bump.setInput(2, sw_wear_norm_src, 0)

    # 5) OpenPBR Adjusted Main Shader (wear_substrate)
    wear_sub = subnet.createNode("mtlxopen_pbr_surface", "wear_substrate")
    wear_sub.setInput(wear_sub.inputIndex("base_color"), wear_color_tint, 0)
    wear_sub.setInput(wear_sub.inputIndex("base_metalness"), sw_wear_metal_mode, 0)
    wear_sub.setInput(wear_sub.inputIndex("specular_roughness"), sw_wear_rough_mode, 0)
    wear_sub.setInput(wear_sub.inputIndex("geometry_normal"), wear_edge_bump, 0)
    wear_sub.parm("specular_weight").setExpression('ch("../wear_specular")')

    # 6) Simple Diffuse / Toon Outline OpenPBR Surface (diffuse_wear)
    diffuse_wear = subnet.createNode("mtlxopen_pbr_surface", "diffuse_wear")
    diffuse_wear.parm("base_weight").setExpression('if(ch("../diffuse_unlit"), 0.0, 1.0)')
    diffuse_wear.parm("base_colorr").setExpression('ch("../diffuse_colorr")')
    diffuse_wear.parm("base_colorg").setExpression('ch("../diffuse_colorg")')
    diffuse_wear.parm("base_colorb").setExpression('ch("../diffuse_colorb")')
    diffuse_wear.parm("base_diffuse_roughness").setExpression('ch("../diffuse_roughness")')
    diffuse_wear.parm("base_metalness").set(0.0)
    diffuse_wear.parm("specular_weight").set(0.0)
    diffuse_wear.parm("emission_luminance").setExpression('if(ch("../diffuse_unlit"), 1.0, 0.0)')
    diffuse_wear.parm("emission_colorr").setExpression('ch("../diffuse_colorr")')
    diffuse_wear.parm("emission_colorg").setExpression('ch("../diffuse_colorg")')
    diffuse_wear.parm("emission_colorb").setExpression('ch("../diffuse_colorb")')

    # Switch between Adjusted Main Shader (0 -> bg) and Simple Diffuse (1 -> fg)
    mix_wear_layer = subnet.createNode("mtlxmix", "mix_wear_layer")
    mix_wear_layer.setInput(0, diffuse_wear, 0)  # fg = Simple Diffuse / Toon
    mix_wear_layer.setInput(1, wear_sub, 0)      # bg = Adjusted Main Shader
    mix_wear_layer.parm("mix").setExpression('ch("../wear_mode")')

    # ------------------------------------------------------------------
    # SURFACE & DISPLACEMENT MIXING WITH VIEW MODES
    # ------------------------------------------------------------------
    const_zero = subnet.createNode("mtlxconstant", "const_zero")
    const_zero.parm("value").set(0.0)

    sw_view_mask = subnet.createNode("mtlxswitch", "sw_view_mask")
    sw_view_mask.setInput(0, final_mask, 0)
    sw_view_mask.setInput(1, const_zero, 0)
    sw_view_mask.setInput(2, const_one, 0)
    sw_view_mask.setInput(3, final_mask, 0)
    sw_view_mask.parm("which").setExpression('ch("../view_mode")')

    mix_surface = subnet.createNode("mtlxmix", "mix_surface")
    mix_surface.setInput(0, mix_wear_layer, 0)
    mix_surface.setInput(1, c_s1, 0)
    mix_surface.setInput(2, sw_view_mask, 0)

    # OpenPBR-compatible unlit B&W mask preview (Karma XPU safe!)
    preview_mask_rgb = subnet.createNode("mtlxcombine3", "preview_mask_rgb")
    preview_mask_rgb.parm("signature").set("color3")
    preview_mask_rgb.setInput(0, final_mask, 0)
    preview_mask_rgb.setInput(1, final_mask, 0)
    preview_mask_rgb.setInput(2, final_mask, 0)

    preview_unlit = subnet.createNode("mtlxopen_pbr_surface", "preview_unlit")
    preview_unlit.parm("base_weight").set(0.0)
    preview_unlit.parm("specular_weight").set(0.0)
    preview_unlit.parm("emission_luminance").set(1.0)
    preview_unlit.setInput(preview_unlit.inputIndex("emission_color"), preview_mask_rgb, 0)

    mix_view_final = subnet.createNode("mtlxmix", "mix_view_final")
    mix_view_final.setInput(0, preview_unlit, 0)
    mix_view_final.setInput(1, mix_surface, 0)
    mix_view_final.parm("mix").setExpression(
        'if(ch("../view_mode") == 3, 1.0, 0.0)'
    )

    # ------------------------------------------------------------------
    # MATERIAL SUBNET OUTPUT NODE
    # ------------------------------------------------------------------
    out_node = subnet.node("suboutput1")
    if out_node is None:
        out_node = subnet.createNode("suboutput", "output")
    else:
        out_node.setName("output")
    out_node.parm("name1").set("surface")
    out_node.parm("name2").set("displacement")
    out_node.parm("name3").set("mask_out")
    out_node.setInput(0, mix_view_final, 0)
    out_node.setInput(1, c_d1, 0)
    out_node.setInput(2, final_mask, 0)

    # ------------------------------------------------------------------
    # COLOR-CODING & NETWORK BOXES
    # ------------------------------------------------------------------
    _organize_and_frame_edgewear_network(
        subnet=subnet,
        nodes={
            # Curvature & Normalization
            "geom_normal": geom_norm,
            "kma_curvature": kma_curv,
            "const_half": const_half,
            "const_two": const_two,
            "sub_half_conv": sub_half_conv,
            "mult_two_conv": mult_two_conv,
            "curv_convex_norm": curv_convex_norm,
            "sub_half_conc": sub_half_conc,
            "mult_two_conc": mult_two_conc,
            "curv_concave_norm": curv_concave_norm,
            "sub_half_comb": sub_half_comb,
            "mult_two_comb": mult_two_comb,
            "abs_comb": abs_comb,
            "curv_comb_norm": curv_comb_norm,
            "sw_curv_mode": sw_curv_kma,
            "sp_mask_rgb": ew_sp_mask,
            "sp_mask_rgb_sep": ew_sp_sep,
            "curv_primvar": ew_pv_curv,
            "curv_source_combined": ew_curv_comb,
            "sw_curv_source": sw_curv_mode,
            **{n.name(): n for n in ew_sp_nodes + ew_pv_nodes},
            # Directional Bias
            "dir_bias_vec_const": dir_bias_const,
            "dir_bias_vec_norm": dir_bias_norm,
            "dir_bias_dot": dir_bias_dot,
            "dir_bias_smoothstep": dir_bias_ss,
            "dir_bias_mix": dir_bias_mix,
            "dir_bias_mult": dir_bias_mult,
            "sw_dir_bias": sw_dir_bias,
            # Limiter & Mask
            "attrib_limit": attrib_limit,
            "mult_curv_attrib": mult_curv_attrib,
            "sw_mask_limit": sw_mask_limit,
            "mask_intensity": mask_mult_node,
            "const_one": const_one,
            "sub_invert": sub_invert,
            "mix_invert": mix_invert,
            # Dual Noise Breakup & Rest Space
            "pos_world": pos_world,
            "pos_obj_fallback": pos_obj_fb,
            "pos_rest": pos_rest,
            "pos_breakup": pos_node,
            "scale_pos_low": scale_pos_low,
            "noise_low": noise_low,
            "noise_low_center": noise_low_center,
            "noise_low_scaled": noise_low_scaled,
            "scale_pos_high": scale_pos_high,
            "noise_high": noise_high,
            "noise_high_center": noise_high_center,
            "noise_high_scaled": noise_high_scaled,
            "noise_combined": noise_combined,
            "noise_factor": noise_factor,
            "mask_plus_noise": mask_noisy,
            "mix_noise_toggle": mix_noise_toggle,
            # Edge
            "edge_smoothstep": edge_ss,
            "mask_smooth_clamped": mask_smooth,
            # Height
            "mask_uv": tc_node,
            "ht_tile": ht_tile,
            "height_texture": ht_img,
            "ht_add": ht_add,
            "ht_target": ht_target,
            "ht_ss": ht_ss,
            "mask_height_clamped": mask_height_clamped,
            "mix_blend_type": mix_blend_type,
            # Wear Sampler, Adjusted Shader, Diffuse & Mixing
            "in_shader1": c_s1,
            "in_disp1": c_d1,
            "wear_uv_coord": wear_uv_coord,
            "wear_place2d": wear_place2d,
            "wear_basecolor_tex": wear_bc_tex,
            "wear_basecolor_const": wear_bc_const,
            "sw_wear_basecolor_src": sw_wear_bc_src,
            "wear_color_primvar": wear_bc_pv,
            "wear_color_primvar_mult": wear_bc_pv_mult,
            "sw_wear_color_primvar": sw_wear_bc_pv,
            "wear_color_cc": wear_color_cc,
            "wear_color_tint": wear_color_tint,
            "wear_rough_tex": wear_rough_tex,
            "wear_rough_scale": wear_rough_scale,
            "wear_rough_const": wear_rough_const,
            "sw_wear_rough_src": sw_wear_rough_src,
            "wear_rough_offset_add": wear_rough_offset_add,
            "wear_rough_offset_clamp": wear_rough_offset_clamp,
            "wear_rough_override": wear_rough_override,
            "sw_wear_rough_mode": sw_wear_rough_mode,
            "wear_metal_tex": wear_metal_tex,
            "wear_metal_scale": wear_metal_scale,
            "wear_metal_const": wear_metal_const,
            "sw_wear_metal_src": sw_wear_metal_src,
            "wear_metal_offset_add": wear_metal_offset_add,
            "wear_metal_offset_clamp": wear_metal_offset_clamp,
            "wear_metal_override": wear_metal_override,
            "sw_wear_metal_mode": sw_wear_metal_mode,
            "wear_norm_tex": wear_norm_tex,
            "wear_norm_map": wear_norm_map,
            "sw_wear_norm_src": sw_wear_norm_src,
            "wear_edge_bump": wear_edge_bump,
            "wear_substrate": wear_sub,
            "diffuse_wear": diffuse_wear,
            "mix_wear_layer": mix_wear_layer,
            "const_zero": const_zero,
            "sw_view_mask": sw_view_mask,
            "mix_surface": mix_surface,
            "preview_mask_rgb": preview_mask_rgb,
            "preview_unlit": preview_unlit,
            "mix_view_final": mix_view_final,
            # Outputs
            "output": out_node,
        },
    )

    subnet.setMaterialFlag(True)
    return subnet


def _organize_and_frame_edgewear_network(subnet, nodes):
    """Colors nodes and arranges ShaderMixEdgeWear into styled network boxes."""
    col_input = hou.Color((0.25, 0.65, 0.8))
    col_output = hou.Color((0.2, 0.75, 0.45))
    col_generator = hou.Color((0.35, 0.65, 0.45))
    col_math = hou.Color((0.75, 0.55, 0.3))
    col_filter = hou.Color((0.3, 0.6, 0.85))
    col_mix = hou.Color((0.85, 0.6, 0.2))
    col_const = hou.Color((0.55, 0.55, 0.6))
    col_substrate = hou.Color((0.8, 0.45, 0.35))
    col_preview = hou.Color((0.95, 0.8, 0.25))

    color_map = {
        "in_shader1": col_input, "in_disp1": col_input,
        "output": col_output,
        "geom_normal": col_generator, "kma_curvature": col_filter, "attrib_limit": col_generator,
        "noise_low": col_generator, "noise_high": col_generator, "height_texture": col_generator,
        "wear_uv_coord": col_const, "wear_place2d": col_const,
        "wear_basecolor_tex": col_generator, "wear_basecolor_const": col_const,
        "wear_rough_tex": col_generator, "wear_rough_const": col_const, "wear_rough_override": col_const,
        "wear_metal_tex": col_generator, "wear_metal_const": col_const, "wear_metal_override": col_const,
        "wear_norm_tex": col_generator, "wear_norm_map": col_filter,
        "pos_breakup": col_const, "scale_pos_low": col_const, "scale_pos_high": col_const,
        "const_one": col_const, "const_half": col_const, "const_two": col_const, "const_zero": col_const,
        "mask_uv": col_const, "ht_tile": col_const,
        "sub_half_conv": col_math, "mult_two_conv": col_math, "curv_convex_norm": col_filter,
        "sub_half_conc": col_math, "mult_two_conc": col_math, "curv_concave_norm": col_filter,
        "sub_half_comb": col_math, "mult_two_comb": col_math, "abs_comb": col_math, "curv_comb_norm": col_filter,
        "mult_curv_attrib": col_math, "mask_intensity": col_math,
        "sub_invert": col_math, "noise_low_center": col_math, "noise_low_scaled": col_math,
        "noise_high_center": col_math, "noise_high_scaled": col_math, "noise_combined": col_math,
        "noise_factor": col_math, "mask_plus_noise": col_math, "ht_add": col_math, "ht_target": col_math,
        "wear_color_cc": col_filter, "wear_color_tint": col_math,
        "wear_rough_scale": col_math, "wear_rough_offset_add": col_math, "wear_rough_offset_clamp": col_filter,
        "wear_metal_scale": col_math, "wear_metal_offset_add": col_math, "wear_metal_offset_clamp": col_filter,
        "edge_smoothstep": col_filter, "mask_smooth_clamped": col_filter,
        "ht_ss": col_filter, "mask_height_clamped": col_filter,
        "sw_curv_mode": col_mix, "sw_mask_limit": col_mix, "mix_invert": col_mix,
        "mix_noise_toggle": col_mix, "mix_blend_type": col_mix,
        "sw_wear_basecolor_src": col_mix, "sw_wear_rough_src": col_mix, "sw_wear_rough_mode": col_mix,
        "sw_wear_metal_src": col_mix, "sw_wear_metal_mode": col_mix, "sw_wear_norm_src": col_mix,
        "sw_view_mask": col_mix, "mix_surface": col_mix, "mix_view_final": col_mix,
        "mix_wear_layer": col_mix, "wear_substrate": col_substrate, "diffuse_wear": col_substrate,
        "preview_mask_rgb": col_preview, "preview_unlit": col_preview,
    }

    for name, node in nodes.items():
        if node and name in color_map:
            node.setColor(color_map[name])

    for b in list(subnet.networkBoxes()):
        b.destroy()

    def make_box(name: str, comment: str, color_rgb: tuple, node_positions: list):
        valid = [(nodes.get(n_name), pos) for n_name, pos in node_positions if nodes.get(n_name) is not None]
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

    # 1. Curvature & Normalization Box
    make_box(
        "netbox_curv",
        "Karma Curvature, SP_Paint & Primvar Detection",
        (0.45, 0.35, 0.65),
        [
            ("geom_normal", (0.0, 15.0)),
            ("kma_curvature", (3.5, 15.0)),
            ("const_half", (7.0, 21.0)),
            ("const_two", (7.0, 9.0)),
            ("sub_half_conv", (7.0, 18.0)),
            ("mult_two_conv", (10.5, 18.0)),
            ("curv_convex_norm", (14.0, 18.0)),
            ("sub_half_conc", (7.0, 15.0)),
            ("mult_two_conc", (10.5, 15.0)),
            ("curv_concave_norm", (14.0, 15.0)),
            ("sub_half_comb", (7.0, 12.0)),
            ("mult_two_comb", (10.5, 12.0)),
            ("abs_comb", (14.0, 12.0)),
            ("curv_comb_norm", (17.5, 12.0)),
            ("sw_curv_mode", (20.5, 15.0)),
            # SP_Paint mask_rgb.b
            ("sp_mask_rgb", (0.0, 6.0)),
            ("sp_mask_rgb_sep", (3.5, 6.0)),
            ("sp_sub_conv", (7.0, 6.5)),
            ("sp_mul_conv", (10.0, 6.5)),
            ("sp_conv_norm", (13.0, 6.5)),
            ("sp_sub_conc", (7.0, 4.5)),
            ("sp_mul_conc", (10.0, 4.5)),
            ("sp_conc_norm", (13.0, 4.5)),
            ("sp_abs_comb", (13.0, 2.5)),
            ("sp_comb_norm", (16.0, 2.5)),
            ("sp_curv_sw", (19.0, 5.0)),
            # Explicit Primvar
            ("curv_primvar", (3.5, -1.0)),
            ("pv_sub_conv", (7.0, -0.5)),
            ("pv_mul_conv", (10.0, -0.5)),
            ("pv_conv_norm", (13.0, -0.5)),
            ("pv_sub_conc", (7.0, -2.5)),
            ("pv_mul_conc", (10.0, -2.5)),
            ("pv_conc_norm", (13.0, -2.5)),
            ("pv_abs_comb", (13.0, -4.5)),
            ("pv_comb_norm", (16.0, -4.5)),
            ("pv_curv_sw", (19.0, -2.0)),
            ("curv_source_combined", (20.5, 1.5)),
            ("sw_curv_source", (23.0, 8.0)),
        ],
    )

    # 2. Mask Combiner, Directional Bias & Limiter Box
    make_box(
        "netbox_limiter",
        "Directional Bias, Wear Mask Limiter & Intensity",
        (0.3, 0.45, 0.55),
        [
            ("dir_bias_vec_const", (26.5, 20.5)),
            ("dir_bias_vec_norm", (29.5, 20.5)),
            ("dir_bias_dot", (32.5, 20.5)),
            ("dir_bias_smoothstep", (35.5, 20.5)),
            ("dir_bias_mix", (38.5, 20.5)),
            ("dir_bias_mult", (32.0, 17.0)),
            ("sw_dir_bias", (35.0, 17.0)),
            ("attrib_limit", (26.5, 10.5)),
            ("mult_curv_attrib", (30.0, 11.5)),
            ("sw_mask_limit", (33.5, 14.0)),
            ("mask_intensity", (37.0, 14.0)),
            ("const_one", (37.0, 11.0)),
            ("sub_invert", (40.0, 11.0)),
            ("mix_invert", (43.0, 14.0)),
        ],
    )

    # 3. Dual Noise Breakup Box
    make_box(
        "netbox_noise",
        "Dual-Frequency Noise Breakup (Macro + Micro)",
        (0.7, 0.45, 0.25),
        [
            ("pos_world", (46.5, 16.5)),
            ("pos_obj_fallback", (46.5, 13.5)),
            ("pos_rest", (49.5, 13.5)),
            ("pos_breakup", (52.5, 13.5)),
            ("scale_pos_low", (55.5, 15.0)),
            ("noise_low", (58.5, 15.0)),
            ("noise_low_center", (61.5, 15.0)),
            ("noise_low_scaled", (64.5, 15.0)),
            ("scale_pos_high", (55.5, 11.5)),
            ("noise_high", (58.5, 11.5)),
            ("noise_high_center", (61.5, 11.5)),
            ("noise_high_scaled", (64.5, 11.5)),
            ("noise_combined", (68.0, 13.5)),
            ("noise_factor", (71.0, 13.5)),
            ("mask_plus_noise", (74.5, 11.0)),
            ("mix_noise_toggle", (77.5, 10.0)),
        ],
    )

    # 4. Edge Control Box
    make_box(
        "netbox_edge",
        "Edge Control & Clamping",
        (0.25, 0.5, 0.65),
        [
            ("edge_smoothstep", (82.0, 10.0)),
            ("mask_smooth_clamped", (85.5, 10.0)),
        ],
    )

    # 5. Height Blend Box
    make_box(
        "netbox_height",
        "Height-Modulated Chipping",
        (0.65, 0.45, 0.25),
        [
            ("mask_uv", (90.0, 3.0)),
            ("ht_tile", (93.0, 3.0)),
            ("height_texture", (96.5, 3.0)),
            ("ht_add", (100.5, 7.5)),
            ("ht_target", (104.0, 7.5)),
            ("ht_ss", (107.5, 7.5)),
            ("mask_height_clamped", (111.0, 7.5)),
            ("mix_blend_type", (115.0, 9.0)),
        ],
    )

    # 6. Wear Substrate, Diffuse & Mixing Box
    make_box(
        "netbox_mix_preview",
        "Wear Layer (Adjusted Main / Simple Diffuse) & Mixing",
        (0.75, 0.55, 0.2),
        [
            # Row 1 (Y=20): Base Color sampler + primvar + adjust
            ("wear_uv_coord", (120.0, 16.0)),
            ("wear_place2d", (123.0, 16.0)),
            ("wear_basecolor_const", (126.5, 21.0)),
            ("wear_basecolor_tex", (126.5, 18.5)),
            ("sw_wear_basecolor_src", (130.0, 19.5)),
            ("wear_color_primvar", (130.0, 22.5)),
            ("wear_color_primvar_mult", (133.0, 21.5)),
            ("sw_wear_color_primvar", (135.5, 19.5)),
            ("wear_color_cc", (138.5, 19.5)),
            ("wear_color_tint", (141.5, 19.5)),
            # Row 2 (Y=14): Roughness sampler + offset/override
            ("wear_rough_const", (126.5, 15.5)),
            ("wear_rough_tex", (126.5, 13.0)),
            ("wear_rough_scale", (129.5, 13.0)),
            ("sw_wear_rough_src", (132.5, 14.0)),
            ("wear_rough_offset_add", (135.5, 14.0)),
            ("wear_rough_offset_clamp", (138.5, 14.0)),
            ("wear_rough_override", (138.5, 11.5)),
            ("sw_wear_rough_mode", (141.5, 13.0)),
            # Row 3 (Y=8): Metalness sampler + offset/override
            ("wear_metal_const", (126.5, 9.0)),
            ("wear_metal_tex", (126.5, 6.5)),
            ("wear_metal_scale", (129.5, 6.5)),
            ("sw_wear_metal_src", (132.5, 7.5)),
            ("wear_metal_offset_add", (135.5, 7.5)),
            ("wear_metal_offset_clamp", (138.5, 7.5)),
            ("wear_metal_override", (138.5, 5.0)),
            ("sw_wear_metal_mode", (141.5, 6.5)),
            # Row 4 (Y=2): Normal sampler + edge bump
            ("wear_norm_tex", (126.5, 2.5)),
            ("wear_norm_map", (130.0, 2.5)),
            ("sw_wear_norm_src", (133.5, 2.5)),
            ("wear_edge_bump", (138.0, 2.5)),
            # Shaders & Mixing
            ("wear_substrate", (146.0, 12.0)),
            ("diffuse_wear", (146.0, 6.5)),
            ("mix_wear_layer", (150.0, 9.5)),
            ("in_shader1", (150.0, 16.5)),
            ("in_disp1", (150.0, 2.0)),
            ("const_zero", (150.0, 13.5)),
            ("sw_view_mask", (153.5, 13.5)),
            ("mix_surface", (157.0, 15.0)),
            ("preview_mask_rgb", (153.5, 19.0)),
            ("preview_unlit", (157.0, 19.0)),
            ("mix_view_final", (161.0, 16.5)),
        ],
    )

    # 7. Material Outputs Box
    make_box(
        "netbox_outputs",
        "Material Outputs",
        (0.15, 0.5, 0.3),
        [
            ("output", (166.5, 16.5)),
        ],
    )


# ==============================================================================
# 3. BACKWARDS COMPATIBILITY & PRESET EXPORT
# ==============================================================================

# Alias for backwards compatibility
build_shadermix_subnet = build_shadermix_normal_subnet


def export_presets(output_dir=None):
    """Generates both ShaderMixNormal and ShaderMixEdgeWear subnets and saves presets."""
    from soul_pipeline import material_networks

    root = Path(__file__).resolve().parents[2]
    out_dir = Path(output_dir) if output_dir else root / "presets"
    out_dir.mkdir(parents=True, exist_ok=True)

    stage = hou.node("/stage")
    staging_net = stage.createNode("materiallibrary", "staging_export")
    try:
        # 1. ShaderMixNormal
        sub_normal = build_shadermix_normal_subnet(staging_net, "ShaderMixNormal")
        normal_json = out_dir / "ShaderMixNormal.json"
        normal_cpio = out_dir / "ShaderMixNormal.cpio"
        material_networks.save([sub_normal], normal_json)
        staging_net.saveItemsToFile((sub_normal,), str(normal_cpio))

        # Backward compatibility copies
        compat_json = out_dir / "ShaderMix.json"
        compat_cpio = out_dir / "ShaderMix.cpio"
        compat_json.write_bytes(normal_json.read_bytes())
        compat_cpio.write_bytes(normal_cpio.read_bytes())

        # 2. ShaderMixEdgeWear
        sub_edge = build_shadermix_edgewear_subnet(staging_net, "ShaderMixEdgeWear")
        edge_json = out_dir / "ShaderMixEdgeWear.json"
        edge_cpio = out_dir / "ShaderMixEdgeWear.cpio"
        material_networks.save([sub_edge], edge_json)
        staging_net.saveItemsToFile((sub_edge,), str(edge_cpio))

        result = {
            "normal_json": str(normal_json),
            "normal_cpio": str(normal_cpio),
            "edge_json": str(edge_json),
            "edge_cpio": str(edge_cpio),
        }
    finally:
        staging_net.destroy()

    from soul_pipeline import specialized_shaders, universal_shaders
    result.update(universal_shaders.export_universal_shader_presets(out_dir))
    result.update(specialized_shaders.export_specialized_shader_presets(out_dir))
    return result


def export_preset(output_dir=None):
    """Backwards-compatible wrapper calling export_presets."""
    res = export_presets(output_dir)
    return res["normal_json"], res["normal_cpio"]


def list_builtin_presets(output_dir=None):
    """Return metadata for all built-in material-network presets in `presets/`."""
    from soul_pipeline import specialized_shaders, universal_shaders

    out_dir = universal_shaders.presets_dir(output_dir)
    mix_specs = (
        ("shadermix_normal", "ShaderMixNormal", "ShaderMix Normal", "ShaderMixNormal.json", "ShaderMixNormal.cpio"),
        ("shadermix_edgewear", "ShaderMixEdgeWear", "ShaderMix EdgeWear", "ShaderMixEdgeWear.json", "ShaderMixEdgeWear.cpio"),
    )
    rows = []
    for key, name, label, jname, cname in mix_specs:
        jp = out_dir / jname
        cp = out_dir / cname
        rows.append({
            "key": key,
            "name": name,
            "label": label,
            "category": "shader_mix",
            "json_path": str(jp),
            "cpio_path": str(cp),
            "exists": jp.is_file() and cp.is_file(),
        })
    for row in universal_shaders.list_universal_shader_presets(out_dir):
        item = dict(row)
        item["category"] = "universal_shader"
        rows.append(item)
    for row in specialized_shaders.list_specialized_shader_presets(out_dir):
        item = dict(row)
        item["category"] = "specialized_shader"
        rows.append(item)
    return rows
