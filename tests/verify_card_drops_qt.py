"""Real Qt viewport events + controlled HOM/files, runnable without a Houdini license."""
from pathlib import Path
import ast
import contextlib
import json
import os
import sys
import tempfile
import types

ROOT=Path(__file__).resolve().parents[1]
runtime=Path(sys.executable).resolve().parents[1]
if os.name=='nt' and (runtime/'bin').is_dir():
    dll=os.add_dll_directory(str(runtime/'bin'))
sys.path.insert(0,str(Path(sys.executable).parent/'lib/site-packages-forced'))
sys.path.insert(0,str(ROOT/'python3.11libs'))
sys.path.insert(0,str(ROOT/'tests'))
os.environ['QT_QPA_PLATFORM']='offscreen'
from PySide6 import QtCore, QtGui, QtWidgets

if 'hou' in sys.modules and hasattr(sys.modules['hou'], 'applicationVersion'):
    raise RuntimeError('Run this controlled Qt test in standalone Python. Inside Houdini use verify_updates_in_houdini.py.')

app=QtWidgets.QApplication([])
lookup={};loaded=[];messages=[];refreshed=[]
hou=types.ModuleType('hou')
hou.qt=types.SimpleNamespace(mimeType=types.SimpleNamespace(nodePath='application/x-houdini-nodepath'),mainWindow=lambda:None)
hou.node=lambda path:lookup.get(path)
hou.getenv=lambda name:os.environ.get(name)
hou.isUIAvailable=lambda:False
hou.applicationVersionString=lambda:'controlled Qt test'
hou.OperationFailed=RuntimeError
hou.severityType=types.SimpleNamespace(Warning='warning',Error='error')
hou.ui=types.SimpleNamespace(displayMessage=lambda *a,**k:messages.append(a[0]) or 0,setStatusMessage=lambda text:messages.append(text))
sys.modules['hou']=hou
loader=types.ModuleType('soul_asset_browser.asset_loader');loader._to_relative_path=lambda value,**kwargs:value
sys.modules[loader.__name__]=loader

from soul_asset_browser.asset_grid import AssetGridWidget, _USER_ROLE
from soul_asset_browser.libraries.base import AssetEntry
from soul_pipeline import material_networks
from test_material_networks import Parent, Node
from test_asset_updates import FakeDefinition


def drop(view,point,paths):
    mime=QtCore.QMimeData();mime.setData(hou.qt.mimeType.nodePath,'\t'.join(paths).encode('utf-8'))
    args=(QtCore.Qt.CopyAction,mime,QtCore.Qt.LeftButton,QtCore.Qt.NoModifier)
    enter=QtGui.QDragEnterEvent(point,*args)
    QtWidgets.QApplication.sendEvent(view,enter)
    assert enter.isAccepted(),'Viewport rejected Houdini node drag'
    move=QtGui.QDragMoveEvent(point,*args)
    QtWidgets.QApplication.sendEvent(view,move)
    assert move.isAccepted(),'Viewport rejected node drag move'
    event=QtGui.QDropEvent(QtCore.QPointF(point),*args)
    QtWidgets.QApplication.sendEvent(view,event)
    assert event.isAccepted(),'Viewport rejected node drop'


with tempfile.TemporaryDirectory(dir=ROOT/'tests') as folder:
    directory=Path(folder)
    parent=Parent();parent.payload=b'original native shader payload'
    parent.saveItemsToFile=lambda nodes,path,**kwargs:Path(path).write_bytes(parent.payload)
    shader=Node(parent,'renamed_shader')
    shader_path=directory/'saved-material.json'
    material_networks.save([shader],shader_path)
    previous=shader_path.read_bytes();identifier=json.loads(previous)['soul_asset_id']
    parent.payload=b'edited native shader payload ${LIBX}/textures/$F4.exr'
    lookup['/mat/edited']=shader
    hda_path=directory/'saved-hda.hda'
    hda_path.write_text(json.dumps({'studio::asset::1.0':'original contents','studio::other::1.0':'unchanged'}))
    definition=FakeDefinition('studio::asset::1.0','edited contents')
    hda=types.SimpleNamespace(type=lambda:types.SimpleNamespace(definition=lambda:definition),matchesCurrentDefinition=lambda:False)
    lookup['/obj/edited']=hda
    def definitions(path):return [FakeDefinition(key,value) for key,value in json.loads(Path(path).read_text()).items()]
    hou.hda=types.SimpleNamespace(definitionsInFile=definitions,loadedFiles=lambda:tuple(loaded),
        installFile=lambda path,**kwargs:loaded.append(path),reloadFile=lambda path:refreshed.append(path))
    cards=[AssetEntry(name='Material',asset_type='node_tree',folder_path=folder,metadata={'file':str(shader_path)}),
           AssetEntry(name='HDA',asset_type='node_tree',folder_path=folder,metadata={'file':str(hda_path),'hda_library':True})]
    grid=AssetGridWidget();grid.resize(800,600);grid.set_assets(cards);grid.show()
    app.processEvents();grid._list.doItemsLayout();app.processEvents()
    changes=[];releases=[];new_saves=[]
    panel=types.SimpleNamespace(_is_user_lib_path=lambda path:True,_is_under_readonly_lib=lambda path:False,
        _reserve_cap_saves=lambda paths:True,_network_asset_changed=lambda entry:changes.append(entry))
    text=(ROOT/'python3.11libs/soul_asset_browser/main_panel.py').read_text(encoding='utf-8')
    method=next(n for n in ast.walk(ast.parse(text)) if isinstance(n,ast.FunctionDef) and n.name=='_update_material_asset')
    namespace={'__package__':'soul_asset_browser','usd_catalog':types.SimpleNamespace(release_failed_cap_saves=lambda paths:releases.append(paths))}
    exec(compile(ast.Module(body=[method],type_ignores=[]),'<card update>','exec'),namespace)
    grid.ne_nodes_update_requested.connect(lambda nodes,entry:namespace[method.name](panel,nodes,entry))
    grid.ne_nodes_dropped.connect(lambda nodes:new_saves.append(nodes))
    material_item=next(grid._list.item(i) for i in range(grid._list.count()) if grid._list.item(i).data(_USER_ROLE) is cards[0])
    hda_item=next(grid._list.item(i) for i in range(grid._list.count()) if grid._list.item(i).data(_USER_ROLE) is cards[1])
    # Selection deliberately differs from the drop target.
    grid._list.setCurrentItem(hda_item)
    point=grid._list.visualItemRect(material_item).center()
    drop(grid._list.viewport(),point,['/mat/edited'])
    assert changes==[cards[0]],'Updated the selected card instead of the hovered card'
    data=json.loads(shader_path.read_text());assert data['revision']==2
    assert data['soul_asset_id']==identifier
    assert len(list(directory.glob('*.json')))==1,'Drop created another material asset'
    assert new_saves==[]
    grid._list.setCurrentItem(material_item)
    point=grid._list.visualItemRect(hda_item).center()
    drop(grid._list.viewport(),point,['/obj/edited'])
    assert changes==cards,'The HDA target was not updated exactly once'
    assert json.loads(hda_path.read_text())=={'studio::asset::1.0':'edited contents','studio::other::1.0':'unchanged'}
    assert str(hda_path) in loaded,'Houdini did not receive the updated HDA library'
    assert len(releases)==2
    empty=QtCore.QPoint(grid._list.viewport().width()-5,grid._list.viewport().height()-5)
    assert grid._list.itemAt(empty) is None
    drop(grid._list.viewport(),empty,['/mat/edited'])
    assert len(new_saves)==1 and changes==cards,'Empty space was mistaken for an update target'
    assert not any('Could not' in text for text in messages),messages
    grid.close();app.processEvents()
print('Qt viewport integration passed: shader and HDA card replacement, hovered target, identity, exact-once updates, HDA registration, empty-space save routing.')
