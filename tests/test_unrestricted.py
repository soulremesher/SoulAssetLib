import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'python3.11libs'))
from soul_asset_browser import monetization, usd_catalog, about, machine_config
from soul_tools import require_license


class UnrestrictedTests(unittest.TestCase):
    def test_large_library_clears_all_legacy_locks(self):
        entries = [types.SimpleNamespace(locked=True, asset_type='model') for _ in range(50000)]
        entries.append(types.SimpleNamespace(locked=True, asset_type='folder'))
        with patch.dict(os.environ, {'SOULASSETLIB_FORCE_CAP': '1'}):
            self.assertFalse(monetization.cap_active())
            self.assertTrue(monetization.can_add(10**12, 10**12))
            self.assertEqual(usd_catalog.mark_cap_locked(entries, lambda e: e.asset_type != 'folder'), 0)
            self.assertFalse(any(e.locked for e in entries))
            self.assertIs(usd_catalog.cap_import_entries(entries, entries), entries)

    def test_tools_and_about_have_no_upgrade_gate(self):
        self.assertTrue(monetization.tools_unlocked())
        self.assertTrue(require_license('Relink Files'))
        self.assertTrue(require_license('Collect Files'))
        self.assertFalse(monetization.claim_cap_prompt())
        self.assertIsNone(about.upgrade_url())
        self.assertEqual(about.edition_string(), 'SoulAssetLib - Unrestricted')

    def test_save_reservations_keep_conflict_and_readonly_guards(self):
        with tempfile.TemporaryDirectory(dir=ROOT / 'tests') as folder:
            root = Path(folder)
            config = {'libraries': [dict(name='Local', path=str(root)),
                        dict(name='ReadOnly', path=str(root / 'vendor'), read_only=True)]}
            with patch.object(usd_catalog, '_package_root', return_value=folder), \
                 patch.object(usd_catalog, '_saved_config', return_value=config), \
                 patch.object(usd_catalog, '_expand_root', side_effect=lambda p: p), \
                 patch.object(machine_config, 'disabled_names', return_value=set()):
                path = str(root / 'material.json')
                reserve = lambda p: usd_catalog.reserve_cap_saves_result([p], [], lambda e: True)
                self.assertEqual(reserve(path), '')
                self.assertEqual(reserve(path), 'pending')
                usd_catalog.release_failed_cap_saves([path])
                self.assertEqual(reserve(path), '')
                usd_catalog.release_failed_cap_saves([path])
                Path(path).write_text('existing')
                self.assertEqual(reserve(path), '')
                self.assertEqual(reserve(path), 'pending')
                usd_catalog.release_failed_cap_saves([path])
                self.assertEqual(reserve(str(root / 'vendor' / 'asset.json')), 'library')
                self.assertEqual(reserve(str(root.parent / 'outside.json')), 'library')
                with patch.object(machine_config, 'disabled_names', return_value={'Local'}):
                    self.assertEqual(reserve(path), 'library')
                usd_catalog._cap_saves.pop(usd_catalog._path_key(folder), None)
