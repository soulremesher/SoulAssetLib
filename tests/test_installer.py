import importlib.util
from pathlib import Path
import json
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('soul_installer', ROOT / 'install_soulassetlib.py')
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)


class InstallerTest(unittest.TestCase):
    def test_registration_is_separate_and_preserves_previous_config(self):
        with tempfile.TemporaryDirectory(dir=ROOT / 'tests') as directory:
            packages = Path(directory) / 'packages'
            packages.mkdir()
            original = packages / 'external_package.json'
            original.write_text('original config', encoding='utf-8')
            target = installer.install(ROOT, directory)
            self.assertEqual(original.read_text(), 'original config')
            data = json.loads(target.read_text())
            self.assertEqual(data['path'], ROOT.as_posix())
            self.assertNotIn('env', data)
            target.write_text('previous Soul config', encoding='utf-8')
            installer.install(ROOT, directory)
            self.assertEqual(target.with_suffix('.json.bak').read_text(), 'previous Soul config')
            self.assertEqual(original.read_text(), 'original config')
