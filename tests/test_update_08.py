import ast
import contextlib
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'python3.11libs'))
from soul_asset_browser import library_paths as lp
from soul_asset_browser.libraries.base import AssetEntry


def method(file,name):
    source=ast.parse((ROOT/'python3.11libs/soul_asset_browser'/file).read_text(encoding='utf-8'))
    return next(n for n in ast.walk(source) if isinstance(n,ast.FunctionDef) and n.name==name)


class LibraryPathTests(unittest.TestCase):
    def test_two_machines_share_variable_but_keep_local_roots(self):
        with tempfile.TemporaryDirectory(dir=ROOT/'tests') as folder:
            home=str(Path(folder)/'home');studio=str(Path(folder)/'studio')
            entry={'name':'Library X','path':home}
            with patch.object(lp.machine_config,'load',return_value={}),patch.object(lp.asset_root,'name_conflict',return_value=False):
                shared,cfg=lp.configure(entry,'LIBX',use_relative=True,entries=[entry])
            self.assertEqual(shared['path'],'$LIBX')
            self.assertEqual(cfg['library_variable_roots']['LIBX'],home)
            studio_cfg={'library_variable_roots':{'LIBX':studio}}
            self.assertEqual(lp.root(shared,studio_cfg),studio)
            with patch.object(lp.machine_config,'load',return_value=studio_cfg):
                self.assertEqual(lp.path_roots([shared]),[('$LIBX',studio)])
                absolute=dict(shared,use_relative_paths=False)
                self.assertEqual(lp.path_roots([absolute]),[(studio,studio)])

    def test_protected_names_and_duplicate_variables_are_rejected(self):
        with tempfile.TemporaryDirectory(dir=ROOT/'tests') as root:
            entry={'name':'X','path':root}
            with patch.object(lp.machine_config,'load',return_value={}),patch.object(lp.asset_root,'name_conflict',return_value=False):
                for name in ('HOME','PATH','TEMP','HOUDINI_PATH','bad name'):
                    with self.assertRaises(ValueError):lp.configure(entry,name,entries=[entry])
                with self.assertRaises(ValueError):
                    lp.configure(entry,'LIBX',entries=[entry,{'variable':'libx'}])

    def test_relative_mode_changes_serialized_path_and_import_reference(self):
        with tempfile.TemporaryDirectory(dir=ROOT/'tests') as root:
            entry={'path':root,'variable':'LIBX','use_relative_paths':True}
            cfg={'library_variable_roots':{'LIBX':root}}
            with patch.object(lp.machine_config,'load',return_value=cfg),patch.object(lp.asset_root,'name_conflict',return_value=False):
                updated,_=lp.configure(entry,'LIBX',use_relative=False,entries=[entry])
                self.assertEqual(updated['path'],root.replace('\\','/'))
                self.assertFalse(lp.relative(updated))
                namespace={'os':os,'hou':types.SimpleNamespace(text=types.SimpleNamespace(expandString=lambda text:root)),
                           '_to_relative_path':lambda path,**kwargs:'$GENERIC/wrong'}
                exec(compile(ast.Module(body=[method('asset_loader.py','_relativize')],type_ignores=[]),'<resolver>','exec'),namespace)
                loader=types.SimpleNamespace(_extra_roots=lp.path_roots([entry]))
                asset=str(Path(root)/'HDRIs/studio.exr')
                self.assertEqual(namespace['_relativize'](loader,asset,allow_spaces=True),'$LIBX/HDRIs/studio.exr')
                loader._extra_roots=lp.path_roots([updated])
                self.assertEqual(namespace['_relativize'](loader,asset,allow_spaces=True),asset.replace('\\','/'))

    def test_library_mode_overrides_generic_import_preference(self):
        namespace={'os':os}
        exec(compile(ast.Module(body=[method('asset_loader.py','_library_use_absolute')],type_ignores=[]),'<policy>','exec'),namespace)
        with tempfile.TemporaryDirectory(dir=ROOT/'tests') as folder:
            entry=types.SimpleNamespace(folder_path=str(Path(folder)/'Models'),metadata={})
            loader=types.SimpleNamespace(_extra_roots=[('$LIBX',folder)])
            self.assertFalse(namespace['_library_use_absolute'](loader,entry,True))
            loader._extra_roots=[(folder,folder)]
            self.assertTrue(namespace['_library_use_absolute'](loader,entry,False))

    def test_binding_registration_uses_houdini_env_writer(self):
        calls=[]
        with tempfile.TemporaryDirectory(dir=ROOT/'tests') as root,patch.object(lp.machine_config,'_env_put',side_effect=lambda *args:calls.append(args)):
            lp.install([{'path':'$LIBX','variable':'LIBX'}],{'library_variable_roots':{'LIBX':root}})
            self.assertEqual(calls,[('LIBX',root)])


class ExactStringTests(unittest.TestCase):
    def test_legacy_serializer_never_evaluates_string_values(self):
        class OperationFailed(Exception):pass
        template=types.SimpleNamespace(type=lambda:'String',isHidden=lambda:False,defaultValue=lambda:('',))
        class Parm:
            def name(self):return 'file'
            def parmTemplate(self):return template
            def tuple(self):return [self]
            def expression(self):raise OperationFailed()
            def eval(self):raise AssertionError('Raw strings must not be evaluated')
            def unexpandedString(self):return '$LIBX/Textures/`chs("../name")`.exr'
        namespace={'hou':types.SimpleNamespace(OperationFailed=OperationFailed,parmTemplateType=types.SimpleNamespace(String='String',Ramp='Ramp')),
                   'contextlib':contextlib,'_is_path_parm':lambda pt:True}
        exec(compile(ast.Module(body=[method('node_serializer.py','_serialize_parms')],type_ignores=[]),'<serializer>','exec'),namespace)
        result=namespace['_serialize_parms'](types.SimpleNamespace(parms=lambda:[Parm()]))
        self.assertEqual(result[0]['value'],'$LIBX/Textures/`chs("../name")`.exr')

    def test_imported_saved_networks_are_not_rerooted(self):
        namespace={}
        exec(compile(ast.Module(body=[method('asset_loader.py','_reroot_serialized_textures')],type_ignores=[]),'<preservation>','exec'),namespace)
        namespace['_reroot_serialized_textures'](object(),object(),True,'$LIBX')


class HdriDropTests(unittest.TestCase):
    def loader(self,target=None):
        category=object();created=[];writes=[]
        class Node:
            def __init__(self,kind):self.kind=kind;self.position=None
            def type(self):return types.SimpleNamespace(name=lambda:self.kind)
            def parent(self):return network
            def parm(self,name):
                return types.SimpleNamespace(set=lambda value:writes.append((self,name,value))) if name=='xn__inputstexturefile_r3ah' else None
            def setPosition(self,pos):self.position=pos
        def create(kind,name):
            n=Node(kind);created.append(n);return n
        network=types.SimpleNamespace(childTypeCategory=lambda:category,createNode=create)
        selected=Node('domelight')
        hou=types.SimpleNamespace(lopNodeTypeCategory=lambda:category,selectedNodes=lambda:[selected],
              undos=types.SimpleNamespace(group=lambda label:contextlib.nullcontext()))
        methods=[method('asset_loader.py',name) for name in ('_load_hdri','_set_hdri_texture_only')]
        cls=ast.ClassDef(name='Loader',bases=[],keywords=[],body=methods,decorator_list=[])
        namespace={'MaterialBuilder':types.SimpleNamespace(suspend_viewport_updates=lambda f:f),'hou':hou,'AssetEntry':AssetEntry,'_network_editor_pwd':lambda:network,
                   '_detect_matnet_context':lambda *args:None,'_safe_node_name':lambda name:name}
        exec(compile(ast.fix_missing_locations(ast.Module(body=[cls],type_ignores=[])),'<HDRI drop>','exec'),namespace)
        loader=namespace['Loader']();loader._drop_light_target=selected if target else None
        loader._relativize=lambda path,**kwargs:'$LIBX/HDRIs/studio.exr'
        loader._drop_pos_in_network=lambda:(12,8)
        loader._assign_file_to_selected_light=lambda path:self.fail('Selection must not route Solaris drops')
        return loader,created,writes,selected

    def test_empty_space_creates_unconnected_dome_at_cursor(self):
        loader,created,writes,selected=self.loader()
        loader._load_hdri(AssetEntry('studio','hdri','/',metadata={'file':'studio.exr'}),'Karma')
        self.assertEqual(len(created),1)
        self.assertEqual(created[0].kind,'domelight')
        self.assertEqual(created[0].position,(12,8))
        self.assertEqual(writes,[(created[0],'xn__inputstexturefile_r3ah','$LIBX/HDRIs/studio.exr')])

    def test_drop_on_dome_changes_only_texture(self):
        loader,created,writes,selected=self.loader(target=True)
        loader._load_hdri(AssetEntry('studio','hdri','/',metadata={'file':'studio.exr'}),'Karma')
        self.assertFalse(created)
        self.assertEqual(writes,[(selected,'xn__inputstexturefile_r3ah','$LIBX/HDRIs/studio.exr')])
        self.assertIsNone(selected.position)

    def test_drop_on_non_light_creates_dome(self):
        loader,created,writes,selected=self.loader(target=True)
        selected.kind='transform'
        loader._load_hdri(AssetEntry('studio','hdri','/',metadata={'file':'studio.exr'}),'Karma')
        self.assertEqual(len(created),1)
        self.assertTrue(all(node is not selected for node,_,_ in writes))


if __name__=='__main__':unittest.main()
