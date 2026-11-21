"""Run in hython: assert actual native snapshot fidelity without source mutation."""
from pathlib import Path
import json
import sys
import tempfile
import hou

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'python3.11libs'))
from soul_asset_browser import node_serializer
from soul_pipeline import material_networks

with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent) as directory:
    root = Path(directory)
    geo = hou.node('/obj').createNode('geo', 'soul_fidelity_source')
    wrangle = geo.createNode('attribwrangle', 'original_wrangle')
    wrangle.parm('snippet').set('s@path = "$LIBX/tex/$F4.exr";\n@P *= chf("amount");')
    group = wrangle.parmTemplateGroup()
    group.append(hou.FloatParmTemplate('amount', 'Amount', 1, default_value=(2.5,)))
    group.append(hou.StringParmTemplate('raw_path', 'Raw Path', 1))
    group.append(hou.RampParmTemplate('gradient', 'Gradient', hou.rampParmType.Color))
    group.append(hou.StringParmTemplate('hidden_path', 'Hidden', 1, is_hidden=True))
    wrangle.setParmTemplateGroup(group)
    literal = '${LIBX}/textures/wood.$F4.exr'
    wrangle.parm('raw_path').set(literal)
    wrangle.parm('hidden_path').set('$OTHER/missing.exr')
    wrangle.parm('amount').setExpression('$F * 0.25', hou.exprLanguage.Hscript)
    ramp = hou.Ramp((hou.rampBasis.Constant, hou.rampBasis.CatmullRom, hou.rampBasis.Linear),
                    (0.0, 0.31, 1.0), ((0.1, 0.2, 0.3), (2.0, 0.4, 0.2), (0.0, 1.0, 0.0)))
    wrangle.parm('gradient').set(ramp)
    cache = root/'unchanged.bgeo.sc'
    hou.Geometry().saveToFile(str(cache))
    cache_before = cache.read_bytes()
    file_node = geo.createNode('file', 'cache_reference')
    file_node.parm('file').set('$LIBX/unchanged.bgeo.sc')
    path = root/'wrangle.json'
    node_serializer.save_nodes([wrangle, file_node], str(path))
    target = hou.node('/obj').createNode('geo', 'soul_fidelity_target')
    added = material_networks.load(str(path), target)
    restored = target.node('original_wrangle')
    assert restored.parm('snippet').unexpandedString() == wrangle.parm('snippet').unexpandedString()
    assert restored.parm('raw_path').unexpandedString() == literal
    assert restored.parm('hidden_path').unexpandedString() == '$OTHER/missing.exr'
    assert restored.parm('amount').expression() == '$F * 0.25'
    actual = restored.parm('gradient').evalAsRamp()
    assert actual.basis() == ramp.basis()
    assert all(abs(a-b) < 1e-6 for a,b in zip(actual.keys(),ramp.keys()))
    assert actual.values() == ramp.values()
    assert target.node('cache_reference').parm('file').unexpandedString() == '$LIBX/unchanged.bgeo.sc'
    assert cache.read_bytes() == cache_before
    usd = root/'untouched.usda'
    usd.write_text('#usda 1.0\ndef Xform "Root" {}\n')
    before = usd.read_bytes()
    stage = hou.node('/stage')
    ref = stage.createNode('reference', 'soul_usd_reference')
    ref.parm('filepath1').set('${LIBX}/untouched.usda')
    node_serializer.save_nodes([ref], str(root/'usd.json'))
    restored_ref = material_networks.load(str(root/'usd.json'), stage)[0]
    assert restored_ref.parm('filepath1').unexpandedString() == '${LIBX}/untouched.usda'
    assert usd.read_bytes() == before
    geo.destroy(); target.destroy(); ref.destroy(); restored_ref.destroy()
print('LIVE_HOUDINI_FIDELITY_OK')
