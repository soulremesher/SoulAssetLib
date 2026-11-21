import ast
import builtins
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import types
import unittest
from unittest.mock import patch

try:
    import PySide6
    from PySide6.QtWidgets import QApplication
except ImportError:
    hbin = Path(sys.executable).parent.parent / 'bin'
    if hasattr(os, 'add_dll_directory') and hbin.is_dir():
        os.add_dll_directory(str(hbin))
    forced = Path(sys.executable).parent / 'lib' / 'site-packages-forced'
    if forced.is_dir():
        sys.path.insert(0, str(forced))
    import PySide6
    from PySide6.QtWidgets import QApplication

app = QApplication.instance() or QApplication(sys.argv[:1])

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'python3.11libs'))
from soul_asset_browser import polyhaven as ph
from soul_asset_browser.libraries.generic import GenericLibraryProvider


def record(name, data=b'asset-data', **extra):
    return dict(url='https://dl.polyhaven.org/file/ph-assets/' + name,
                size=len(data), md5=hashlib.md5(data).hexdigest(), **extra)


class Response(io.BytesIO):
    def __init__(self, content):
        super().__init__(content)
        self.headers = {'Content-Length': str(len(content))}


class Transport:
    def __init__(self, payloads):
        self.payloads = payloads
        self.calls = []

    def open(self, request, timeout):
        self.calls.append(request)
        if 'asset_img/thumbs' in request.full_url:
            return Response(b'fake-preview')
        value = self.payloads[request.full_url]
        if isinstance(value, Exception):
            raise value
        return Response(value)


class PolyHavenTests(unittest.TestCase):
    def test_asset_urls_and_untrusted_hosts(self):
        self.assertEqual(ph.asset_id('https://polyhaven.com/a/rock_01?x=1'), 'rock_01')
        self.assertEqual(ph.asset_id('https://polyhaven.com/ro/a/rock_01'), 'rock_01')
        for url in ('https://polyhaven.com.evil/a/rock', 'https://evil/a/rock', '../rock'):
            with self.assertRaises(ValueError): ph.asset_id(url)
        for url in ('http://dl.polyhaven.org/x', 'https://evil/x', 'file:///etc/passwd'):
            with self.assertRaises(ValueError): ph.checked_url(url)

    def test_paths_reject_traversal_and_windows_aliases(self):
        for path in ('../x', 'C:/x', '/x', 'textures/../../x', 'textures/NUL.png', 'a:stream', 'x./z'):
            with self.assertRaises(ValueError): ph.safe_relative(path)
        self.assertEqual(ph.safe_relative('textures/a.png'), 'textures/a.png')

    def test_hdri_options_are_actual_api_resolutions(self):
        tree = {'hdri': {'1k': {'hdr': record('sky_1k.hdr')}, '16k': {'exr': record('sky_16k.exr')}},
                'tonemapped': record('sky.jpg')}
        options = ph.make_options({'type': 0}, tree)
        self.assertEqual([(o.resolution, o.format) for o in options], [('1k', 'HDR'), ('16k', 'EXR')])

    def test_material_maps_use_opengl_normals_and_keep_resolution(self):
        tree = {'Diffuse': {'4k': {'jpg': record('brick_diff_4k.jpg')}},
                'nor_gl': {'4k': {'exr': record('brick_nor_gl_4k.exr')}},
                'nor_dx': {'4k': {'exr': record('brick_nor_dx_4k.exr')}},
                'Rough': {'4k': {'jpg': record('brick_rough_4k.jpg')}}}
        options = ph.make_options({'type': 1}, tree)
        self.assertEqual(len(options), 2)
        self.assertEqual({f.channel for f in options[0].files}, {'basecolor', 'normal', 'roughness'})
        self.assertTrue(all('nor_dx' not in f.path for o in options for f in o.files))
        self.assertTrue(all(o.resolution == '4k' for o in options))

    def test_model_dependencies_keep_relative_structure(self):
        tree = {'gltf': {'2k': {'gltf': record('chair.gltf', include={
                    'chair.bin': record('chair.bin'), 'textures/chair_diff.png': record('chair_diff.png')})}}}
        option = ph.make_options({'type': 2}, tree)[0]
        self.assertEqual([f.path for f in option.files], ['chair.gltf', 'chair.bin', 'textures/chair_diff.png'])
        self.assertEqual(option.primary, 'chair.gltf')

    def test_dependency_conflicts_and_path_escape_fail(self):
        tree = {'gltf': {'2k': {'gltf': record('chair.gltf', include={'../outside': record('file.bin')})}}}
        with self.assertRaises(ValueError): ph.make_options({'type': 2}, tree)
        with self.assertRaises(ValueError):
            ph._unique([ph._file(record('x.png')), ph._file(record('y.png'), 'x.png')])

    def _download(self, root, kind=0):
        transport = Transport({record('studio.hdr')['url']: b'asset-data'})
        client = ph.Client(opener=transport)
        option = ph.Option('1k', 'HDR', (ph._file(record('studio.hdr')),), 'studio.hdr')
        path = ph.download(client, 'studio', {'type': kind, 'name': 'Studio'}, option, root)
        return path, client, option, transport

    def test_publish_scan_and_repeat_download(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as root:
            folder, client, option, transport = self._download(root)
            self.assertEqual(Path(folder), Path(root).resolve())
            self.assertTrue((Path(root) / 'studio.hdr').is_file())
            self.assertEqual(len(list((Path(root) / '.soulassetlib/polyhaven').glob('*.json'))), 1)
            self.assertFalse((Path(folder) / 'download.lock').exists())
            count = len(transport.calls)
            self.assertEqual(ph.download(client, 'studio', {'type': 0}, option, root), folder)
            self.assertEqual(len(transport.calls), count)
            provider = GenericLibraryProvider('Poly Haven', root)
            entries = [e for e in provider.scan() if e.asset_type != 'folder']
            self.assertEqual(len(entries), 1)
            self.assertEqual(entries[0].asset_type, 'hdri')
            self.assertEqual(provider.get_asset_files(entries[0])['file'], str(Path(folder) / 'studio.hdr'))
            self.assertTrue(transport.calls[0].get_header('User-agent').startswith('SoulAssetLib/'))

    def test_corrupt_existing_asset_is_not_overwritten(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as root:
            folder, client, option, _ = self._download(root)
            asset = Path(folder) / 'studio.hdr'
            asset.write_bytes(b'user edit')
            with self.assertRaises(FileExistsError):
                ph.download(client, 'studio', {'type': 0}, option, root)
            self.assertEqual(asset.read_bytes(), b'user edit')

    def test_failed_checksum_never_publishes(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as root:
            item = ph._file(record('studio.hdr'))
            client = ph.Client(opener=Transport({item.url: b'wrong-data'}))
            with self.assertRaises(ValueError):
                ph.download(client, 'studio', {'type': 0}, ph.Option('1k', 'HDR', (item,), item.path), root)
            self.assertFalse((Path(root) / 'hdris/studio/1k-hdr').exists())
            self.assertEqual(list(Path(root).rglob('*.part')), [])
            self.assertEqual(list(Path(root).rglob('download.lock')), [])
            self.assertEqual([e for e in GenericLibraryProvider('test', root).scan() if e.asset_type != 'folder'], [])

    def test_cancel_retains_verified_files_and_retry_reuses_them(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as root:
            items = (ph._file(record('chair.gltf')), ph._file(record('chair.bin')))
            option = ph.Option('2k', 'GLTF', items, 'chair.gltf')
            transport = Transport({f.url: b'asset-data' for f in items})
            client = ph.Client(opener=transport)
            def progress(current, total, name):
                if name == 'chair.gltf' and current == items[0].size:
                    # Cancellation during publication validation leaves no final folder.
                    client.cancel.set()
            with self.assertRaises(ph.Cancelled):
                ph.download(client, 'chair', {'type': 2}, option, root, progress)
            self.assertFalse((Path(root) / 'models/chair/2k-gltf').exists())
            client.cancel.clear()
            folder = ph.download(client, 'chair', {'type': 2}, option, root)
            self.assertTrue((Path(folder) / 'chair.bin').is_file())

    def test_texture_and_model_reader_route_to_existing_importers(self):
        for kind in (1, 2):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory(dir=Path(__file__).parent) as root:
                item = ph._file(record('item.png' if kind == 1 else 'item.gltf'), channel='basecolor' if kind == 1 else '')
                option = ph.Option('4k', 'PNG' if kind == 1 else 'GLTF', (item,), '' if kind == 1 else item.path)
                client = ph.Client(opener=Transport({item.url: b'asset-data'}))
                ph.download(client, 'item', {'type': kind, 'name': 'Item'}, option, root)
                provider = GenericLibraryProvider('Poly Haven', root)
                entries = [e for e in provider.scan() if e.asset_type != 'folder']
                self.assertEqual(len(entries), 1)
                self.assertEqual(entries[0].asset_type, 'pbr' if kind == 1 else 'model')
                self.assertIn('basecolor' if kind == 1 else 'file', provider.get_asset_files(entries[0]))

    def test_invalid_managed_manifest_is_not_exposed_as_asset(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as root:
            (Path(root) / ph.MANIFEST).write_text('{"schema":999}')
            (Path(root) / 'incomplete.hdr').write_bytes(b'incomplete')
            self.assertEqual([e for e in GenericLibraryProvider('test', root).scan() if e.asset_type != 'folder'], [])

    def test_metadata_transport_and_cache(self):
        data = json.dumps({'type': 0}).encode()
        transport = Transport({ph.API + '/info/test': data})
        client = ph.Client(opener=transport)
        self.assertEqual(client.json('/info/test'), {'type': 0})
        client.json('/info/test')
        self.assertEqual(len(transport.calls), 1)

    def test_polyhaven_gltf_materials_are_resolved(self):
        from soul_asset_browser.libraries import obj_mtl
        document = {'asset': {'version': '2.0'},
                    'images': [{'uri': 'textures/wood.png'}],
                    'textures': [{'source': 0}],
                    'materials': [{'name': 'Wood', 'pbrMetallicRoughness': {
                        'baseColorTexture': {'index': 0}, 'metallicFactor': 0}}]}
        content = json.dumps(document).encode()
        tree = {'gltf': {'2k': {'gltf': record('chair.gltf', content, include={
                    'textures/wood.png': record('wood.png')})}}}
        option = ph.make_options({'type': 2}, tree)[0]
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as root:
            client = ph.Client(opener=Transport({option.files[0].url: content,
                                                option.files[1].url: b'asset-data'}))
            folder = ph.download(client, 'chair', {'type': 2}, option, root)
            provider = GenericLibraryProvider('Poly Haven', root)
            entry = next(e for e in provider.scan() if e.asset_type == 'model')
            with patch.object(obj_mtl, 'gltf_material_names_available', return_value=True):
                specs, deps, issues = obj_mtl.materials(entry)
            self.assertIn('Wood', specs)
            self.assertEqual(Path(specs['Wood']['textures']['basecolor']), Path(folder) / 'textures/wood.png')

    def test_reserved_metadata_filename_is_rejected(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as root:
            item = ph._file(record('info.json'))
            with self.assertRaises(ValueError):
                ph.download(ph.Client(opener=Transport({})), 'bad', {'type': 2},
                            ph.Option('1k', 'GLTF', (item,), item.path), root)

    def test_retry_reuses_completed_dependency(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as root:
            first, second = ph._file(record('chair.gltf')), ph._file(record('chair.bin'))
            option = ph.Option('2k', 'GLTF', (first, second), first.path)
            transport = Transport({first.url: b'asset-data', second.url: OSError('connection lost')})
            client = ph.Client(opener=transport)
            with self.assertRaises(OSError):
                ph.download(client, 'chair', {'type': 2}, option, root)
            transport.payloads[second.url] = b'asset-data'
            ph.download(client, 'chair', {'type': 2}, option, root)
            self.assertEqual(sum(r.full_url == first.url for r in transport.calls), 1)

    def test_registration_uses_existing_parent_library(self):
        path = Path(__file__).resolve().parents[1] / 'python3.11libs/soul_asset_browser/main_panel.py'
        source = ast.parse(path.read_text(encoding='utf-8'))
        method = next(n for cls in source.body if isinstance(cls, ast.ClassDef)
                      for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == '_polyhaven_downloaded')
        def under(path, root):
            return path == root or path.startswith(root + __import__('os').sep)
        namespace = {'__package__': 'soul_asset_browser', 'os': __import__('os'), '_path_under': under}
        exec(compile(ast.Module(body=[method], type_ignores=[]), '<registration>', 'exec'), namespace)
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as root:
            calls = []
            provider = object()
            panel = types.SimpleNamespace(
                _user_libs=[{'name': 'Assets', 'path': root}], _expand_path=lambda value: value,
                _provider_for_path=lambda path: provider,
                _reload_library=lambda p, force: calls.append(('reload', p, force)),
                _select_folder_after_reload=lambda path: calls.append(('select', path)))
            folder = str(Path(root) / 'models/chair/2k-gltf')
            namespace[method.name](panel, root, folder)
            self.assertEqual(len(panel._user_libs), 1)
            self.assertEqual(calls[0], ('reload', provider, True))

    def test_unavailable_provider_refreshes_without_registering_new_libraries(self):
        path = Path(__file__).resolve().parents[1] / 'python3.11libs/soul_asset_browser/main_panel.py'
        source = ast.parse(path.read_text(encoding='utf-8'))
        method = next(n for cls in source.body if isinstance(cls, ast.ClassDef)
                      for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == '_polyhaven_downloaded')
        namespace = {}
        exec(compile(ast.Module(body=[method], type_ignores=[]), '<refresh>', 'exec'), namespace)
        calls = []
        panel = types.SimpleNamespace(_provider_for_path=lambda folder: None,
                                      _load_libraries=lambda **kwargs: calls.append(kwargs))
        namespace[method.name](panel, 'existing-library', 'completed-folder')
        self.assertEqual(calls, [{'force': True}])

    def test_grouped_textures_scan_as_pbr_with_basecolor_preview_and_maps(self):
        from soul_asset_browser.libraries.user import ordered_pbr_maps, pbr_basecolor_path
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as root:
            # Without resolution token
            (Path(root) / 'cobblestone_diff.jpg').write_bytes(b'diff')
            (Path(root) / 'cobblestone_rough.jpg').write_bytes(b'rough')
            (Path(root) / 'cobblestone_nor_gl.exr').write_bytes(b'nor')
            # With _4k resolution token + arm
            (Path(root) / 'plaster_wall_diff_4k.jpg').write_bytes(b'diff4k')
            (Path(root) / 'plaster_wall_rough_4k.jpg').write_bytes(b'rough4k')
            (Path(root) / 'plaster_wall_arm_4k.jpg').write_bytes(b'arm4k')
            (Path(root) / 'plaster_wall_disp_4k.png').write_bytes(b'disp4k')

            provider = GenericLibraryProvider('TestLib', root)
            entries = {e.name: e for e in provider.scan() if e.asset_type != 'folder'}
            self.assertIn('cobblestone', entries)
            self.assertIn('plaster_wall', entries)

            cobble = entries['cobblestone']
            self.assertEqual(cobble.asset_type, 'pbr')
            self.assertTrue(cobble.preview_path.endswith('cobblestone_diff.jpg'))
            self.assertTrue(pbr_basecolor_path(cobble).endswith('cobblestone_diff.jpg'))
            cobble_maps = ordered_pbr_maps(cobble)
            self.assertEqual([ch for ch, _, _ in cobble_maps], ['basecolor', 'normal', 'roughness'])
            self.assertEqual([lbl for _, lbl, _ in cobble_maps], ['Base Color', 'Normal', 'Roughness'])

            plaster = entries['plaster_wall']
            self.assertEqual(plaster.asset_type, 'pbr')
            self.assertTrue(plaster.preview_path.endswith('plaster_wall_diff_4k.jpg'))
            plaster_maps = ordered_pbr_maps(plaster)
            self.assertEqual([ch for ch, _, _ in plaster_maps], ['basecolor', 'roughness', 'displacement', 'arm'])

    def test_pbr_loader_in_cop_and_shader_networks(self):
        import sys
        from unittest.mock import MagicMock

        fake_hou = MagicMock()
        fake_vop_cat = MagicMock()
        fake_vop_cat.name.return_value = 'Vop'
        fake_cop_cat = MagicMock()
        fake_cop_cat.name.return_value = 'Cop'
        fake_hou.vopNodeTypeCategory.return_value = fake_vop_cat
        fake_hou.copNodeTypeCategory.return_value = fake_cop_cat
        fake_hou.isUIAvailable.return_value = False
        fake_hou.Vector2 = lambda x, y: (x, y)

        with patch.dict(sys.modules, {'hou': fake_hou}):
            import soul_asset_browser.asset_loader as asset_loader
            import importlib
            importlib.reload(asset_loader)

            from soul_asset_browser.libraries.base import AssetEntry
            entry = AssetEntry(
                name='brick_wall',
                asset_type='pbr',
                folder_path='/tmp',
                preview_path='/tmp/brick_wall_diff_4k.jpg',
                metadata={
                    'channels': {
                        'basecolor': {'4k': '/tmp/brick_wall_diff_4k.jpg'},
                        'normal': {'4k': '/tmp/brick_wall_nor_gl_4k.exr'},
                        'roughness': {'4k': '/tmp/brick_wall_rough_4k.jpg'},
                        'arm': {'4k': '/tmp/brick_wall_arm_4k.jpg'},
                    },
                    'resolutions': ['4k'],
                    'selected_resolution': '4k',
                },
            )

            loader = asset_loader.AssetLoader()

            # 1) COP network: import single map ('normal') and then 'all'
            cop_created = []
            cop_pwd = MagicMock()
            cop_pwd.childTypeCategory.return_value = fake_cop_cat

            def make_cop_node(node_type, node_name):
                n = MagicMock()
                n.parms = {}
                def get_parm(pname):
                    if pname == 'filename':
                        p = MagicMock()
                        n.parms[pname] = p
                        return p
                    return None
                n.parm.side_effect = get_parm
                cop_created.append((node_type, node_name, n))
                return n

            cop_pwd.createNode.side_effect = make_cop_node
            with patch.object(asset_loader, '_network_editor_pwd', return_value=cop_pwd):
                entry.metadata['_pbr_map_choice'] = 'normal'
                loader.load(entry, 'Karma', use_absolute=True)
                self.assertEqual(len(cop_created), 1)
                self.assertEqual(cop_created[0][0], 'file')
                self.assertEqual(cop_created[0][1], 'brick_wall_normal')
                cop_created[0][2].parms['filename'].set.assert_called_once_with('/tmp/brick_wall_nor_gl_4k.exr')

                cop_created.clear()
                entry.metadata['_pbr_map_choice'] = 'all'
                loader.load(entry, 'Karma', use_absolute=True)
                self.assertEqual([c[0] for c in cop_created], ['file', 'file', 'file', 'file'])
                self.assertEqual([c[1] for c in cop_created], [
                    'brick_wall_basecolor', 'brick_wall_normal', 'brick_wall_roughness', 'brick_wall_arm'
                ])

            # 2) Shader network: import 'all' as mtlximage with srgb_tx vs Raw colorspace
            shader_created = []
            shader_pwd = MagicMock()
            shader_pwd.childTypeCategory.return_value = fake_vop_cat
            shader_pwd.type.return_value.name.return_value = 'subnet'

            def make_shader_node(node_type, node_name):
                n = MagicMock()
                n.parms = {}
                def get_parm(pname):
                    if node_type.startswith('kma_') and pname == 'filecolorspace':
                        return None
                    if not node_type.startswith('kma_') and pname == 'sourceColorSpace':
                        return None
                    if pname not in n.parms:
                        n.parms[pname] = MagicMock()
                    return n.parms[pname]
                n.parm.side_effect = get_parm
                shader_created.append((node_type, node_name, n))
                return n

            shader_pwd.createNode.side_effect = make_shader_node
            with patch.object(asset_loader, '_network_editor_pwd', return_value=shader_pwd):
                entry.metadata['_pbr_map_choice'] = 'all'
                loader.load(entry, 'Karma', use_absolute=True)
                self.assertEqual([c[0] for c in shader_created], ['mtlximage', 'mtlximage', 'mtlximage', 'mtlximage'])
                by_name = {name: node for _, name, node in shader_created}
                by_name['brick_wall_basecolor'].parms['file'].set.assert_called_once_with('/tmp/brick_wall_diff_4k.jpg')
                by_name['brick_wall_basecolor'].parms['filecolorspace'].set.assert_called_once_with('srgb_tx')
                by_name['brick_wall_normal'].parms['filecolorspace'].set.assert_called_once_with('Raw')
                by_name['brick_wall_roughness'].parms['filecolorspace'].set.assert_called_once_with('Raw')
                by_name['brick_wall_arm'].parms['filecolorspace'].set.assert_called_once_with('Raw')

                # Test 2nd menu selection: Karma Hex Tiled Triplanar
                shader_created.clear()
                entry.metadata['_pbr_map_choice'] = 'all'
                entry.metadata['_pbr_node_type'] = 'Karma Hex Tiled Triplanar'
                loader.load(entry, 'Karma', use_absolute=True)
                self.assertEqual([c[0] for c in shader_created], [
                    'kma_hextiled_triplanar', 'kma_hextiled_triplanar', 'kma_hextiled_triplanar', 'kma_hextiled_triplanar'
                ])
                by_name = {name: node for _, name, node in shader_created}
                by_name['brick_wall_basecolor'].parms['file'].set.assert_called_once_with('/tmp/brick_wall_diff_4k.jpg')
                by_name['brick_wall_basecolor'].parms['sourceColorSpace'].set.assert_called_once_with('sRGB')
                by_name['brick_wall_normal'].parms['sourceColorSpace'].set.assert_called_once_with('raw')

                # Test cancellation of 2nd menu: creates 0 nodes
                shader_created.clear()
                entry.metadata['_pbr_node_type'] = 'cancel'
                loader.load(entry, 'Karma', use_absolute=True)
                self.assertEqual(len(shader_created), 0)

    def test_polyhaven_dialog_save_dir_workflow(self):
        import os
        from pathlib import Path
        try:
            import PySide6
            from PySide6.QtWidgets import QApplication, QMessageBox
        except ImportError:
            hbin = Path(sys.executable).parent.parent / 'bin'
            if hasattr(os, 'add_dll_directory') and hbin.is_dir():
                os.add_dll_directory(str(hbin))
            forced = Path(sys.executable).parent / 'lib' / 'site-packages-forced'
            if forced.is_dir():
                sys.path.insert(0, str(forced))
            import PySide6
            from PySide6.QtWidgets import QApplication, QMessageBox

        app = QApplication.instance() or QApplication(sys.argv[:1])

        with tempfile.TemporaryDirectory() as tmp_dir:
            lib_root = os.path.join(tmp_dir, 'Assets').replace('\\', '/')
            os.makedirs(os.path.join(lib_root, 'Textures'), exist_ok=True)
            outside_dir = os.path.join(tmp_dir, 'Outside').replace('\\', '/')
            os.makedirs(outside_dir, exist_ok=True)

            user_libs = [{
                'name': 'Assets',
                'path': '$TEST_LIB',
                'variable': 'TEST_LIB',
                'use_relative_paths': True,
                'read_only': False,
            }]

            from soul_asset_browser import machine_config
            orig_load = machine_config.load
            machine_config.load = lambda: {'library_variable_roots': {'TEST_LIB': lib_root}}
            try:
                from soul_asset_browser.polyhaven_ui import PolyHavenDialog
                dlg = PolyHavenDialog()
                dlg.set_libraries([('Assets', lib_root)], current_folder=os.path.join(lib_root, 'Textures'), user_libs=user_libs)

                # 1) Save directory edit initialized with variable path
                self.assertEqual(dlg.save_dir_edit.text(), '$TEST_LIB/Textures')

                # 2) Resolves destination folder to concrete absolute path on disk
                resolved = dlg.get_destination_folder()
                expected = os.path.normpath(os.path.join(lib_root, 'Textures')).replace('\\', '/')
                self.assertEqual(os.path.normpath(resolved).replace('\\', '/').lower(), expected.lower())

                # 3) User types a subfolder: expands correctly
                dlg.save_dir_edit.setText('$TEST_LIB/Textures/Bricks')
                resolved_sub = dlg.get_destination_folder()
                expected_sub = os.path.normpath(os.path.join(lib_root, 'Textures', 'Bricks')).replace('\\', '/')
                self.assertEqual(os.path.normpath(resolved_sub).replace('\\', '/').lower(), expected_sub.lower())

                # 4) Library matching
                matched_lib = dlg._find_library_for_path(resolved_sub)
                self.assertIsNotNone(matched_lib)
                self.assertEqual(matched_lib[0], 'Assets')

                outside_match = dlg._find_library_for_path(outside_dir)
                self.assertIsNone(outside_match)

                # 5) Downloading to outside directory updates status message and aborts
                dlg.save_dir_edit.setText(outside_dir)
                dlg._details = ('test_asset', {'type': 0}, {})
                with patch.object(dlg, '_option', return_value=object()):
                    dlg._download()
                    self.assertEqual(dlg.status.text(), 'Save directory must be inside an enabled, writable asset library.')
            finally:
                machine_config.load = orig_load

    def test_pbr_in_mat_network_and_all_maps_subnet(self):
        import contextlib
        from unittest.mock import MagicMock
        hou = MagicMock()
        hou.isUIAvailable = lambda: False
        @contextlib.contextmanager
        def _disabler():
            yield
        hou.undos.disabler = _disabler
        hou.nodeType = lambda *a, **k: MagicMock()
        hou.vopNodeTypeCategory = lambda: MagicMock()

        with patch.dict(sys.modules, {'hou': hou}):
            from soul_asset_browser.libraries.base import AssetEntry
            from soul_asset_browser.renderers.karma import KarmaBuilder
            from soul_asset_browser import asset_loader

            # 1) Test KarmaBuilder.build_material fits all available maps (arm, ao, emissive, normal)
            fake_net = MagicMock()
            fake_parent = MagicMock()
            created_nodes = {}
            subinput = MagicMock()
            suboutput = MagicMock()
            suboutput.type().name.return_value = 'suboutput'
            created_nodes['subinput1'] = subinput
            created_nodes['suboutput1'] = suboutput

            def make_node(node_type, node_name):
                n = MagicMock()
                n.node_type = node_type
                n.node_name = node_name
                n.parms = {}
                n.inputs = {}
                def get_parm(pname):
                    if pname not in n.parms:
                        p = MagicMock()
                        p.eval.return_value = 0.0
                        n.parms[pname] = p
                    return n.parms[pname]
                n.parm.side_effect = get_parm
                def set_input(idx, src, out_idx=0):
                    n.inputs[idx] = (src, out_idx)
                n.setInput.side_effect = set_input
                created_nodes[node_name] = n
                return n

            fake_net.createNode.side_effect = make_node
            fake_net.node.side_effect = lambda name: created_nodes.get(name)
            fake_net.children.return_value = []
            fake_parent.createNode.return_value = fake_net

            kb = KarmaBuilder()
            tex_files = {
                'basecolor': '/tmp/test_diff.png',
                'normal': '/tmp/test_nor.png',
                'arm': '/tmp/test_arm.png',
                'displacement': '/tmp/test_disp.png',
                'emissive': '/tmp/test_emit.png',
            }
            mat = kb.build_material('my_pbr', tex_files, params={'tex_node_type': 'kma_hextiled_texture'}, parent=fake_parent)

            # Assert all nodes created
            self.assertIn('basecolor', created_nodes)
            self.assertIn('normal', created_nodes)
            self.assertIn('arm', created_nodes)
            self.assertIn('arm_splitter', created_nodes)
            self.assertIn('ao_mult', created_nodes)
            self.assertIn('displacement', created_nodes)
            self.assertIn('emissive', created_nodes)

            # Assert Karma normal node has signature 'normals'
            created_nodes['normal'].parms['signature'].set.assert_called_with('normals')
            created_nodes['normal'].parms['sourceColorSpace'].set.assert_called_with('raw')

            # Assert shader node created (OpenPBR default in H22) and emission luminance set to 1.0
            self.assertTrue('mtlxopen_pbr_surface' in created_nodes or 'mtlxstandard_surface' in created_nodes)
            created_nodes['emission_luminance_parm'].parms['floatdef'].set.assert_called_with(1.0)

            # 2) Test dragging PBR asset into a matnet prompts only for node type, NOT map choice
            entry = AssetEntry(
                name='brick_wall',
                asset_type='pbr',
                folder_path='/tmp',
                preview_path='/tmp/brick_wall_diff_4k.jpg',
                metadata={
                    'channels': {
                        'basecolor': {'4k': '/tmp/brick_wall_diff_4k.jpg'},
                        'normal': {'4k': '/tmp/brick_wall_nor_4k.exr'},
                    },
                    'resolutions': ['4k'],
                    'selected_resolution': '4k',
                    '_pbr_node_type': 'Karma Hex Tiled',
                },
            )
            fake_matnet = MagicMock()
            fake_matnet.path.return_value = '/mat'
            fake_matnet.type.return_value.name.return_value = 'matnet'

            loader = asset_loader.AssetLoader()
            with patch.object(asset_loader, '_network_editor_pwd', return_value=fake_matnet), \
                 patch.object(loader, '_prompt_pbr_map_choice') as mock_map_choice, \
                 patch.object(loader, '_get_builder') as mock_get_builder:
                mock_builder = MagicMock()
                mock_get_builder.return_value = mock_builder
                loader.load(entry, 'Karma', use_absolute=True)

                # In matnet, map choice is NOT prompted!
                mock_map_choice.assert_not_called()
                # build_material was called with tex_node_type set to kma_hextiled_texture and parent=fake_matnet
                mock_builder.build_material.assert_called_once()
                called_args = mock_builder.build_material.call_args
                self.assertEqual(called_args[1]['parent'], fake_matnet)
                self.assertEqual(called_args[0][2]['tex_node_type'], 'kma_hextiled_texture')

    def test_pbr_drop_on_shader_subnet_replaces_parameters(self):
        """Dragging a PBR asset on top of a shader subnet with parameters for diff, rough, etc.
        replaces the subnet parameter values with the asset's texture paths and enables toggles.
        """
        import contextlib
        from unittest.mock import MagicMock, patch
        hou = MagicMock()
        hou.parmData = MagicMock()
        hou.parmData.String = 'String'
        hou.parmData.Toggle = 'Toggle'
        hou.parmData.Int = 'Int'
        hou.parmData.Float = 'Float'
        hou.isUIAvailable = lambda: False
        @contextlib.contextmanager
        def _disabler():
            yield
        hou.undos.disabler = _disabler

        with patch.dict(sys.modules, {'hou': hou}):
            from soul_asset_browser import asset_loader
            from soul_asset_browser.libraries.base import AssetEntry

            entry = AssetEntry(
                name='wood_planks',
                asset_type='pbr',
                folder_path='/assets/wood',
                preview_path='/assets/wood/wood_diff.jpg',
                metadata={
                    'channels': {
                        'basecolor': {'4k': '/assets/wood/wood_diff.jpg'},
                        'roughness': {'4k': '/assets/wood/wood_rough.jpg'},
                        'normal': {'4k': '/assets/wood/wood_nor.jpg'},
                        'displacement': {'4k': '/assets/wood/wood_disp.jpg'},
                    },
                    'resolutions': ['4k'],
                    'selected_resolution': '4k',
                },
            )

            def make_parm(name, data_type, init_val):
                p = MagicMock()
                p.name.return_value = name
                p.description.return_value = name
                pt = MagicMock()
                pt.dataType.return_value = data_type
                p.parmTemplate.return_value = pt
                val = [init_val]
                p.eval.side_effect = lambda: val[0]
                p.set.side_effect = lambda v: val.__setitem__(0, v)
                return p

            # Mock an uber shader subnet with promoted parameters
            p_diff = make_parm('diff_map', hou.parmData.String, '')
            p_use_diff = make_parm('use_diff_map', hou.parmData.Toggle, 0)
            p_rough = make_parm('rough_map', hou.parmData.String, '')
            p_use_rough = make_parm('use_rough_map', hou.parmData.Toggle, 0)
            p_nor = make_parm('nor_map', hou.parmData.String, '')
            p_disp = make_parm('disp_map', hou.parmData.String, '')
            p_mult = make_parm('roughness_mult', hou.parmData.Float, 1.25)

            parms_dict = {
                'diff_map': p_diff,
                'use_diff_map': p_use_diff,
                'rough_map': p_rough,
                'use_rough_map': p_use_rough,
                'nor_map': p_nor,
                'disp_map': p_disp,
                'roughness_mult': p_mult,
            }

            mock_subnet = MagicMock()
            mock_subnet.name.return_value = 'my_uber_shader'
            mock_subnet.type.return_value.name.return_value = 'subnet'
            mock_subnet.parms.return_value = list(parms_dict.values())
            mock_subnet.parm.side_effect = lambda name: parms_dict.get(name)
            mock_subnet.isSubNetwork.return_value = True

            loader = asset_loader.AssetLoader()
            loader._drop_light_target = mock_subnet

            with patch.object(loader, '_get_builder') as mock_builder, \
                 patch.object(loader, '_prompt_pbr_map_choice') as mock_prompt:
                result = loader.load(entry, 'Karma', use_absolute=True)

                # Assert builder was NOT called because drop target was an uber shader subnet
                mock_builder.assert_not_called()
                mock_prompt.assert_not_called()
                self.assertEqual(result, mock_subnet)

                # Assert parameters were updated with texture paths
                p_diff.set.assert_called_with('/assets/wood/wood_diff.jpg')
                p_rough.set.assert_called_with('/assets/wood/wood_rough.jpg')
                p_nor.set.assert_called_with('/assets/wood/wood_nor.jpg')
                p_disp.set.assert_called_with('/assets/wood/wood_disp.jpg')

                # Assert associated toggles were enabled (0 -> 1)
                p_use_diff.set.assert_called_with(1)
                p_use_rough.set.assert_called_with(1)

                # Assert other parameters were untouched
                p_mult.set.assert_not_called()
                self.assertEqual(p_mult.eval(), 1.25)

                # Assert node was selected for immediate parameter tweaking
                mock_subnet.setSelected.assert_called_with(True, clear_all_selected=True)

    def test_polyhaven_tree_isolation_and_no_startup_trigger(self):
        from soul_asset_browser.asset_tree import AssetNavTree
        from soul_asset_browser.libraries.base import AssetEntry, LibraryProvider
        from unittest.mock import MagicMock

        tree = AssetNavTree()
        # Initial empty rebuild
        tree.set_entries([])

        # Top-level item is only Poly Haven when 0 libraries are configured
        self.assertEqual(tree.topLevelItemCount(), 1)
        self.assertFalse(tree.has_libraries())
        self.assertFalse(tree.select_first_library())
        self.assertEqual(tree.selected_path(), [])

        # Spy on polyhaven_requested
        spy = MagicMock()
        tree.polyhaven_requested.connect(spy)

        # Ensure programmatic selection or navigation to Poly Haven does NOT emit polyhaven_requested
        poly_item = tree.topLevelItem(0)
        tree.setCurrentItem(poly_item)
        spy.assert_not_called()
        self.assertEqual(tree.selected_path(), [])

        # Ensure session restore of polyhaven path is ignored
        tree.restore_selection(['@polyhaven-online'])
        tree.restore_selection(['Poly Haven'])
        spy.assert_not_called()

        # Add a real library and entries
        mock_lib = MagicMock(spec=LibraryProvider)
        mock_lib.name = 'TestLib'
        mock_lib.root = 'F:/TestLib'
        mock_lib.type = 'user'

        entry = AssetEntry(
            name='test_asset',
            asset_type='model',
            folder_path='F:/TestLib/props',
            library=mock_lib,
            metadata={},
        )
        tree.set_entries([entry])

        # Poly Haven is at the bottom, not index 0
        self.assertTrue(tree.has_libraries())
        self.assertEqual(tree.topLevelItem(0).text(0), 'TESTLIB')
        self.assertEqual(tree.topLevelItem(tree.topLevelItemCount() - 1).text(0), 'POLY HAVEN')

        # select_first_library selects TestLib, NOT Poly Haven
        self.assertTrue(tree.select_first_library())
        self.assertEqual(tree.selected_path(), ['TestLib'])
        spy.assert_not_called()

        # User clicks Poly Haven explicitly
        poly_node = tree.topLevelItem(tree.topLevelItemCount() - 1)
        tree._on_item_clicked(poly_node)

        # Signal MUST be emitted once
        self.assertEqual(spy.call_count, 1)

        # Selection MUST be restored to TestLib, not left on Poly Haven
        self.assertEqual(tree.selected_path(), ['TestLib'])

    def test_polyhaven_gzip_json_and_catalog_cache_and_categories(self):
        import gzip
        payload = {
            'dawn_sky': {'type': 0, 'name': 'Dawn Sky', 'categories': ['outdoor', 'skies'], 'download_count': 500},
            'oak_bark': {'type': 1, 'name': 'Oak Bark', 'categories': ['wood', 'collection: forest'], 'download_count': 200},
            'bench_01': {'type': 2, 'name': 'Bench 01', 'categories': ['furniture'], 'download_count': 100},
        }
        compressed = gzip.compress(json.dumps(payload).encode('utf-8'))

        class GzipResponse(io.BytesIO):
            def __init__(self, raw):
                super().__init__(raw)
                self.headers = {'Content-Encoding': 'gzip', 'Content-Length': str(len(raw))}

        class GzipTransport:
            def open(self, request, timeout):
                return GzipResponse(compressed)

        cli = ph.Client(opener=GzipTransport())
        loaded = cli.json('/assets')
        self.assertEqual(loaded, payload)

        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as tmp:
            ph.save_cached_catalog(tmp, payload)
            from_disk = ph.load_cached_catalog(tmp, max_age_sec=60.0)
            self.assertEqual(from_disk, payload)

        cats = ph.extract_categories(payload)
        self.assertEqual(cats[0], {'outdoor': 1, 'skies': 1})
        self.assertEqual(cats[1], {'collection: forest': 1, 'wood': 1})
        self.assertEqual(cats[2], {'furniture': 1})
        thumb_u = ph.thumbnail_url('dawn_sky', payload['dawn_sky'], size=256, fmt='jpg')
        self.assertIn('width=256', thumb_u)
        self.assertIn('format=jpg', thumb_u)

    def test_polyhaven_mini_library_categories_filter_and_async_thumbs(self):
        import time
        from PySide6.QtCore import Qt
        from PySide6.QtGui import QImage, QColor
        from soul_asset_browser.polyhaven_ui import PolyHavenDialog

        mock_assets = {
            'dawn_sky': {'type': 0, 'name': 'Dawn Sky', 'categories': ['outdoor', 'skies'], 'tags': ['sun'], 'download_count': 900, 'max_resolution': [16384, 8192]},
            'studio_01': {'type': 0, 'name': 'Studio Light', 'categories': ['indoor', 'studio'], 'tags': ['softbox'], 'download_count': 300, 'max_resolution': [8192, 4096]},
            'oak_wood': {'type': 1, 'name': 'Oak Wood', 'categories': ['wood', 'collection: pine_forest'], 'tags': ['plank'], 'download_count': 700, 'max_resolution': [4096, 4096]},
            'old_brick': {'type': 1, 'name': 'Old Brick', 'categories': ['brick'], 'tags': ['wall'], 'download_count': 400, 'max_resolution': [8192, 8192]},
            'chair_01': {'type': 2, 'name': 'Wooden Chair', 'categories': ['furniture'], 'tags': ['seat'], 'download_count': 600, 'max_resolution': [4096, 4096]},
        }

        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as tmp:
            dlg = PolyHavenDialog()
            try:
                dlg._cache_dir = Path(tmp)
                dlg._thumb_loader._thumbs_dir = Path(tmp) / 'thumbs'
                dlg._thumb_loader._thumbs_dir.mkdir(parents=True, exist_ok=True)

                # Catalog-only UI: no Website tab, no QTabWidget tabs, no address bar
                self.assertFalse(hasattr(dlg, 'tabs'))
                self.assertFalse(hasattr(dlg, 'web'))
                self.assertFalse(hasattr(dlg, 'address'))
                self.assertTrue(dlg.preview_sidebar.isHidden())

                dlg._catalog_loaded(mock_assets, save_disk=False)
                self.assertEqual(dlg._catalog_model.rowCount(), 5)
                self.assertEqual(dlg.cat_tree.topLevelItemCount(), 4)  # All Assets, HDRIs, Textures, Models

                # Pre-populate a cached 256px JPG on disk and verify _PolyHavenThumbLoader delivers asynchronously
                img = QImage(128, 128, QImage.Format.Format_RGB888)
                img.fill(QColor(80, 140, 200))
                img.save(str(dlg._thumb_loader._thumbs_dir / 'dawn_sky_256.jpg'), 'JPEG', 90)

                dlg._thumb_loader.resume()
                idx0 = dlg._catalog_model.index(0, 0)
                self.assertEqual(dlg._catalog_model.data(idx0, Qt.UserRole), 'dawn_sky')
                dlg._catalog_model.data(idx0, Qt.DecorationRole)
                deadline = time.perf_counter() + 2.0
                while time.perf_counter() < deadline:
                    app.processEvents()
                    if dlg._catalog_model.cached_pixmap('dawn_sky') is not None:
                        break
                    time.sleep(0.01)
                self.assertIsNotNone(dlg._catalog_model.cached_pixmap('dawn_sky'))

                # Filter via subcategory in cat_tree (Textures -> Brick)
                tex_node = dlg.cat_tree.topLevelItem(2)
                brick_item = next(
                    tex_node.child(i) for i in range(tex_node.childCount())
                    if 'Brick' in tex_node.child(i).text(0)
                )
                dlg.cat_tree.setCurrentItem(brick_item)
                self.assertEqual(dlg._catalog_model.rowCount(), 1)
                self.assertEqual(dlg._catalog_model._items[0][0], 'old_brick')
                self.assertEqual(dlg.kind.currentData(), 1)

                # Search query narrows within active category
                dlg.search.setText('nomatch')
                dlg._filter()
                self.assertEqual(dlg._catalog_model.rowCount(), 0)
            finally:
                dlg.shutdown()

    def test_polyhaven_3level_category_tree_expansion_and_filter_speed(self):
        import time
        from PySide6.QtCore import Qt
        from soul_asset_browser.polyhaven_ui import PolyHavenDialog, CategoryTreeWidget

        # Build 2,400 synthetic Poly Haven entries covering types, categories, subcategories, collections
        synth = {}
        cats_pool = [
            ['outdoor', 'skies'],
            ['outdoor', 'nature'],
            ['indoor', 'studio'],
            ['wood', 'plank', 'collection: pine_forest'],
            ['wood', 'bark'],
            ['brick', 'wall', 'damaged'],
            ['furniture', 'chair', 'modern'],
        ]
        for i in range(2400):
            t = i % 3
            c = cats_pool[(i + t) % len(cats_pool)]
            synth[f'asset_{i:04d}'] = {
                'type': t,
                'name': f'Asset {i:04d}',
                'categories': c,
                'tags': [c[0], 'pbr' if t == 1 else 'prop'],
                'download_count': 5000 - i,
                'date_published': 1700000000 + i,
                'max_resolution': [16384 if i % 4 == 0 else 4096, 4096],
            }

        tree_data = ph.extract_category_tree(synth)
        self.assertEqual(sum(tree_data[k]['count'] for k in (0, 1, 2)), 2400)
        self.assertEqual(tree_data[0]['count'], 800)
        self.assertEqual(tree_data[1]['count'], 800)
        self.assertEqual(tree_data[2]['count'], 800)
        outdoor_entry = next(c for c in tree_data[0]['categories'] if c['name'] == 'outdoor')
        self.assertGreater(len(outdoor_entry['subcategories']), 0)

        dlg = PolyHavenDialog()
        try:
            dlg._catalog_loaded(synth, save_disk=False)
            self.assertEqual(dlg._catalog_model.rowCount(), 2400)
            self.assertIsInstance(dlg.cat_tree, CategoryTreeWidget)

            # Verify 3-level hierarchy: All Assets -> Type -> Main Category -> Subcategory
            hdris_item = dlg.cat_tree.topLevelItem(1)
            self.assertGreater(hdris_item.childCount(), 0)
            first_cat = hdris_item.child(0)
            first_cat.setExpanded(True)
            key = first_cat.data(0, Qt.UserRole)
            self.assertIn(key, dlg.cat_tree.snapshot_expansion())

            # Rebuild preserves expanded state
            dlg._rebuild_category_tree()
            rebuilt_hdris = dlg.cat_tree.topLevelItem(1)
            self.assertTrue(rebuilt_hdris.isExpanded())
            rebuilt_cat = next(
                rebuilt_hdris.child(i) for i in range(rebuilt_hdris.childCount())
                if rebuilt_hdris.child(i).data(0, Qt.UserRole) == key
            )
            self.assertTrue(rebuilt_cat.isExpanded())

            # Verify type pills, sort combo, and card size slider
            dlg.type_pills[1].click()
            self.assertEqual(dlg._catalog_model.rowCount(), 800)

            dlg.sort_combo.setCurrentIndex(dlg.sort_combo.findData('name'))
            app.processEvents()
            first_slug = dlg._catalog_model.data(dlg._catalog_model.index(0, 0), Qt.UserRole)
            self.assertEqual(first_slug, 'asset_0001')

            dlg.card_size_slider.setValue(204)
            app.processEvents()
            self.assertEqual(dlg._card_delegate._card_edge, 204)
            self.assertEqual(dlg._catalog_model._thumb_edge, 204)

            # Verify < 25ms filter latency on 2,400 entries (typically < 5ms)
            dlg.type_pills[None].click()
            dlg.search.setText('brick')
            t0 = time.perf_counter()
            dlg._filter()
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            self.assertLess(elapsed_ms, 25.0)
            self.assertGreater(dlg._catalog_model.rowCount(), 0)
        finally:
            dlg.shutdown()

    def test_polyhaven_local_badge_instant_defaults_and_preferred_res_fmt(self):
        from PySide6.QtCore import Qt
        from soul_asset_browser.polyhaven_ui import PolyHavenDialog

        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as tmp:
            root = Path(tmp) / 'lib'
            ph_meta_dir = root / '.soulassetlib' / 'polyhaven'
            ph_meta_dir.mkdir(parents=True, exist_ok=True)
            (ph_meta_dir / 'dawn_sky-4k-exr.json').write_text(
                json.dumps({'asset_id': 'dawn_sky', 'variant': '4K-exr'}), encoding='utf-8'
            )
            manifest_dir = ph_meta_dir / 'manifest_cache'
            manifest_dir.mkdir(parents=True, exist_ok=True)

            # Pre-seed a manifest cache for studio_01 and oak_wood so _select skips network
            hdri_files = {
                'hdri': {
                    '2k': {'hdr': {'url': 'https://dl.polyhaven.org/file/ph-assets/HDRIs/hdr/2k/s_2k.hdr', 'size': 2_000_000},
                           'exr': {'url': 'https://dl.polyhaven.org/file/ph-assets/HDRIs/exr/2k/s_2k.exr', 'size': 4_000_000}},
                    '4k': {'hdr': {'url': 'https://dl.polyhaven.org/file/ph-assets/HDRIs/hdr/4k/s_4k.hdr', 'size': 8_000_000},
                           'exr': {'url': 'https://dl.polyhaven.org/file/ph-assets/HDRIs/exr/4k/s_4k.exr', 'size': 16_000_000}},
                }
            }
            tex_files = {
                'Diffuse': {
                    '2k': {'jpg': {'url': 'https://dl.polyhaven.org/file/ph-assets/Textures/jpg/2k/o_2k.jpg', 'size': 1_500_000}},
                    '4k': {'jpg': {'url': 'https://dl.polyhaven.org/file/ph-assets/Textures/jpg/4k/o_4k.jpg', 'size': 6_000_000},
                           'png': {'url': 'https://dl.polyhaven.org/file/ph-assets/Textures/png/4k/o_4k.png', 'size': 12_000_000}},
                }
            }
            ph.save_cached_manifest(manifest_dir, 'studio_01', hdri_files)
            ph.save_cached_manifest(manifest_dir, 'oak_wood', tex_files)

            self.assertEqual(ph.scan_downloaded_slugs([str(root)]), {'dawn_sky'})

            mock_assets = {
                'dawn_sky': {'type': 0, 'name': 'Dawn Sky', 'categories': ['outdoor'], 'download_count': 900, 'max_resolution': [8192, 4096]},
                'studio_01': {'type': 0, 'name': 'Studio Light', 'categories': ['indoor'], 'download_count': 600, 'max_resolution': [4096, 2048]},
                'oak_wood': {'type': 1, 'name': 'Oak Wood', 'categories': ['wood'], 'download_count': 500, 'max_resolution': [4096, 4096]},
            }

            dlg = PolyHavenDialog()
            try:
                dlg.set_libraries(
                    [('Lib', str(root))],
                    current_folder=str(root),
                    user_libs=[{'name': 'Lib', 'path': str(root), 'enabled': True, 'read_only': False}],
                )
                dlg._catalog_loaded(mock_assets, save_disk=False)

                # Local ownership badge role (UserRole + 3)
                self.assertTrue(dlg._catalog_model.data(dlg._catalog_model.index(0, 0), Qt.UserRole + 3))
                self.assertFalse(dlg._catalog_model.data(dlg._catalog_model.index(1, 0), Qt.UserRole + 3))

                # User chooses 2K HDR, ensure instant defaults + subsequent selection preserve preference
                dlg._preferred_res = '2K'
                dlg._preferred_fmt = 'HDR'
                dlg._apply_instant_type_defaults('studio_01', mock_assets['studio_01'])
                self.assertEqual(dlg.resolution.currentText(), '2K')
                self.assertEqual(dlg.format.currentText(), 'HDR')

                # Feed loaded manifest details directly and verify preview sidebar opens + Download & Import
                details = ('studio_01', mock_assets['studio_01'], ph.make_options(mock_assets['studio_01'], hdri_files))
                dlg._loaded(details)
                self.assertFalse(dlg.preview_sidebar.isHidden())
                self.assertEqual(dlg.preview_sidebar.name_label.text(), 'Studio Light')
                self.assertEqual(dlg.preview_sidebar.slug_label.text(), 'studio_01')
                self.assertEqual(dlg.resolution.currentText(), '2K')
                self.assertEqual(dlg.format.currentText(), 'HDR')
                self.assertTrue(dlg.save.isEnabled())
                self.assertTrue(dlg.btn_download_import.isEnabled())
                self.assertIn('MB', dlg.summary.text())
            finally:
                dlg.shutdown()

    def test_hdri_multi_resolution_grouping_and_preview_versions_and_deletion(self):
        from soul_asset_browser.preview_panel import PreviewPanel
        from soul_asset_browser.libraries.base import entry_paths
        from soul_asset_browser.libraries.user import UserLibraryProvider

        # 1) Poly Haven HDRI downloaded at 4K EXR and 8K EXR groups into ONE card + tracks all manifests
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as root:
            f4k = ph._file(record('studio1_4k.exr', b'data-4k'))
            f8k = ph._file(record('studio1_8k.exr', b'data-8k'))
            client = ph.Client(opener=Transport({f4k.url: b'data-4k', f8k.url: b'data-8k'}))
            ph.download(client, 'studio1', {'type': 0, 'name': 'Studio 1'}, ph.Option('4k', 'EXR', (f4k,), f4k.path), root)
            ph.download(client, 'studio1', {'type': 0, 'name': 'Studio 1'}, ph.Option('8k', 'EXR', (f8k,), f8k.path), root)

            provider = GenericLibraryProvider('Poly Haven', root)
            entries = [e for e in provider.scan() if e.asset_type != 'folder']
            self.assertEqual(len(entries), 1)
            e = entries[0]
            self.assertEqual(e.asset_type, 'hdri')
            self.assertEqual(len(e.metadata.get('hdri_versions', [])), 2)
            self.assertEqual(e.metadata['resolutions'], ['8K EXR', '4K EXR'])
            self.assertEqual(len(e.metadata.get('polyhaven_manifests', [])), 2)
            self.assertEqual(provider.get_asset_files(e)['file'], str(Path(root).resolve() / 'studio1_8k.exr'))

            # PreviewPanel displays Versions list like Presets and switches active file on click
            panel = PreviewPanel()
            panel.set_entry(e)
            self.assertFalse(panel._versions_wrap.isHidden())
            self.assertEqual(panel._versions_list.count(), 2)
            panel._versions_list.setCurrentRow(1)  # 4K EXR
            self.assertEqual(e.metadata['selected_resolution'], '4K EXR')
            self.assertEqual(provider.get_asset_files(e)['file'], str(Path(root).resolve() / 'studio1_4k.exr'))

            # Deletion identity paths cover BOTH HDRI files AND both .soulassetlib/polyhaven/*.json manifests
            ep = [os.path.normpath(p) for p in entry_paths(e)]
            for mp in e.metadata['polyhaven_manifests']:
                self.assertIn(os.path.normpath(mp), ep)
            self.assertIn(os.path.normpath(str(Path(root).resolve() / 'studio1_4k.exr')), ep)
            self.assertIn(os.path.normpath(str(Path(root).resolve() / 'studio1_8k.exr')), ep)

        # 2) Regular user library HDRI folder with studio1_4k.hdr + studio1_8k.exr groups into ONE card
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as uroot:
            hdir = Path(uroot) / 'hdris'
            hdir.mkdir()
            (hdir / 'studio1_4k.hdr').write_bytes(b'hdr-4k')
            (hdir / 'studio1_8k.exr').write_bytes(b'exr-8k')
            uprov = UserLibraryProvider('UserLib', uroot)
            uentries = [e for e in uprov.scan() if e.asset_type != 'folder']
            self.assertEqual(len(uentries), 1)
            self.assertEqual(uentries[0].name, 'studio1')
            self.assertEqual(uentries[0].metadata['resolutions'], ['8K EXR', '4K HDR'])

    def test_polyhaven_footer_primary_button_and_sidebar_carousel(self):
        from PySide6.QtGui import QImage, QPixmap, QColor
        from soul_asset_browser.polyhaven_ui import PolyHavenDialog
        from soul_asset_browser.theme import theme

        dlg = PolyHavenDialog()
        try:
            # Default thumbnail size is set to max (240)
            self.assertEqual(dlg.card_size_slider.value(), dlg.card_size_slider.maximum())
            self.assertEqual(dlg._card_delegate._card_edge, 240)
            self.assertEqual(dlg._catalog_model._thumb_edge, 240)

            # Primary CTA is "Download to Library"; secondary is "Download & Import"
            self.assertEqual(dlg.save.styleSheet(), theme.primary_btn_style())
            self.assertEqual(dlg.btn_download_import.styleSheet(), theme.secondary_btn_style())

            # Sidebar carousel switches slides via prev/next and filmstrip buttons
            pm1 = QPixmap.fromImage(QImage(64, 64, QImage.Format.Format_ARGB32))
            pm1.fill(QColor(200, 60, 60, 255))
            pm2 = QPixmap.fromImage(QImage(64, 64, QImage.Format.Format_ARGB32))
            pm2.fill(QColor(60, 200, 60, 255))
            dlg.preview_sidebar.reset_carousel(pm1)
            dlg.preview_sidebar.set_carousel_slide(1, 2, pm2)
            self.assertFalse(dlg.preview_sidebar._carousel_nav_widget.isHidden())
            self.assertFalse(dlg.preview_sidebar._filmstrip_widget.isHidden())
            self.assertEqual(dlg.preview_sidebar.carousel_counter.text(), '1 / 2')
            dlg.preview_sidebar.step_slide(1)
            self.assertEqual(dlg.preview_sidebar.carousel_counter.text(), '2 / 2')
            dlg.preview_sidebar.select_slide(0)
            self.assertEqual(dlg.preview_sidebar.carousel_counter.text(), '1 / 2')

            # Drag & drop disabled on catalog views so clicking/dragging never spawns ghost Houdini popups
            self.assertFalse(dlg.results.dragEnabled())
            self.assertFalse(dlg.cat_tree.dragEnabled())

            # Clicking sidebar preview opens in-window fullscreen lightbox with visible Prev/Next/Close controls
            from PySide6.QtCore import Qt, QEvent, QPointF
            from PySide6.QtGui import QMouseEvent
            ev = QMouseEvent(
                QEvent.Type.MouseButtonRelease,
                QPointF(10, 10),
                QPointF(10, 10),
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.NoButton,
                Qt.KeyboardModifier.NoModifier,
            )
            self.assertTrue(dlg.preview_sidebar.eventFilter(dlg.preview_sidebar.preview_label, ev))
            lb = dlg.preview_sidebar._lightbox
            self.assertIsNotNone(lb)
            self.assertIs(lb.parentWidget(), dlg)
            self.assertFalse(lb.isWindow())
            self.assertEqual(lb.geometry(), dlg.rect())
            self.assertFalse(lb.btn_prev.isHidden())
            self.assertFalse(lb.btn_next.isHidden())
            self.assertFalse(lb.btn_close.isHidden())
            self.assertEqual(lb.lbl_counter.text(), '1 / 2')
            lb.btn_next.click()
            self.assertEqual(lb.lbl_counter.text(), '2 / 2')
            self.assertEqual(dlg.preview_sidebar._slide_index, 1)
            lb.btn_prev.click()
            self.assertEqual(lb.lbl_counter.text(), '1 / 2')
            lb.btn_close.click()
            app.processEvents()
        finally:
            dlg.shutdown()

    def test_delete_pbr_map_hdri_version_and_del_key_shortcuts(self):
        from PySide6.QtCore import Qt, QEvent
        from PySide6.QtGui import QKeyEvent
        from soul_asset_browser.preview_panel import PreviewPanel, delete_map_from_entry, delete_version_from_entry

        trashed = []
        def _fake_trash(p):
            trashed.append(p)
            if os.path.isfile(p):
                os.remove(p)

        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as root:
            # 1) Poly Haven PBR material with 3 maps -> delete Displacement map & verify manifest pruned + card stays valid
            f_diff = ph._file(record('brick_diff.jpg', b'diff'), channel='basecolor')
            f_rough = ph._file(record('brick_rough.jpg', b'rough'), channel='roughness')
            f_disp = ph._file(record('brick_disp.jpg', b'disp'), channel='displacement')
            cli = ph.Client(opener=Transport({f_diff.url: b'diff', f_rough.url: b'rough', f_disp.url: b'disp'}))
            ph.download(cli, 'brick_wall', {'type': 1, 'name': 'Brick Wall'}, ph.Option('2k', 'JPG', (f_diff, f_rough, f_disp)), root)

            prov = GenericLibraryProvider('Poly Haven', root)
            entries = [e for e in prov.scan() if e.asset_type == 'pbr']
            self.assertEqual(len(entries), 1)
            entry = entries[0]

            deleted = delete_map_from_entry(entry, 'displacement', str(Path(root).resolve() / 'brick_disp.jpg'), trash_fn=_fake_trash)
            self.assertTrue(deleted)
            self.assertFalse((Path(root) / 'brick_disp.jpg').exists())
            self.assertNotIn('displacement', entry.metadata['channels'])

            # Re-scan: remaining 2 maps still load cleanly as a valid Poly Haven PBR asset!
            entries_after = [e for e in prov.scan() if e.asset_type == 'pbr']
            self.assertEqual(len(entries_after), 1)
            self.assertNotIn('displacement', entries_after[0].metadata['channels'])
            self.assertIn('basecolor', entries_after[0].metadata['channels'])

            # 2) Del key in PreviewPanel._maps_list and _versions_list routes directly to deletion
            panel = PreviewPanel()
            with patch('soul_asset_browser.fs_utils.move_to_trash', side_effect=_fake_trash):
                panel.set_entry(entries_after[0])
                # Find Roughness row and press Delete key
                for i in range(panel._maps_list.count()):
                    if 'Roughness' in panel._maps_list.item(i).text():
                        panel._maps_list.setCurrentRow(i)
                        break
                ev = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Delete, Qt.KeyboardModifier.NoModifier)
                self.assertTrue(panel.eventFilter(panel._maps_list, ev))
                self.assertNotIn('roughness', entries_after[0].metadata['channels'])

            # 3) Multi-version HDRI delete_version_from_entry trashes 8K file+manifest and keeps 4K active
            f4k = ph._file(record('sky_4k.exr', b'sky4'))
            f8k = ph._file(record('sky_8k.exr', b'sky8'))
            cli2 = ph.Client(opener=Transport({f4k.url: b'sky4', f8k.url: b'sky8'}))
            ph.download(cli2, 'sky_01', {'type': 0, 'name': 'Sky 01'}, ph.Option('4k', 'EXR', (f4k,), f4k.path), root)
            ph.download(cli2, 'sky_01', {'type': 0, 'name': 'Sky 01'}, ph.Option('8k', 'EXR', (f8k,), f8k.path), root)
            hentries = [e for e in prov.scan() if e.asset_type == 'hdri']
            self.assertEqual(len(hentries), 1)
            he = hentries[0]
            delete_version_from_entry(he, '8K EXR', trash_fn=_fake_trash)
            self.assertFalse((Path(root) / 'sky_8k.exr').exists())
            self.assertTrue((Path(root) / 'sky_4k.exr').exists())
            self.assertEqual(he.metadata['selected_resolution'], '4K EXR')
            self.assertEqual(prov.get_asset_files(he)['file'], str(Path(root).resolve() / 'sky_4k.exr'))

    def test_cop_drop_on_file_node_overrides_path_with_single_prompt(self):
        import contextlib
        from unittest.mock import MagicMock
        hou = MagicMock()
        hou.isUIAvailable = lambda: True
        @contextlib.contextmanager
        def _disabler():
            yield
        hou.undos.disabler = _disabler
        hou.undos.group = lambda *a, **k: _disabler()

        # Simulate Copernicus 'file' COP node inside a Cop network
        cop_net = MagicMock()
        cop_net.childTypeCategory.return_value.name.return_value = 'Cop'
        file_node = MagicMock()
        filename_parm = MagicMock()
        single_parm = MagicMock()
        aovs_parm = MagicMock()
        aovs_parm.eval.return_value = 0
        aov_name_parm = MagicMock()
        aov_name_parm.evalAsString.return_value = ''
        file_node.parm.side_effect = lambda n: {
            'filename': filename_parm, 'singleimage': single_parm,
            'aovs': aovs_parm, 'aov1': aov_name_parm,
        }.get(n)
        file_node.parms.return_value = [filename_parm]
        filename_parm.name.return_value = 'filename'
        filename_parm.description.return_value = 'Filename'
        filename_parm.eval.return_value = ''

        with patch.dict(sys.modules, {'hou': hou}):
            from soul_asset_browser import asset_loader
            from soul_asset_browser.libraries.base import AssetEntry

            loader = asset_loader.AssetLoader()
            loader._drop_is_viewport = False
            loader._drop_light_target = file_node
            entry = AssetEntry(
                name='brick_wall', asset_type='pbr', folder_path='/assets/brick',
                preview_path=None, metadata={
                    'channels': {
                        'basecolor': {'2K': '/assets/brick/diff.jpg'},
                        'normal': {'2K': '/assets/brick/nor.jpg'},
                    },
                    'resolutions': ['2K'],
                    'selected_resolution': '2K',
                },
            )
            prompt_calls = []
            def _fake_prompt(_e, maps, return_is_all=False):
                prompt_calls.append(return_is_all)
                picked = [m for m in maps if m[0] == 'normal']
                return (picked, False) if return_is_all else picked

            with patch.object(asset_loader, '_network_editor_pwd', return_value=cop_net), \
                 patch.object(loader, '_prompt_pbr_map_choice', side_effect=_fake_prompt):
                res = loader.load(entry, 'Karma', use_absolute=True)
                self.assertIs(res, file_node)
                # Prompt MUST appear only ONCE and NO new node must be created
                self.assertEqual(len(prompt_calls), 1)
                cop_net.createNode.assert_not_called()
                filename_parm.set.assert_called_with('/assets/brick/nor.jpg')
                aov_name_parm.set.assert_called_with('C')

    def test_polyhaven_map_checklist_preferences_and_mouse_back_forward(self):
        from PySide6.QtCore import Qt, QEvent, QPointF
        from PySide6.QtGui import QMouseEvent
        from soul_asset_browser.polyhaven_ui import PolyHavenDialog

        # Model with textured dependencies infers map channels
        tree = {
            'usdc': {'2k': {'usdc': record('table_2k.usdc', b'usd', include={
                'textures/table_diff_2k.jpg': record('table_diff_2k.jpg', b'diffdata'),
                'textures/table_nor_gl_2k.exr': record('table_nor_gl_2k.exr', b'normdata'),
                'textures/table_rough_2k.jpg': record('table_rough_2k.jpg', b'roughdata'),
                'textures/table_disp_2k.exr': record('table_disp_2k.exr', b'dispdata'),
            })}},
            'fbx': {'2k': {'fbx': record('table_2k.fbx', b'fbxdata')}},
        }
        info = {'type': 2, 'name': 'Wooden Table', 'categories': ['furniture']}
        opts = ph.make_options(info, tree)
        usdc_opt = next(o for o in opts if o.format == 'USDC')
        self.assertEqual(ph.option_channels(usdc_opt), ['basecolor', 'normal', 'roughness', 'displacement'])

        dlg = PolyHavenDialog()
        try:
            # Apply Preferences: prefer USD + 2K + ONLY basecolor & normal maps
            dlg.apply_preferences(model_fmt='USD', tex_res='2K', preferred_maps=['basecolor', 'normal'])
            dlg._catalog = {
                'wooden_table': info,
                'dawn_sky': {'type': 0, 'name': 'Dawn Sky', 'categories': ['outdoor']},
                'old_brick': {'type': 1, 'name': 'Old Brick', 'categories': ['brick']},
            }
            dlg._build_catalog_index()
            dlg._rebuild_category_tree()
            dlg._loaded(('wooden_table', info, opts))

            # Format picked USDC (alias for USD), maps checklist pre-checked ONLY basecolor & normal
            self.assertEqual(dlg.format.currentText(), 'USDC')
            self.assertFalse(dlg.preview_sidebar._maps_section_wrap.isHidden())
            self.assertTrue(dlg.preview_sidebar._map_checks['basecolor'].isChecked())
            self.assertTrue(dlg.preview_sidebar._map_checks['normal'].isChecked())
            self.assertFalse(dlg.preview_sidebar._map_checks['roughness'].isChecked())
            self.assertFalse(dlg.preview_sidebar._map_checks['displacement'].isChecked())

            filtered_opt = dlg._option()
            paths = [f.path for f in filtered_opt.files]
            self.assertIn('table_2k.usdc', paths)
            self.assertIn('textures/table_diff_2k.jpg', paths)
            self.assertIn('textures/table_nor_gl_2k.exr', paths)
            self.assertNotIn('textures/table_rough_2k.jpg', paths)
            self.assertNotIn('textures/table_disp_2k.exr', paths)

            # Toggling Roughness ON updates option immediately
            dlg.preview_sidebar._map_checks['roughness'].setChecked(True)
            paths2 = [f.path for f in dlg._option().files]
            self.assertIn('textures/table_rough_2k.jpg', paths2)

            # Mouse Back / Forward navigates Poly Haven category history cleanly
            hdris_item = dlg.cat_tree.topLevelItem(1)
            textures_item = dlg.cat_tree.topLevelItem(2)
            dlg.cat_tree.setCurrentItem(hdris_item)
            dlg.cat_tree.setCurrentItem(textures_item)
            ev_back = QMouseEvent(
                QEvent.Type.MouseButtonPress, QPointF(5, 5), QPointF(5, 5),
                Qt.MouseButton.BackButton, Qt.MouseButton.BackButton, Qt.KeyboardModifier.NoModifier,
            )
            ev_fwd = QMouseEvent(
                QEvent.Type.MouseButtonPress, QPointF(5, 5), QPointF(5, 5),
                Qt.MouseButton.ForwardButton, Qt.MouseButton.ForwardButton, Qt.KeyboardModifier.NoModifier,
            )
            self.assertTrue(dlg.eventFilter(dlg.results.viewport(), ev_back))
            self.assertEqual(dlg.kind.currentData(), 0)
            self.assertTrue(dlg.eventFilter(dlg.results.viewport(), ev_fwd))
            self.assertEqual(dlg.kind.currentData(), 1)
        finally:
            dlg.shutdown()

    def test_main_panel_builds_prefs_tab_and_mouse_back_forward(self):
        from PySide6.QtCore import Qt, QEvent, QPointF
        from PySide6.QtGui import QMouseEvent
        import soul_asset_browser.main_panel as mp

        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as tmp:
            orig_cfg = mp._USER_LIBS_FILE
            mp._USER_LIBS_FILE = str(Path(tmp) / 'user_libraries.json')
            try:
                content = mp._BrowserContent()
                try:
                    # Verify Poly Haven prefs controls were constructed cleanly
                    self.assertEqual(content._pref_ph_model_fmt.currentText(), 'USD')
                    self.assertEqual(content._pref_ph_tex_res.currentText(), '4K')
                    self.assertIn('basecolor', content._pref_ph_map_checks)

                    # Verify Back / Forward mouse navigation replays recorded history snapshots
                    content._nav_history = [(['Lib', 'FolderA'], ''), (['Lib', 'FolderB'], '')]
                    content._nav_hist_idx = 1
                    restored = []
                    content._nav_tree.restore_selection = lambda p: restored.append(list(p))
                    ev_back = QMouseEvent(
                        QEvent.Type.MouseButtonPress, QPointF(5, 5), QPointF(5, 5),
                        Qt.MouseButton.BackButton, Qt.MouseButton.BackButton, Qt.KeyboardModifier.NoModifier,
                    )
                    ev_fwd = QMouseEvent(
                        QEvent.Type.MouseButtonPress, QPointF(5, 5), QPointF(5, 5),
                        Qt.MouseButton.ForwardButton, Qt.MouseButton.ForwardButton, Qt.KeyboardModifier.NoModifier,
                    )
                    self.assertTrue(content.eventFilter(content._grid._list.viewport(), ev_back))
                    self.assertEqual(restored[-1], ['Lib', 'FolderA'])
                    self.assertTrue(content.eventFilter(content._grid._list.viewport(), ev_fwd))
                    self.assertEqual(restored[-1], ['Lib', 'FolderB'])
                finally:
                    content.deleteLater()
            finally:
                mp._USER_LIBS_FILE = orig_cfg


if __name__ == '__main__':
    unittest.main()
