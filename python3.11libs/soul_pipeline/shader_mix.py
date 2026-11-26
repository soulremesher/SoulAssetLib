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

    # TAB 3: Geometry Attribute / Primvar
    tab_attrib = hou.FolderParmTemplate("tab_attrib", "Attribute / Primvar")
    tab_attrib.addParmTemplate(
        hou.StringParmTemplate(
            "attrib_name", "Attribute / Primvar Name", 1, default_value=("mask",)
        )
    )
    tab_attrib.addParmTemplate(
        hou.FloatParmTemplate(
            "attrib_default", "Default Fallback Value", 1, default_value=(0.0,)
        )
    )
    ptg.append(tab_attrib)

    # TAB 4: Texture Map Mask
    tab_tex = hou.FolderParmTemplate("tab_tex", "Texture Map")
    tab_tex.addParmTemplate(
        hou.StringParmTemplate(
            "mask_texture_file",
            "Texture File",
            1,
            default_value=("",),
            string_type=hou.stringParmType.FileReference,
        )
    )
    tab_tex.addParmTemplate(
        hou.FloatParmTemplate("mask_uv_tiling", "UV Tiling", 2, default_value=(1.0, 1.0))
    )
    tab_tex.addParmTemplate(
        hou.FloatParmTemplate("mask_uv_offset", "UV Offset", 2, default_value=(0.0, 0.0))
    )
    ptg.append(tab_tex)

    # TAB 5: Breakup & Edge Controls (High & Low Detail)
    tab_edge = hou.FolderParmTemplate("tab_edge", "Breakup & Edge Control")
    tab_edge.addParmTemplate(
        hou.ToggleParmTemplate(
            "noise_enable", "Enable Noise Breakup", default_value=True
        )
    )
    tab_edge.addParmTemplate(
        hou.MenuParmTemplate(
            "noise_space",
            "Noise Space",
            menu_items=("0", "1"),
            menu_labels=("World Space", "Object Space (Rest)"),
            default_value=0,
        )
    )
    tab_edge.addParmTemplate(hou.SeparatorParmTemplate("sep_low"))
    tab_edge.addParmTemplate(
        hou.FloatParmTemplate(
            "noise_low_freq", "Low Detail Freq (Macro)", 1, default_value=(2.0,), min=0.1, max=50.0
        )
    )
    tab_edge.addParmTemplate(
        hou.FloatParmTemplate(
            "noise_low_amount", "Low Detail Amount", 1, default_value=(0.25,), min=0.0, max=1.0
        )
    )
    tab_edge.addParmTemplate(hou.SeparatorParmTemplate("sep_high"))
    tab_edge.addParmTemplate(
        hou.FloatParmTemplate(
            "noise_high_freq", "High Detail Freq (Micro)", 1, default_value=(15.0,), min=1.0, max=100.0
        )
    )
    tab_edge.addParmTemplate(
        hou.FloatParmTemplate(
            "noise_high_amount", "High Detail Amount", 1, default_value=(0.1,), min=0.0, max=1.0
        )
    )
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
    tab_height.addParmTemplate(
        hou.MenuParmTemplate(
            "height_source",
            "Height Map Source",
            menu_items=("0", "1"),
            menu_labels=("Input Port (base_height_in)", "Embedded Texture Map"),
            default_value=0,
        )
    )
    tab_height.addParmTemplate(
        hou.StringParmTemplate(
            "height_texture_file",
            "Base Height Texture",
            1,
            default_value=("",),
            string_type=hou.stringParmType.FileReference,
        )
    )
    tab_height.addParmTemplate(
        hou.FloatParmTemplate(
            "height_uv_tiling", "Height UV Tiling", 2, default_value=(1.0, 1.0)
        )
    )
    tab_height.addParmTemplate(
        hou.MenuParmTemplate(
            "height_mode",
            "Growth / Settle Mode",
            menu_items=("0", "1"),
            menu_labels=(
                "Grow on Peaks First (Snow / Dust)",
                "Settle in Crevices First (Moss / Dirt / Mud)",
            ),
            default_value=0,
        )
    )
    tab_height.addParmTemplate(
        hou.FloatParmTemplate(
            "height_contrast",
            "Height Transition Contrast",
            1,
            default_value=(0.15,),
            min=0.01,
            max=1.0,
        )
    )
    ptg.append(tab_height)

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
    # DUAL NOISE BREAKUP (MACRO LOW + MICRO HIGH DETAIL)
    # ------------------------------------------------------------------
    pos_node = subnet.createNode("mtlxposition", "pos_breakup")
    pos_node.parm("space").setExpression(
        "ifs(ch('../noise_space') == 0, 'world', 'object')"
    )

    const_half = subnet.createNode("mtlxconstant", "const_half")
    const_half.parm("value").set(0.5)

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
    mask_noisy.setInput(0, mix_invert, 0)
    mask_noisy.setInput(1, noise_combined, 0)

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
    mix_surface.setInput(0, c_s2, 0)
    mix_surface.setInput(1, c_s1, 0)
    mix_surface.setInput(2, sw_view_mask, 0)

    preview_unlit = subnet.createNode("mtlxsurface_unlit", "preview_unlit")
    preview_unlit.setInput(0, final_mask, 0)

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
    mix_disp.setInput(0, c_d2, 0)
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
            # Dual Noise Breakup
            "pos_breakup": pos_node,
            "const_half": const_half,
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
            # Mixing & Preview
            "in_shader1": c_s1,
            "in_shader2": c_s2,
            "in_disp1": c_d1,
            "in_disp2": c_d2,
            "const_zero": const_zero,
            "sw_view_mask": sw_view_mask,
            "mix_surface": mix_surface,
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

    # 5. Dual Noise Breakup Box (Macro + Micro)
    make_box(
        "netbox_noise",
        "Dual-Frequency Noise Breakup (Macro + Micro)",
        (0.7, 0.45, 0.25),
        [
            ("pos_breakup", (31.5, 13.5)),
            ("const_half", (31.5, 10.5)),
            # Low branch
            ("scale_pos_low", (35.0, 15.0)),
            ("noise_low", (38.5, 15.0)),
            ("noise_low_center", (41.5, 15.0)),
            ("noise_low_scaled", (44.5, 15.0)),
            # High branch
            ("scale_pos_high", (35.0, 11.5)),
            ("noise_high", (38.5, 11.5)),
            ("noise_high_center", (41.5, 11.5)),
            ("noise_high_scaled", (44.5, 11.5)),
            # Combine
            ("noise_combined", (48.0, 13.5)),
            ("mask_plus_noise", (51.5, 11.0)),
            ("mix_noise_toggle", (54.5, 10.0)),
        ],
    )

    # 6. Edge Control Box
    make_box(
        "netbox_edge",
        "Edge Control & Clamping",
        (0.25, 0.5, 0.65),
        [
            ("edge_smoothstep", (59.0, 10.0)),
            ("mask_smooth_clamped", (62.5, 10.0)),
        ],
    )

    # 7. Height Blend Box
    make_box(
        "netbox_height",
        "Height-Aware Blend (Modulated)",
        (0.65, 0.45, 0.25),
        [
            ("in_base_height", (67.0, 5.0)),
            ("ht_tile", (67.0, 2.0)),
            ("height_texture", (70.0, 2.0)),
            ("sw_height_src", (73.5, 3.5)),
            ("ht_invert", (77.0, 2.0)),
            ("mix_ht_mode", (80.5, 3.5)),
            ("ht_add", (84.0, 7.5)),
            ("ht_target", (87.0, 7.5)),
            ("ht_ss", (90.0, 7.5)),
            ("mask_height_clamped", (93.0, 7.5)),
            ("mix_blend_type", (96.5, 9.0)),
        ],
    )

    # 8. Mixing & Preview Box
    make_box(
        "netbox_mix_preview",
        "Surface & Displacement Mixing",
        (0.75, 0.55, 0.2),
        [
            ("in_shader1", (101.0, 13.5)),
            ("in_shader2", (101.0, 11.0)),
            ("in_disp1", (101.0, 3.5)),
            ("in_disp2", (101.0, 1.0)),
            ("const_zero", (101.0, 8.0)),
            ("sw_view_mask", (104.5, 9.0)),
            ("mix_surface", (108.0, 12.0)),
            ("preview_unlit", (108.0, 15.5)),
            ("mix_view_final", (112.0, 13.0)),
            ("mix_displacement", (108.0, 2.0)),
        ],
    )

    # 9. Material Outputs Box
    make_box(
        "netbox_outputs",
        "Material Outputs",
        (0.15, 0.5, 0.3),
        [
            ("output", (117.5, 13.0)),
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
        if "mtlximage" in tn:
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
    tab_curv.addParmTemplate(
        hou.FloatParmTemplate(
            "wear_radius", "Wear Radius / Edge Width", 1, default_value=(0.05,), min=0.001, max=1.0
        )
    )
    tab_curv.addParmTemplate(
        hou.FloatParmTemplate(
            "wear_scale", "Curvature Scale", 1, default_value=(1.5,), min=0.1, max=10.0
        )
    )
    tab_curv.addParmTemplate(
        hou.FloatParmTemplate(
            "wear_bias", "Curvature Bias / Contrast", 1, default_value=(0.5,), min=0.0, max=1.0
        )
    )
    tab_curv.addParmTemplate(
        hou.IntParmTemplate("curv_samples", "Curvature Quality Samples", 1, default_value=(32,))
    )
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
    tab_edge.addParmTemplate(
        hou.MenuParmTemplate(
            "noise_space",
            "Noise Space",
            menu_items=("0", "1"),
            menu_labels=("World Space", "Object Space (Rest)"),
            default_value=0,
        )
    )
    tab_edge.addParmTemplate(hou.SeparatorParmTemplate("sep_macro"))
    tab_edge.addParmTemplate(
        hou.FloatParmTemplate(
            "noise_low_freq", "Low Detail Freq (Macro)", 1, default_value=(4.0,), min=0.1, max=50.0
        )
    )
    tab_edge.addParmTemplate(
        hou.FloatParmTemplate(
            "noise_low_amount", "Low Detail Amount", 1, default_value=(0.3,), min=0.0, max=1.0
        )
    )
    tab_edge.addParmTemplate(hou.SeparatorParmTemplate("sep_micro"))
    tab_edge.addParmTemplate(
        hou.FloatParmTemplate(
            "noise_high_freq", "High Detail Freq (Micro / Chipping)", 1, default_value=(25.0,), min=1.0, max=100.0
        )
    )
    tab_edge.addParmTemplate(
        hou.FloatParmTemplate(
            "noise_high_amount", "High Detail Amount", 1, default_value=(0.15,), min=0.0, max=1.0
        )
    )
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
    tab_height.addParmTemplate(
        hou.StringParmTemplate(
            "height_texture_file",
            "Base Height Texture",
            1,
            default_value=("",),
            string_type=hou.stringParmType.FileReference,
        )
    )
    tab_height.addParmTemplate(
        hou.FloatParmTemplate("height_uv_tiling", "Height UV Tiling", 2, default_value=(1.0, 1.0))
    )
    tab_height.addParmTemplate(
        hou.FloatParmTemplate(
            "height_contrast", "Height Transition Contrast", 1, default_value=(0.15,), min=0.01, max=1.0
        )
    )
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
    sw_curv_mode = subnet.createNode("mtlxswitch", "sw_curv_mode")
    sw_curv_mode.setInput(0, curv_convex_norm, 0)  # 0: Convex Edges
    sw_curv_mode.setInput(1, curv_concave_norm, 0)  # 1: Concave Crevices
    sw_curv_mode.setInput(2, curv_comb_norm, 0)     # 2: Combined Curvature
    sw_curv_mode.parm("which").setExpression('ch("../curvature_mode")')

    # Limiting Mask (External Port or Primvar Attribute)
    attrib_limit = subnet.createNode("mtlxgeompropvalue", "attrib_limit")
    attrib_limit.parm("geomprop").setExpression('chs("../limit_attrib_name")')
    attrib_limit.parm("default").set(1.0)

    mult_curv_attrib = subnet.createNode("mtlxmultiply", "mult_curv_attrib")
    mult_curv_attrib.setInput(0, sw_curv_mode, 0)
    mult_curv_attrib.setInput(1, attrib_limit, 0)

    sw_mask_limit = subnet.createNode("mtlxswitch", "sw_mask_limit")
    sw_mask_limit.setInput(0, sw_curv_mode, 0)
    sw_mask_limit.setInput(1, mult_curv_attrib, 0)
    sw_mask_limit.parm("which").setExpression('ch("../mask_limiting_mode")')

    # Wear Intensity & Invert
    mask_mult_node = subnet.createNode("mtlxmultiply", "mask_intensity")
    mask_mult_node.setInput(0, sw_mask_limit, 0)
    mask_mult_node.parm("in2").setExpression('ch("../wear_intensity")')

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
    # DUAL NOISE BREAKUP (MACRO LOW + MICRO HIGH DETAIL)
    # ------------------------------------------------------------------
    pos_node = subnet.createNode("mtlxposition", "pos_breakup")
    pos_node.parm("space").setExpression(
        "ifs(ch('../noise_space') == 0, 'world', 'object')"
    )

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

    wear_color_cc = subnet.createNode("mtlxcolorcorrect", "wear_color_cc")
    wear_color_cc.setInput(0, sw_wear_bc_src, 0)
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

    # 5) OpenPBR Adjusted Main Shader (wear_substrate)
    wear_sub = subnet.createNode("mtlxopen_pbr_surface", "wear_substrate")
    wear_sub.setInput(wear_sub.inputIndex("base_color"), wear_color_tint, 0)
    wear_sub.setInput(wear_sub.inputIndex("base_metalness"), sw_wear_metal_mode, 0)
    wear_sub.setInput(wear_sub.inputIndex("specular_roughness"), sw_wear_rough_mode, 0)
    wear_sub.setInput(wear_sub.inputIndex("geometry_normal"), sw_wear_norm_src, 0)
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
            "sw_curv_mode": sw_curv_mode,
            # Limiter & Mask
            "attrib_limit": attrib_limit,
            "mult_curv_attrib": mult_curv_attrib,
            "sw_mask_limit": sw_mask_limit,
            "mask_intensity": mask_mult_node,
            "const_one": const_one,
            "sub_invert": sub_invert,
            "mix_invert": mix_invert,
            # Dual Noise Breakup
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
        "Karma Curvature & Detection",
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
            ("sw_curv_mode", (21.0, 15.0)),
        ],
    )

    # 2. Mask Combiner & Limiter Box
    make_box(
        "netbox_limiter",
        "Wear Mask Limiter & Intensity",
        (0.3, 0.45, 0.55),
        [
            ("attrib_limit", (25.0, 10.5)),
            ("mult_curv_attrib", (28.5, 11.5)),
            ("sw_mask_limit", (32.0, 14.0)),
            ("mask_intensity", (35.5, 14.0)),
            ("const_one", (35.5, 11.0)),
            ("sub_invert", (39.0, 11.0)),
            ("mix_invert", (42.0, 14.0)),
        ],
    )

    # 3. Dual Noise Breakup Box
    make_box(
        "netbox_noise",
        "Dual-Frequency Noise Breakup (Macro + Micro)",
        (0.7, 0.45, 0.25),
        [
            ("pos_breakup", (46.5, 13.5)),
            ("scale_pos_low", (50.0, 15.0)),
            ("noise_low", (53.5, 15.0)),
            ("noise_low_center", (56.5, 15.0)),
            ("noise_low_scaled", (59.5, 15.0)),
            ("scale_pos_high", (50.0, 11.5)),
            ("noise_high", (53.5, 11.5)),
            ("noise_high_center", (56.5, 11.5)),
            ("noise_high_scaled", (59.5, 11.5)),
            ("noise_combined", (63.0, 13.5)),
            ("noise_factor", (66.0, 13.5)),
            ("mask_plus_noise", (69.5, 11.0)),
            ("mix_noise_toggle", (72.5, 10.0)),
        ],
    )

    # 4. Edge Control Box
    make_box(
        "netbox_edge",
        "Edge Control & Clamping",
        (0.25, 0.5, 0.65),
        [
            ("edge_smoothstep", (77.0, 10.0)),
            ("mask_smooth_clamped", (80.5, 10.0)),
        ],
    )

    # 5. Height Blend Box
    make_box(
        "netbox_height",
        "Height-Modulated Chipping",
        (0.65, 0.45, 0.25),
        [
            ("mask_uv", (85.0, 3.0)),
            ("ht_tile", (88.0, 3.0)),
            ("height_texture", (91.5, 3.0)),
            ("ht_add", (95.5, 7.5)),
            ("ht_target", (99.0, 7.5)),
            ("ht_ss", (102.5, 7.5)),
            ("mask_height_clamped", (106.0, 7.5)),
            ("mix_blend_type", (110.0, 9.0)),
        ],
    )

    # 6. Wear Substrate, Diffuse & Mixing Box
    make_box(
        "netbox_mix_preview",
        "Wear Layer (Adjusted Main / Simple Diffuse) & Mixing",
        (0.75, 0.55, 0.2),
        [
            # Row 1 (Y=20): Base Color sampler + adjust
            ("wear_uv_coord", (115.0, 16.0)),
            ("wear_place2d", (118.0, 16.0)),
            ("wear_basecolor_const", (121.5, 21.0)),
            ("wear_basecolor_tex", (121.5, 18.5)),
            ("sw_wear_basecolor_src", (125.0, 19.5)),
            ("wear_color_cc", (128.5, 19.5)),
            ("wear_color_tint", (132.0, 19.5)),
            # Row 2 (Y=14): Roughness sampler + offset/override
            ("wear_rough_const", (121.5, 15.5)),
            ("wear_rough_tex", (121.5, 13.0)),
            ("wear_rough_scale", (124.5, 13.0)),
            ("sw_wear_rough_src", (127.5, 14.0)),
            ("wear_rough_offset_add", (130.5, 14.0)),
            ("wear_rough_offset_clamp", (133.5, 14.0)),
            ("wear_rough_override", (133.5, 11.5)),
            ("sw_wear_rough_mode", (136.5, 13.0)),
            # Row 3 (Y=8): Metalness sampler + offset/override
            ("wear_metal_const", (121.5, 9.0)),
            ("wear_metal_tex", (121.5, 6.5)),
            ("wear_metal_scale", (124.5, 6.5)),
            ("sw_wear_metal_src", (127.5, 7.5)),
            ("wear_metal_offset_add", (130.5, 7.5)),
            ("wear_metal_offset_clamp", (133.5, 7.5)),
            ("wear_metal_override", (133.5, 5.0)),
            ("sw_wear_metal_mode", (136.5, 6.5)),
            # Row 4 (Y=2): Normal sampler
            ("wear_norm_tex", (121.5, 2.5)),
            ("wear_norm_map", (125.0, 2.5)),
            ("sw_wear_norm_src", (128.5, 2.5)),
            # Shaders & Mixing
            ("wear_substrate", (141.0, 12.0)),
            ("diffuse_wear", (141.0, 6.5)),
            ("mix_wear_layer", (145.0, 9.5)),
            ("in_shader1", (145.0, 16.5)),
            ("in_disp1", (145.0, 2.0)),
            ("const_zero", (145.0, 13.5)),
            ("sw_view_mask", (148.5, 13.5)),
            ("mix_surface", (152.0, 15.0)),
            ("preview_mask_rgb", (148.5, 19.0)),
            ("preview_unlit", (152.0, 19.0)),
            ("mix_view_final", (156.0, 16.5)),
        ],
    )

    # 7. Material Outputs Box
    make_box(
        "netbox_outputs",
        "Material Outputs",
        (0.15, 0.5, 0.3),
        [
            ("output", (161.5, 16.5)),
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

    from soul_pipeline import universal_shaders
    result.update(universal_shaders.export_universal_shader_presets(out_dir))
    return result


def export_preset(output_dir=None):
    """Backwards-compatible wrapper calling export_presets."""
    res = export_presets(output_dir)
    return res["normal_json"], res["normal_cpio"]


def list_builtin_presets(output_dir=None):
    """Return metadata for all built-in material-network presets in `presets/`."""
    from soul_pipeline import universal_shaders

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
    return rows
