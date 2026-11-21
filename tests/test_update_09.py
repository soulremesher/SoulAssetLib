import ast
import contextlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'python3.11libs'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from soul_asset_browser import machine_config as mc, library_paths as lp, hda_assets
from soul_asset_browser.libraries.generic import GenericLibraryProvider
from soul_asset_browser import polyhaven as ph
from test_polyhaven import record, Transport
from test_material_networks import Parent, Node
from soul_pipeline import material_networks


class VariableTests(unittest.TestCase):
    def test_new_library_starts_as_absolute_path_without_variable(self):
        source=(ROOT/'python3.11libs/soul_asset_browser/main_panel.py').read_text(encoding='utf-8')
        method=next(n for n in ast.walk(ast.parse(source)) if isinstance(n,ast.FunctionDef) and n.name=='_add_user_lib_from_path')
        namespace={'os':os}
        exec(compile(ast.Module(body=[method],type_ignores=[]),'<add library>','exec'),namespace)
        panel=types.SimpleNamespace(_user_libs=[],_favorites=set(),_expand_path=lambda p:p,
            _unique_lib_name=lambda name:name,_insert_lib_row=lambda e:None,
            _save_user_libs_config=lambda:True,_load_libraries=lambda:None,
            _push_lib_config_undo=lambda *a:None,
            _lib_table=types.SimpleNamespace(rowCount=lambda:1,setCurrentCell=lambda *a:None))
        with tempfile.TemporaryDirectory(dir=ROOT/'tests') as folder:
            namespace[method.name](panel,folder)
            entry=panel._user_libs[0]
            self.assertEqual(entry['path'],folder.replace('\\','/'))
            self.assertFalse(entry['use_relative_paths'])
            self.assertNotIn('variable',entry)

    def test_removed_library_variable_is_released_but_external_edits_survive(self):
        with patch.dict(os.environ,{},clear=True),patch.dict(mc._written_variables,{},clear=True),patch.dict(sys.modules,{'hou':None}):
            mc._env_put('LIBX','D:/Assets')
            mc.release_unused_variables(set())
            self.assertNotIn('LIBX',os.environ)
            mc._env_put('LIBX','D:/Assets')
            os.environ['LIBX']='E:/External'
            mc.release_unused_variables(set())
            self.assertEqual(os.environ['LIBX'],'E:/External')

    def test_only_explicit_library_bindings_are_exported(self):
        calls=[]
        cfg={'SOULASSETLIB_ASSETS':'X:/Old', 'SOULASSETLIB_ASSETS_REMOTE':'Z:/Old',
             'SOULASSETLIB_ONDEMAND_CACHE':'1', 'SOULASSETLIB_TRUST_CLOUD_CACHE':'1',
             'managed_asset_variables':{'OLD':'X:/Old'}, 'library_variable_roots':{'LIBX':'D:/Assets'}}
        with patch.object(mc,'_env_put',side_effect=lambda *args:calls.append(args)),patch.dict(mc._options,{},clear=True):
            mc.apply_env(cfg)
            self.assertEqual(calls,[('LIBX','D:/Assets')])
            self.assertEqual(mc._env_get('SOULASSETLIB_ONDEMAND_CACHE'),'1')

    def test_configuration_cache_avoids_reparsing_and_is_not_mutable_by_callers(self):
        with tempfile.TemporaryDirectory(dir=ROOT/'tests') as directory:
            path=Path(directory)/'machine.json';path.write_text('{"libraries": ["original"]}')
            with patch.object(mc,'machine_json_path',return_value=str(path)),patch.object(mc,'_load_uncached',wraps=mc._load_uncached) as read:
                first=mc.load();first['libraries'].append('mutation')
                self.assertEqual(mc.load()['libraries'],['original'])
                self.assertEqual(read.call_count,1)
                self.assertTrue(mc.save({'libraries':['saved']}))
                self.assertEqual(mc.load()['libraries'],['saved'])
                path.write_text('{"libraries": ["external replacement"]}')
                self.assertEqual(mc.load()['libraries'],['external replacement'])

    def test_renaming_or_clearing_library_variable_removes_old_binding(self):
        with tempfile.TemporaryDirectory(dir=ROOT/'tests') as folder:
            entry={'path':folder,'variable':'OLD'}
            cfg={'library_variable_roots':{'OLD':folder},'managed_asset_variables':{'OLD':folder}}
            with patch.object(mc,'load',return_value=cfg),patch.object(lp.asset_root,'name_conflict',return_value=False):
                updated,saved=lp.configure(entry,'NEW',entries=[entry])
                self.assertNotIn('OLD',saved['library_variable_roots'])
                self.assertIn('NEW',saved['library_variable_roots'])

    def test_reader_startup_does_not_load_tls_or_http_stack(self):
        code="import sys; ssl_before = 'ssl' in sys.modules; sys.path.insert(0,sys.argv[1]); import soul_asset_browser.libraries.generic; assert 'soul_asset_browser.polyhaven' not in sys.modules; assert ('ssl' in sys.modules) == ssl_before"
        result=subprocess.run([sys.executable,'-c',code,str(ROOT/'python3.11libs')],capture_output=True,text=True,timeout=20)
        self.assertEqual(result.returncode,0,result.stderr)


class FlatDownloadTests(unittest.TestCase):
    def download(self,root,name,kind=0):
        item=ph._file(record(name+'.exr'),channel='basecolor' if kind==1 else '')
        client=ph.Client(opener=Transport({item.url:b'asset-data'}))
        option=ph.Option('1k','EXR',(item,),item.path if kind==0 else '')
        ph.download(client,name,{'type':kind},option,root)
        return item,client,option

    def test_multiple_assets_and_unrelated_files_share_library_root(self):
        with tempfile.TemporaryDirectory(dir=ROOT/'tests') as root:
            self.download(root,'studio');self.download(root,'forest');self.download(root,'wood',kind=1)
            (Path(root)/'other.hdr').write_bytes(b'original')
            self.assertTrue(all((Path(root)/(name+'.exr')).is_file() for name in ('studio','forest','wood')))
            self.assertFalse((Path(root)/'hdris').exists())
            cards=[e for e in GenericLibraryProvider('Assets',root).scan() if e.asset_type!='folder']
            self.assertEqual(len(cards),4)
            self.assertEqual(sorted(e.asset_type for e in cards),['hdri','hdri','hdri','pbr'])

    def test_inflight_publication_is_hidden_without_hiding_other_files(self):
        with tempfile.TemporaryDirectory(dir=ROOT/'tests') as root:
            metadata=Path(root)/'.soulassetlib/polyhaven';metadata.mkdir(parents=True)
            (Path(root)/'partial.hdr').write_bytes(b'not yet committed')
            (Path(root)/'keep.hdr').write_bytes(b'original')
            (metadata/'test.pending.json').write_text(json.dumps({'state':'publishing','files':[{'path':'partial.hdr'}]}))
            cards=[e for e in GenericLibraryProvider('Assets',root).scan() if e.asset_type!='folder']
            self.assertEqual([Path(e.metadata['file']).name for e in cards],['keep.hdr'])

    def test_publication_failure_rolls_back_files_and_keeps_retry_data(self):
        with tempfile.TemporaryDirectory(dir=ROOT/'tests') as root:
            item=ph._file(record('test.hdr'));option=ph.Option('1k','HDR',(item,),item.path)
            transport=Transport({item.url:b'asset-data'});client=ph.Client(opener=transport)
            original=ph.os.replace
            def fail_manifest(source,target):
                if str(target).endswith('.json'):raise OSError('metadata unavailable')
                return original(source,target)
            with patch.object(ph.os,'replace',side_effect=fail_manifest):
                with self.assertRaises(OSError):ph.download(client,'test',{'type':0},option,root)
            self.assertFalse((Path(root)/item.path).exists())
            self.assertEqual(list(Path(root).rglob('*.pending.json')),[])
            ph.download(client,'test',{'type':0},option,root)
            self.assertEqual(sum(r.full_url==item.url for r in transport.calls),1)


class DigitalAssetTests(unittest.TestCase):
    def test_digital_asset_libraries_scan_without_loading_houdini(self):
        with tempfile.TemporaryDirectory(dir=ROOT/'tests') as root:
            for name in ('custom.hda','presets.hdanc','legacy.otl'):
                (Path(root)/name).write_bytes(b'opaque source bytes')
            cards=[e for e in GenericLibraryProvider('Assets',root).scan() if e.asset_type!='folder']
            self.assertEqual(len(cards),3)
            self.assertTrue(all(e.metadata['hda_library'] for e in cards))
            self.assertTrue(all(e.asset_type=='node_tree' for e in cards))

    def test_recipe_hda_is_installed_without_creating_or_mutating_nodes(self):
        calls=[]
        data=types.SimpleNamespace(name=lambda:'Data')
        definition=types.SimpleNamespace(nodeTypeCategory=lambda:data)
        hou=types.SimpleNamespace(hda=types.SimpleNamespace(definitionsInFile=lambda _: [definition],installFile=lambda *a,**k:calls.append((a,k))),isUIAvailable=lambda:False)
        parent=types.SimpleNamespace(childTypeCategory=lambda:object(),createNode=lambda _:self.fail('Data recipes cannot create operator nodes'))
        with patch.dict(sys.modules,{'hou':hou}):
            self.assertIsNone(hda_assets.load('recipes.hda',parent))
        self.assertEqual(calls,[(('recipes.hda',),{'change_oplibraries_file':False})])

    def test_native_operator_definition_installs_and_creates_compatible_type(self):
        category=object();node=object()
        definition=types.SimpleNamespace(nodeTypeCategory=lambda:category,nodeTypeName=lambda:'studio::asset::1.0',setIsPreferred=lambda value:None)
        hou=types.SimpleNamespace(hda=types.SimpleNamespace(definitionsInFile=lambda _:[definition],installFile=lambda *a,**k:None))
        parent=types.SimpleNamespace(childTypeCategory=lambda:category,createNode=lambda name:node if name=='studio::asset::1.0' else None)
        with patch.dict(sys.modules,{'hou':hou}):self.assertIs(hda_assets.load('asset.hda',parent),node)


class NativeSnapshotTests(unittest.TestCase):
    def test_wrangle_network_capture_does_not_inspect_or_rewrite_parameter_values(self):
        parent=Parent();node=Node(parent,'wrangle')
        node.type=lambda:types.SimpleNamespace(name=lambda:'attribwrangle',category=lambda:types.SimpleNamespace(name=lambda:'Sop'))
        node.parms=lambda:self.fail('Native capture must not evaluate parameters')
        with tempfile.TemporaryDirectory(dir=ROOT/'tests') as folder,patch.dict(sys.modules,{'hou':types.SimpleNamespace(applicationVersionString=lambda:'test')}):
            data=material_networks.save([node],Path(folder)/'network.json',material_only=False)
        self.assertFalse(data['root_material_flag'])
        self.assertTrue(parent.saved[1])


if __name__=='__main__':unittest.main()
