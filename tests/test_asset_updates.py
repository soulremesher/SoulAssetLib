import ast
import base64
import contextlib
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'python3.11libs'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from soul_asset_browser import asset_updates as updates, hda_registry as registry, hda_assets
from soul_asset_browser.libraries.base import AssetEntry
from soul_pipeline import material_networks
from test_material_networks import Parent, Node


class SnapshotUpdateTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory(dir=ROOT/'tests');self.addCleanup(temp.cleanup)
        self.path=Path(temp.name)/'existing-card.json'
        self.parent=Parent()
        self.parent.childTypeCategory=lambda:types.SimpleNamespace(name=lambda:'Sop')
        self.node=Node(self.parent,'renamed_edited_hda')
        self.node.type=lambda:types.SimpleNamespace(name=lambda:'studio::asset::1.0',category=lambda:types.SimpleNamespace(name=lambda:'Sop'))
        self.node.parms=lambda:self.fail('Update must not inspect/evaluate parameter strings')
        self.node.values={'file':'${LIBX}/maps/$F4.exr','code':'s@p = "$LIBX";','expression':'ch("../control/amount")'}
        def capture(nodes,path,**kwargs):
            Path(path).write_bytes(json.dumps(self.node.values).encode('utf-8'))
        self.parent.saveItemsToFile=capture
        hou=types.SimpleNamespace(applicationVersionString=lambda:'test')
        patcher=patch.dict(sys.modules,{'hou':hou});patcher.start();self.addCleanup(patcher.stop)
        material_networks.save([self.node],self.path,material_only=False)

    def test_edited_hda_snapshot_replaces_same_card_and_preserves_identity(self):
        previous=self.path.read_bytes();old=json.loads(previous)
        self.node.values['file']='${LIBX}/new maps/$F4.exr'
        result=updates.update([self.node],self.path)
        data=json.loads(self.path.read_text())
        self.assertEqual(result['revision'],2)
        self.assertEqual(data['soul_asset_id'],old['soul_asset_id'])
        self.assertEqual(Path(result['backup']).read_bytes(),previous)
        self.assertEqual(json.loads(base64.b64decode(data['payload_base64'])),self.node.values)
        self.assertEqual(list(self.path.parent.glob('*.json')),[self.path])
        self.assertFalse(data['root_material_flag'])

    def test_wrong_network_category_cannot_replace_existing_snapshot(self):
        previous=self.path.read_bytes()
        self.parent.childTypeCategory=lambda:types.SimpleNamespace(name=lambda:'Lop')
        with self.assertRaisesRegex(ValueError,'category'):updates.update([self.node],self.path)
        self.assertEqual(self.path.read_bytes(),previous)

    def test_empty_drop_and_invalid_asset_leave_file_unchanged(self):
        previous=self.path.read_bytes()
        with self.assertRaises(ValueError):updates.update([],self.path)
        self.assertEqual(self.path.read_bytes(),previous)


class FakeDefinition:
    def __init__(self,key,payload='new contents'):
        self.key,self.payload,self.saved,self.preferred=key,payload,[],False
    def nodeTypeName(self):return self.key
    def nodeTypeCategory(self):return types.SimpleNamespace(name=lambda:'Sop')
    def save(self,path,template_node,create_backup):
        self.saved.append((path,template_node,create_backup))
        data=json.loads(Path(path).read_text())
        data[self.key]=self.payload
        Path(path).write_text(json.dumps(data))
    def setIsPreferred(self,value):self.preferred=value


class HdaUpdateTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory(dir=ROOT/'tests');self.addCleanup(temp.cleanup)
        self.path=Path(temp.name)/'original.hda'
        self.path.write_text(json.dumps({'studio::asset::1.0':'original contents','studio::other::1.0':'untouched section'}))
        self.definition=FakeDefinition('studio::asset::1.0')
        self.node=types.SimpleNamespace(type=lambda:types.SimpleNamespace(definition=lambda:self.definition),matchesCurrentDefinition=lambda:False)
        def definitions(path):return [FakeDefinition(key,value) for key,value in json.loads(Path(path).read_text()).items()]
        self.hou=types.SimpleNamespace(hda=types.SimpleNamespace(definitionsInFile=definitions))
        patcher=patch.dict(sys.modules,{'hou':self.hou});patcher.start();self.addCleanup(patcher.stop)

    def test_hda_update_preserves_other_definitions_and_exact_backup(self):
        before=self.path.read_bytes()
        result=updates.update([self.node],self.path)
        data=json.loads(self.path.read_text())
        self.assertEqual(data['studio::asset::1.0'],'new contents')
        self.assertEqual(data['studio::other::1.0'],'untouched section')
        self.assertEqual(Path(result['backup']).read_bytes(),before)
        self.assertIs(self.definition.saved[0][1],self.node)
        self.assertFalse(self.definition.saved[0][2])
        self.assertNotEqual(Path(self.definition.saved[0][0]),self.path)
        self.assertEqual(list(self.path.parent.glob('*.hda')),[self.path])

    def test_hda_replacement_keeps_existing_library_card_identity(self):
        from soul_asset_browser.asset_identity import IdentityStore
        from soul_asset_browser.project_collections import asset_key
        store=IdentityStore(self.path.parent/'ids.sqlite3')
        def entry():return AssetEntry(name='Asset',asset_type='node_tree',folder_path=str(self.path.parent),metadata={'file':str(self.path),'hda_library':True})
        before=entry();store.assign([before])
        updates.update([self.node],self.path)
        after=entry();store.assign([after])
        self.assertEqual(asset_key(before),asset_key(after))

    def test_locked_instance_copies_definition_without_unlocking_scene_node(self):
        self.node.matchesCurrentDefinition=lambda:True
        updates.update([self.node],self.path)
        self.assertIsNone(self.definition.saved[0][1])

    def test_different_hda_type_is_rejected_without_overwrite(self):
        before=self.path.read_bytes();self.definition.key='unrelated::type::1.0'
        with self.assertRaisesRegex(ValueError,'do not match'):updates.update([self.node],self.path)
        self.assertEqual(self.path.read_bytes(),before)
        self.assertEqual(self.definition.saved,[])

    def test_failed_hda_save_does_not_replace_original(self):
        before=self.path.read_bytes()
        with patch.object(self.definition,'save',side_effect=RuntimeError('capture failed')):
            with self.assertRaises(RuntimeError):updates.update([self.node],self.path)
        self.assertEqual(self.path.read_bytes(),before)

    def test_concurrent_hda_edit_is_not_overwritten(self):
        original=self.definition.save
        def concurrent(*args,**kwargs):
            original(*args,**kwargs);self.path.write_bytes(b'externally changed')
        with patch.object(self.definition,'save',side_effect=concurrent):
            with self.assertRaisesRegex(ValueError,'changed while saving'):updates.update([self.node],self.path)
        self.assertEqual(self.path.read_bytes(),b'externally changed')

    def test_multi_node_drop_cannot_replace_single_hda_file(self):
        before=self.path.read_bytes()
        with self.assertRaisesRegex(ValueError,'exactly one'):updates.update([self.node,self.node],self.path)
        self.assertEqual(self.path.read_bytes(),before)


class RegistryTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory(dir=ROOT/'tests');self.addCleanup(temp.cleanup)
        self.directory=Path(temp.name);self.root=self.directory/'assets';self.root.mkdir()
        self.index=self.directory/'registry.json';self.calls=[];self.loaded=[]
        def install(path,**kwargs):
            self.assertIs(threading.current_thread(),threading.main_thread())
            self.calls.append(('install',path,kwargs));self.loaded.append(path)
        hou=types.SimpleNamespace(hda=types.SimpleNamespace(loadedFiles=lambda:tuple(self.loaded),installFile=install,reloadFile=lambda path:self.calls.append(('reload',path))))
        for patcher in (patch.object(registry,'_index_path',return_value=str(self.index)),patch.dict(registry._installed,{},clear=True),patch.dict(sys.modules,{'hou':hou})):
            patcher.start();self.addCleanup(patcher.stop)
        self.libs=[{'name':'Assets','path':str(self.root)}]

    def test_scan_registers_nested_hdas_without_environment_changes_and_reloads_edits(self):
        nested=self.root/'rigs';nested.mkdir();path=nested/'asset.hda';path.write_bytes(b'hda')
        entry=AssetEntry(name='Asset',asset_type='node_tree',folder_path=str(nested),metadata={'file':str(path),'hda_library':True})
        before=dict(os.environ)
        registry.register_entries([entry],self.libs,{})
        self.assertEqual(self.calls,[('install',str(path),{'change_oplibraries_file':False})])
        self.assertEqual(json.loads(self.index.read_text()),{'library:Assets':['rigs/asset.hda']})
        registry.register_entries([entry],self.libs,{})
        self.assertEqual(len(self.calls),1)
        path.write_bytes(b'changed definition')
        registry.register_entries([entry],self.libs,{})
        self.assertEqual(self.calls[-1],('reload',str(path)))
        self.assertEqual(dict(os.environ),before)

    def test_startup_discovers_new_nested_hda_without_open_browser(self):
        nested=self.root/'subdir'/'rigs';nested.mkdir(parents=True);path=nested/'asset.hda';path.write_bytes(b'hda')
        self.assertEqual(registry.startup(self.libs,{},budget=0.5),{})
        self.assertEqual(self.calls[0][1],str(path))
        self.assertEqual(json.loads(self.index.read_text()),{'library:Assets':['subdir/rigs/asset.hda']})

    def test_cached_paths_rebind_to_another_machine_library_root(self):
        path=self.root/'asset.hda';path.write_bytes(b'hda')
        self.index.write_text(json.dumps({'variable:LIBX':['asset.hda','../not-allowed.hda']}))
        registry.startup([{'name':'Assets','path':'$LIBX','variable':'LIBX'}],{'library_variable_roots':{'LIBX':str(self.root)}},budget=0.5)
        self.assertEqual([call[1] for call in self.calls],[str(path)])

    def test_disabled_and_removed_libraries_are_not_installed(self):
        (self.root/'asset.hda').write_bytes(b'hda')
        self.index.write_text(json.dumps({'library:Assets':['asset.hda']}))
        registry.startup(self.libs,{'disabled_libraries':['Assets']})
        registry.startup([],{})
        self.assertEqual(self.calls,[])

    def test_startup_honors_file_folder_and_machine_skip_rules(self):
        for relative in ('keep.hda','ignore_me.hda','old/old.hda','skipped/skip.hda'):
            path=self.root/relative;path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(b'hda')
        self.libs[0].update(ignore='ignore_*',ignore_dirs='old')
        cfg={'skipped_dirs':{'Assets':['skipped']}}
        registry.startup(self.libs,cfg,budget=0.5)
        self.assertEqual([call[1] for call in self.calls],[str(self.root/'keep.hda')])

    def test_stalled_startup_walk_does_not_block_the_houdini_main_thread(self):
        release=threading.Event()
        def slow_walk(*args,**kwargs):
            release.wait(1)
            return iter(())
        try:
            with patch.object(registry.os,'walk',side_effect=slow_walk):
                start=time.monotonic();registry.startup(self.libs,{},budget=0.02)
                self.assertLess(time.monotonic()-start,0.3)
        finally:release.set()
        self.assertEqual(self.calls,[])

    def test_registration_errors_do_not_prevent_other_hdas_loading(self):
        first=self.root/'first.hda';first.write_bytes(b'hda')
        second=self.root/'second.hda';second.write_bytes(b'hda')
        import hou
        original=hou.hda.installFile
        def fail_first(path,**kwargs):
            if path==str(first):raise RuntimeError('invalid HDA')
            original(path,**kwargs)
        with patch.object(hou.hda,'installFile',side_effect=fail_first):errors=registry.install_paths([str(first),str(second)])
        self.assertIn(str(first),errors)
        self.assertEqual(self.calls[0][1],str(second))

    def test_install_is_rejected_off_main_thread(self):
        errors=[]
        def worker():
            try:registry.install_paths([])
            except RuntimeError as error:errors.append(str(error))
        thread=threading.Thread(target=worker);thread.start();thread.join()
        self.assertEqual(len(errors),1)

    def test_automatic_registration_does_not_hydrate_cloud_only_hda(self):
        path=self.root/'cloud.hda';path.write_bytes(b'placeholder')
        with patch('soul_asset_browser.fs_utils.skip_heavy_online_only',return_value=True):
            self.assertEqual(registry.install_paths([str(path)]),{})
        self.assertEqual(self.calls,[])


class CardHandlerTests(unittest.TestCase):
    def test_loading_an_hda_card_prefers_that_files_definition_before_creation(self):
        category=object();preferred=[];node=object()
        definition=types.SimpleNamespace(nodeTypeCategory=lambda:category,nodeTypeName=lambda:'studio::asset::1.0',setIsPreferred=lambda value:preferred.append(value))
        def create(name):
            self.assertEqual(preferred,[True])
            self.assertEqual(name,'studio::asset::1.0')
            return node
        parent=types.SimpleNamespace(childTypeCategory=lambda:category,createNode=create)
        hou=types.SimpleNamespace(hda=types.SimpleNamespace(definitionsInFile=lambda path:[definition],installFile=lambda *a,**k:None))
        with patch.dict(sys.modules,{'hou':hou}):
            self.assertIs(hda_assets.load('chosen-library.hda',parent),node)

    def test_readonly_and_cancelled_updates_never_write(self):
        text=(ROOT/'python3.11libs/soul_asset_browser/main_panel.py').read_text(encoding='utf-8')
        method=next(n for n in ast.walk(ast.parse(text)) if isinstance(n,ast.FunctionDef) and n.name=='_update_material_asset')
        namespace={'__package__':'soul_asset_browser'}
        exec(compile(ast.Module(body=[method],type_ignores=[]),'<card update>','exec'),namespace)
        entry=types.SimpleNamespace(asset_type='node_tree',name='Existing',metadata={'file':'existing.json'})
        panel=types.SimpleNamespace(_is_user_lib_path=lambda path:True,_is_under_readonly_lib=lambda path:True)
        hou=types.SimpleNamespace(OperationFailed=RuntimeError,ui=types.SimpleNamespace(displayMessage=lambda *a,**kw:1),severityType=types.SimpleNamespace(Warning='warning'))
        with patch.dict(sys.modules,{'hou':hou}),patch.object(updates,'update') as write,patch.object(updates,'validate',return_value='network') as validate:
            namespace[method.name](panel,[object()],entry)
            validate.assert_not_called();write.assert_not_called()
            panel._is_under_readonly_lib=lambda path:False
            namespace[method.name](panel,[object()],entry)
            validate.assert_called_once();write.assert_not_called()


if __name__=='__main__':unittest.main()
