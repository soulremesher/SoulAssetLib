import ast
import contextlib
from pathlib import Path
import sys
import tempfile
import types
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'python3.11libs'))
from soul_asset_browser.libraries.generic import GenericLibraryProvider
from soul_asset_browser.libraries.base import AssetEntry
from soul_asset_browser.external_drop import classify_external_files


class HdriTests(unittest.TestCase):
    def test_explicit_hdri_folder_restores_environment_cards(self):
        with tempfile.TemporaryDirectory(dir=ROOT / 'tests') as temp:
            root = Path(temp) / 'HDRIS'
            root.mkdir()
            for name in ('studio_small_01_4k.exr', '086_hdrmaps_com_free_10K.exr'):
                (root / name).write_bytes(b'fixture')
            entries = GenericLibraryProvider('HDRIS', str(root)).scan()
            self.assertEqual([e.asset_type for e in entries], ['hdri', 'hdri'])
            external = classify_external_files([str(root / 'studio_small_01_4k.exr')])
            self.assertEqual(external[0].asset_type, 'hdri')

    def test_non_environment_exr_remains_texture(self):
        with tempfile.TemporaryDirectory(dir=ROOT / 'tests') as temp:
            path = Path(temp) / 'render_pass.exr'
            path.write_bytes(b'fixture')
            entry = classify_external_files([str(path)])[0]
            self.assertEqual(entry.asset_type, 'texture')

    def loader(self, matnet=None):
        # Execute the production routing methods in isolation from the licensed
        # HOM module; mock only the network and light creation boundary.
        source = ast.parse((ROOT / 'python3.11libs/soul_asset_browser/asset_loader.py').read_text(encoding='utf-8'))
        original = next(n for n in source.body if isinstance(n, ast.ClassDef) and n.name == 'AssetLoader')
        original.body = [n for n in original.body if isinstance(n, ast.FunctionDef) and n.name in ('_load_hdri', '_load_texture')]
        created, messages, textures = [], [], []
        category = object()
        def create(kind, name):
            node = types.SimpleNamespace(kind=kind, name=name, values={})
            node.parm = lambda name: types.SimpleNamespace(set=lambda value: node.values.update({name:value}))
            created.append(node)
            return node
        network = types.SimpleNamespace(childTypeCategory=lambda: category, children=lambda: created, createNode=create)
        hou = types.SimpleNamespace(lopNodeTypeCategory=lambda: category,
            undos=types.SimpleNamespace(group=lambda _: contextlib.nullcontext()),
            ui=types.SimpleNamespace(displayMessage=lambda message, **kwargs: messages.append(message)),
            severityType=types.SimpleNamespace(Warning='warning', Message='message'))
        namespace = {'__name__': 'soul_asset_browser.asset_loader', '__package__': 'soul_asset_browser',
                     'MaterialBuilder': types.SimpleNamespace(suspend_viewport_updates=lambda function: function),
                     'hou': hou, 'AssetEntry': AssetEntry, '_network_editor_pwd': lambda: network,
                     '_detect_matnet_context': lambda *args: matnet, '_safe_node_name': lambda name: name,
                     '_place_new_nodes': lambda *args, **kwargs: None}
        exec(compile(ast.Module(body=[original], type_ignores=[]), '<production HDRI routing>', 'exec'), namespace)
        loader = namespace['AssetLoader']()
        loader._relativize = lambda path, **kwargs: path
        loader._assign_file_to_selected_light = lambda path: False
        loader._get_builder = lambda name: None
        loader._drop_pos_in_network = lambda: None
        loader._wire_lop_after_selected = lambda net, node: setattr(node, 'wired', True)
        loader._load_texture_to_matnet = lambda *args: textures.append(args)
        return loader, created, messages, textures

    def test_cached_texture_card_creates_solaris_dome_without_selection(self):
        loader, created, messages, _ = self.loader()
        path = 'F:/Blender/Assets/HDRIS/studio_small_01_4k.exr'
        entry = AssetEntry('studio', 'texture', 'F:/Blender/Assets/HDRIS', metadata={'file':path})
        loader._load_texture(entry, 'Karma')
        self.assertEqual(len(created), 1)
        self.assertEqual(created[0].kind, 'domelight')
        self.assertEqual(created[0].values['xn__inputstexturefile_r3ah'], path)
        self.assertFalse(getattr(created[0], 'wired', False))
        self.assertFalse(messages)

    def test_hdrmaps_exr_outside_named_folder_creates_dome(self):
        loader, created, _, _ = self.loader()
        entry = AssetEntry('map', 'texture', 'F:/assets', metadata={'file':'F:/assets/086_hdrmaps_com_free_10K.exr'})
        loader._load_texture(entry, 'Karma')
        self.assertEqual(len(created), 1)

    def test_environment_in_shader_network_still_uses_texture_node(self):
        loader, created, messages, textures = self.loader(matnet='karma')
        entry = AssetEntry('studio', 'texture', 'F:/HDRIS', metadata={'file':'F:/HDRIS/studio.exr'})
        loader._load_texture(entry, 'Karma')
        self.assertEqual(len(textures), 1)
        self.assertFalse(created)
        self.assertFalse(messages)

    def test_empty_drop_does_not_update_an_unrelated_selected_light(self):
        loader, created, messages, _ = self.loader()
        loader._assign_file_to_selected_light = lambda path: True
        entry = AssetEntry('studio', 'texture', 'F:/HDRIS', metadata={'file':'F:/HDRIS/studio.exr'})
        loader._load_texture(entry, 'Karma')
        self.assertEqual(len(created), 1)
        self.assertFalse(messages)

    def test_hdri_thumbnail_generation_and_persistence_across_restart(self):
        import os
        from unittest.mock import MagicMock
        had_hou = 'hou' in sys.modules
        if not had_hou:
            sys.modules['hou'] = MagicMock()
            self.addCleanup(lambda: sys.modules.pop('hou', None))
        try:
            import PySide6
        except ImportError:
            forced = Path(sys.executable).parent / 'lib' / 'site-packages-forced'
            if forced.is_dir():
                sys.path.insert(0, str(forced))
            try:
                import PySide6
            except ImportError:
                self.skipTest('PySide6 is required for this test')

        try:
            os.add_dll_directory(str(Path(sys.executable).parent.parent / 'bin'))
        except Exception:
            pass

        try:
            import OpenImageIO as oiio
        except ImportError:
            oiio = None

        from soul_asset_browser.libraries.user import UserLibraryProvider
        from soul_asset_browser.thumbnail_batch import LibraryThumbnailWorker
        from soul_asset_browser.main_panel import _resolve_entry_preview
        from soul_asset_browser import hdri_preview

        with tempfile.TemporaryDirectory() as td:
            cache = os.path.join(td, 'cache')
            h1 = os.path.join(td, 'sunset.hdr')
            h2 = os.path.join(td, 'forest.hdr')
            shared_preview = os.path.join(td, 'preview.jpg')

            if oiio is not None:
                buf_p = oiio.ImageBuf(oiio.ImageSpec(32, 16, 3, oiio.FLOAT))
                oiio.ImageBufAlgo.fill(buf_p, (0.0, 1.0, 0.0))
                buf_p.write(shared_preview, oiio.UINT8)

                buf1 = oiio.ImageBuf(oiio.ImageSpec(32, 16, 3, oiio.FLOAT))
                oiio.ImageBufAlgo.fill(buf1, (1.0, 0.0, 0.0))
                buf1.write(h1)

                buf2 = oiio.ImageBuf(oiio.ImageSpec(32, 16, 3, oiio.FLOAT))
                oiio.ImageBufAlgo.fill(buf2, (0.0, 0.0, 1.0))
                buf2.write(h2)
            else:
                for path in (h1, h2, shared_preview):
                    with open(path, 'wb') as f:
                        f.write(b'#?RADIANCE\nFORMAT=32-bit_rle_rgbe\n\n-Y 1 +X 1\n\x00\x00\x00\x00')

            lib = UserLibraryProvider('HDRILib', td)
            hdri_entries = [e for e in lib.scan() if e.asset_type == 'hdri']
            self.assertEqual(len(hdri_entries), 2)
            for e in hdri_entries:
                self.assertNotEqual(e.preview_path, shared_preview)

            jobs = []
            for i, e in enumerate(hdri_entries):
                src, l_name, l_root = hdri_preview.thumb_source_for(e)
                jobs.append({'index': i, 'name': e.name, 'type': e.asset_type,
                             'preview': e.preview_path, 'source': src, 'library': l_name, 'root': l_root})

            worker = LibraryThumbnailWorker(jobs, cache, 256)
            if oiio is not None:
                worker.run()
                self.assertEqual(len(worker.results), 2)
                self.assertNotEqual(worker.results[0], worker.results[1])
                for idx, path in worker.results.items():
                    hdri_entries[idx].preview_path = path

                # Simulate restart: fresh scan with preview_path=None
                restarted_entries = [e for e in lib.scan() if e.asset_type == 'hdri']
                for e in restarted_entries:
                    _resolve_entry_preview(e, cache, '')
                    self.assertIsNotNone(e.preview_path)
                    self.assertTrue(os.path.isfile(e.preview_path))
                self.assertNotEqual(restarted_entries[0].preview_path, restarted_entries[1].preview_path)
