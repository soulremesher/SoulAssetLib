import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'python3.11libs'))
from soul_asset_browser.libraries.user import UserLibraryProvider
from soul_asset_browser.libraries.generic import GenericLibraryProvider
from soul_asset_browser.scan_cache import _provider_scan_identity
from soul_asset_browser import session_snapshot


class BlendLibraryTests(unittest.TestCase):
    def test_model_and_material_are_distinct_cards(self):
        with tempfile.TemporaryDirectory(dir=ROOT / 'tests') as folder:
            root = Path(folder)
            (root / 'chair.blend').write_bytes(b'fixture')
            (root / 'chair_diff_1k.jpg').write_bytes(b'image fixture')
            (root / 'chair_rough_1k.jpg').write_bytes(b'image fixture')
            (root / 'info.json').write_text(json.dumps({'type': 2}))
            provider = GenericLibraryProvider(name='test', root=folder)
            entries = provider.scan()
            model = next(e for e in entries if e.asset_type == 'model')
            material = next(e for e in entries if e.asset_type == 'pbr')
            self.assertEqual(model.name, 'chair (.blend)')
            self.assertNotEqual(model.name, material.name)
            self.assertEqual(model.folder_path, material.folder_path)
            self.assertTrue(model.metadata['file'].endswith('chair.blend'))

    def test_upgrade_invalidates_scan_and_session_identities(self):
        provider = UserLibraryProvider(name='test', root=str(ROOT))
        current = _provider_scan_identity(provider)
        session = session_snapshot.identity(provider)
        with patch.object(UserLibraryProvider, 'DETECTION_VERSION', 5):
            self.assertNotEqual(current, _provider_scan_identity(provider))
            self.assertNotEqual(session, session_snapshot.identity(provider))
