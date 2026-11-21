"""Licensed HOM verification: replacements and HDA discovery in a temporary library.

Run with hython, or exec this file from Houdini's Python Shell. It creates test
nodes with unique names, deletes them on exit and never edits user definitions.
"""
from pathlib import Path
import json
import os
import sys
import tempfile
import uuid
from unittest.mock import patch
import hou

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'python3.11libs'))
from soul_asset_browser import asset_updates, hda_registry
from soul_pipeline import material_networks

token=uuid.uuid4().hex[:10]
created=[];installed=[]
with tempfile.TemporaryDirectory(prefix='soul-updates-') as directory:
    root=Path(directory);library=root/'library';library.mkdir()
    try:
        geo=hou.node('/obj').createNode('geo','soul_update_test_'+token);created.append(geo)
        subnet=geo.createNode('subnet','source_asset')
        source=root/'source.hda'
        type_name='soul_test::update_'+token+'::1.0'
        hda=subnet.createDigitalAsset(name=type_name,hda_file_name=str(source),description='Soul update test')
        installed.append(str(source))
        target=library/'asset.hda';target.write_bytes(source.read_bytes())
        source_before=source.read_bytes();before=target.read_bytes()
        with patch.object(hda_registry,'_index_path',return_value=str(root/'hda-index.json')):
            errors=hda_registry.startup([{'name':'Test','path':str(library)}],{},budget=1)
            assert not errors,errors
            installed.append(str(target))
            assert os.path.normcase(os.path.normpath(str(target))) in {
                os.path.normcase(os.path.normpath(path)) for path in hou.hda.loadedFiles()}
        hda.allowEditingOfContents()
        marker=hda.createNode('file','UPDATED_MARKER')
        marker.parm('file').set('${LIBX}/geometry/$F4.bgeo.sc')
        result=asset_updates.update([hda],target)
        assert Path(result['backup']).read_bytes()==before
        assert source.read_bytes()==source_before,'Source definition was altered'
        assert not hda.matchesCurrentDefinition(),'The edited scene node was relocked'
        assert not hda_registry.install_paths([str(target)],force_reload=True)
        target_definition=next(d for d in hou.hda.definitionsInFile(str(target)) if d.nodeTypeName()==type_name)
        target_definition.setIsPreferred(True)
        new=geo.createNode(type_name,'restored_asset')
        assert new.node('UPDATED_MARKER').parm('file').unexpandedString()=='${LIBX}/geometry/$F4.bgeo.sc'

        material=hou.node('/mat').createNode('subnet','soul_shader_'+token);created.append(material)
        group=material.parmTemplateGroup();group.append(hou.StringParmTemplate('raw_file','Raw File',1));material.setParmTemplateGroup(group)
        material.parm('raw_file').set('$LIBX/old.exr')
        asset=library/'material.json'
        initial=material_networks.save([material],asset);previous=asset.read_bytes()
        material.parm('raw_file').set('${LIBX}/edited textures/$F4.exr')
        asset_updates.update([material],asset)
        updated=json.loads(asset.read_text())
        assert updated['soul_asset_id']==initial['soul_asset_id'] and updated['revision']==2
        imported=material_networks.load(asset,hou.node('/mat'));created.extend(imported)
        assert imported[0].parm('raw_file').unexpandedString()=='${LIBX}/edited textures/$F4.exr'
        assert list(library.glob('*.json'))==[asset]
        print('LIVE_UPDATE_AND_HDA_DISCOVERY_OK')
    finally:
        for node in reversed(created):
            try:node.destroy()
            except hou.Error:pass
        for path in reversed(installed):
            try:hou.hda.uninstallFile(path,change_oplibraries_file=False)
            except hou.Error:pass
