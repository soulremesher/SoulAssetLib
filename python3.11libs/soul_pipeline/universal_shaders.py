"""Universal auto-shader subnet builders, preset registry, and exporter for SoulAssetLib.

Provides ready-to-use Karma / MaterialX universal PBR shader presets for each
supported texture node type:
- Karma Hex (`kma_hextiled_texture`) -> `presets/UniversalShaderKarmaHex.json` / `.cpio`
- Karma Hex Triplanar (`kma_hextiled_triplanar`) -> `presets/UniversalShaderKarmaHexTriplanar.json` / `.cpio`
- MaterialX Image (`mtlximage`) -> `presets/UniversalShaderMtlxImage.json` / `.cpio`
"""

from pathlib import Path
import contextlib
import json

FORMAT = "soul-native-material-network-v1"
MIKKT_NORMALMAP_RECIPE = "sidefx::recipe::vop/mtlxnormalmap::karma_mikkt_normal_map"

UNIVERSAL_SHADER_PRESETS = (
    {
        "key": "karma_hex",
        "name": "UniversalShaderKarmaHex",
        "label": "Universal Shader (Karma Hex)",
        "tex_node_type": "kma_hextiled_texture",
        "json_filename": "UniversalShaderKarmaHex.json",
        "cpio_filename": "UniversalShaderKarmaHex.cpio",
    },
    {
        "key": "karma_hex_triplanar",
        "name": "UniversalShaderKarmaHexTriplanar",
        "label": "Universal Shader (Karma Hex Triplanar)",
        "tex_node_type": "kma_hextiled_triplanar",
        "json_filename": "UniversalShaderKarmaHexTriplanar.json",
        "cpio_filename": "UniversalShaderKarmaHexTriplanar.cpio",
    },
    {
        "key": "mtlx_image",
        "name": "UniversalShaderMtlxImage",
        "label": "Universal Shader (MaterialX Image)",
        "tex_node_type": "mtlximage",
        "json_filename": "UniversalShaderMtlxImage.json",
        "cpio_filename": "UniversalShaderMtlxImage.cpio",
    },
)

_PRESET_LOOKUP = {}
for _spec in UNIVERSAL_SHADER_PRESETS:
    _PRESET_LOOKUP[_spec["key"].casefold()] = _spec
    _PRESET_LOOKUP[_spec["name"].casefold()] = _spec
    _PRESET_LOOKUP[_spec["tex_node_type"].casefold()] = _spec


def presets_dir(output_dir=None) -> Path:
    """Return the SoulAssetLib `presets/` directory (or *output_dir* if given)."""
    if output_dir is not None:
        return Path(output_dir)
    return Path(__file__).resolve().parents[2] / "presets"


def _set_raw_colorspace(node) -> None:
    """Set `filecolorspace` on an `mtlximage` node to the Raw menu token."""
    parm = node.parm("filecolorspace")
    if parm is None:
        return
    try:
        items = parm.parmTemplate().menuItems()
    except Exception:
        items = ()
    target = "Raw"
    for item in items:
        if item.casefold() == "raw":
            target = item
            break
    parm.set(target)


def apply_mikkt_normalmap_preset(normalmap_node) -> bool:
    """Apply Houdini's Karma MikkT Normal Map preset to *normalmap_node* and enable MikkT.

    Preserves any existing input connections on *normalmap_node*.
    Falls back to adding the Karma / `karma_mikkt` spare parameter template if the
    built-in recipe is unavailable in the running Houdini version.
    """
    import hou

    if normalmap_node is None:
        return False

    # Capture existing input wiring in case the recipe touches node state
    saved_inputs = []
    for conn in normalmap_node.inputConnections():
        saved_inputs.append((conn.inputIndex(), conn.inputNode(), conn.outputIndex()))

    applied_recipe = False
    try:
        if hasattr(hou, "data") and hasattr(hou.data, "applyNodePresetRecipe"):
            hou.data.applyNodePresetRecipe(MIKKT_NORMALMAP_RECIPE, normalmap_node)
            applied_recipe = True
    except Exception:
        applied_recipe = False

    # Fallback if the recipe wasn't present or didn't create `karma_mikkt`
    if normalmap_node.parm("karma_mikkt") is None:
        ptg = normalmap_node.parmTemplateGroup()
        karma_folder = ptg.find("materialx_1") or ptg.findFolder("Karma")
        toggle_pt = hou.ToggleParmTemplate(
            "karma_mikkt", "MikkT Tangent Space", default_value=False
        )
        if karma_folder is not None:
            ptg.appendToFolder(karma_folder, toggle_pt)
        else:
            folder = hou.FolderParmTemplate(
                "materialx_1", "Karma", folder_type=hou.folderType.Tabs
            )
            folder.addParmTemplate(toggle_pt)
            ptg.append(folder)
        normalmap_node.setParmTemplateGroup(ptg)

    # Turn MikkT Tangent Space ON
    mikkt_parm = normalmap_node.parm("karma_mikkt")
    if mikkt_parm is not None:
        mikkt_parm.set(1)

    # Restore/verify input connections
    for in_idx, src_node, out_idx in saved_inputs:
        if src_node is not None and normalmap_node.input(in_idx) != src_node:
            with contextlib.suppress(Exception):
                normalmap_node.setInput(in_idx, src_node, out_idx)

    return applied_recipe or (normalmap_node.parm("karma_mikkt") is not None)


def configure_mtlx_normal_branch(subnet) -> None:
    """Ensure the MaterialX Image normal branch uses vector3 + Raw + MikkT normal map."""
    normal_tex = subnet.node("normal")
    if normal_tex is not None and normal_tex.type().name() == "mtlximage":
        sig_parm = normal_tex.parm("signature")
        if sig_parm is not None:
            sig_parm.set("vector3")
        _set_raw_colorspace(normal_tex)

    normal_map = subnet.node("normal_map")
    if normal_map is not None and normal_map.type().name().startswith("mtlxnormalmap"):
        apply_mikkt_normalmap_preset(normal_map)
        if normal_tex is not None and normal_map.input(0) != normal_tex:
            normal_map.setInput(0, normal_tex, 0)
        normal_scale = subnet.node("normal_scale_parm")
        if normal_scale is not None and normal_map.input(1) != normal_scale:
            normal_map.setInput(1, normal_scale, 0)
        normal_switch = subnet.node("normal_switch")
        if normal_switch is not None and normal_switch.input(1) != normal_map:
            normal_switch.setInput(1, normal_map, 0)


def build_universal_shader_subnet(
    parent_net,
    tex_node_type: str,
    subnet_name: str = None,
    material_type: str = "openpbr",
):
    """Build a universal Karma/MaterialX PBR shader subnet for *tex_node_type*."""
    from soul_asset_browser.renderers.karma import KarmaBuilder

    spec = _PRESET_LOOKUP.get(str(tex_node_type).casefold())
    if spec is None:
        raise ValueError(f"Unsupported universal shader texture node type: {tex_node_type!r}")

    resolved_type = spec["tex_node_type"]
    name = subnet_name or spec["name"]

    builder = KarmaBuilder()
    subnet = builder.build_material(
        name,
        {},
        params={"tex_node_type": resolved_type, "material_type": material_type},
        parent=parent_net,
    )

    if resolved_type == "mtlximage":
        configure_mtlx_normal_branch(subnet)

    # Default base_color to pure white so vertex color (displayColor) and BW detail
    # textures multiply 1:1 without an implicit 20% darkening.
    bc_parm = subnet.parmTuple("base_color")
    if bc_parm is not None:
        with contextlib.suppress(Exception):
            bc_parm.set((1.0, 1.0, 1.0))
    bc_pnode = subnet.node("base_color_parm")
    if bc_pnode is not None:
        for ch in ("colordefr", "colordefg", "colordefb"):
            p = bc_pnode.parm(ch)
            if p is not None:
                with contextlib.suppress(Exception):
                    p.set(1.0)

    with contextlib.suppress(Exception):
        subnet.setMaterialFlag(True)
    return subnet


def build_universal_karma_hex_subnet(parent_net, subnet_name: str = "UniversalShaderKarmaHex"):
    """Build the Universal Shader subnet using Karma Hex-Tiled Texture nodes."""
    return build_universal_shader_subnet(parent_net, "kma_hextiled_texture", subnet_name=subnet_name)


def build_universal_karma_hex_triplanar_subnet(
    parent_net, subnet_name: str = "UniversalShaderKarmaHexTriplanar"
):
    """Build the Universal Shader subnet using Karma Hex-Tiled Triplanar nodes."""
    return build_universal_shader_subnet(
        parent_net, "kma_hextiled_triplanar", subnet_name=subnet_name
    )


def build_universal_mtlx_image_subnet(parent_net, subnet_name: str = "UniversalShaderMtlxImage"):
    """Build the Universal Shader subnet using MaterialX Image (`mtlximage`) nodes."""
    return build_universal_shader_subnet(parent_net, "mtlximage", subnet_name=subnet_name)


def list_universal_shader_presets(output_dir=None) -> list:
    """Return metadata dicts for all registered universal shader presets."""
    base = presets_dir(output_dir)
    rows = []
    for spec in UNIVERSAL_SHADER_PRESETS:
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
                "tex_node_type": spec["tex_node_type"],
                "json_path": str(json_path),
                "cpio_path": str(cpio_path),
                "exists": json_path.is_file() and cpio_path.is_file() and valid_format,
            }
        )
    return rows


def get_universal_shader_preset(key_or_type: str, output_dir=None):
    """Look up a universal shader preset by key, preset name, or texture node type."""
    if not key_or_type:
        return None
    spec = _PRESET_LOOKUP.get(str(key_or_type).strip().casefold())
    if spec is None:
        return None
    base = presets_dir(output_dir)
    json_path = base / spec["json_filename"]
    cpio_path = base / spec["cpio_filename"]
    return {
        "key": spec["key"],
        "name": spec["name"],
        "label": spec["label"],
        "tex_node_type": spec["tex_node_type"],
        "json_path": str(json_path),
        "cpio_path": str(cpio_path),
        "exists": json_path.is_file() and cpio_path.is_file(),
    }


def load_universal_shader_preset(key_or_type: str, target, position=None, output_dir=None):
    """Load the saved universal shader preset into *target* via `material_networks.load`."""
    from soul_pipeline import material_networks

    entry = get_universal_shader_preset(key_or_type, output_dir=output_dir)
    if entry is None:
        raise ValueError(f"Unknown universal shader preset: {key_or_type!r}")
    json_path = Path(entry["json_path"])
    if not json_path.is_file():
        raise FileNotFoundError(f"Universal shader preset file not found: {json_path}")
    return material_networks.load(json_path, target, position=position)


def export_universal_shader_presets(output_dir=None) -> dict:
    """Build and export all three universal shader presets to `presets/` (JSON + `.cpio`)."""
    import hou
    from soul_pipeline import material_networks

    out_dir = presets_dir(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    stage = hou.node("/stage")
    staging_net = stage.createNode("materiallibrary", "staging_export")
    exported = {}
    try:
        for spec in UNIVERSAL_SHADER_PRESETS:
            subnet = build_universal_shader_subnet(
                staging_net,
                spec["tex_node_type"],
                subnet_name=spec["name"],
            )
            json_path = out_dir / spec["json_filename"]
            cpio_path = out_dir / spec["cpio_filename"]
            material_networks.save([subnet], json_path)
            staging_net.saveItemsToFile((subnet,), str(cpio_path))
            exported[f"{spec['key']}_json"] = str(json_path)
            exported[f"{spec['key']}_cpio"] = str(cpio_path)
        return exported
    finally:
        staging_net.destroy()
