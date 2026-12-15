"""Ensure HP-OS Niri configs place quickshell backdrop surfaces in Niri's overview backdrop."""
import importlib.util
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('backdrop_migration', ROOT / 'packaging/migrate-niri-backdrop.py')
backdrop_migration = importlib.util.module_from_spec(spec)
spec.loader.exec_module(backdrop_migration)


class NiriBackdropLayerTests(unittest.TestCase):
    def test_packaged_niri_kdl_has_backdrop_rule(self):
        packaged = (ROOT / 'packaging/niri.kdl').read_text()
        self.assertIn('match namespace="quickshell:iiBackdrop"', packaged)
        self.assertIn('match namespace="quickshell:wBackdrop"', packaged)
        self.assertIn('place-within-backdrop true', packaged)

    def test_existing_pre_320_config_migrates_idempotently_and_validates(self):
        packaged = (ROOT / 'packaging/niri.kdl').read_text()
        legacy = packaged.replace(backdrop_migration.RULE, '', 1)
        self.assertNotIn('place-within-backdrop', legacy)
        with tempfile.TemporaryDirectory() as root:
            base = Path(root)
            (base / 'config.d').mkdir()
            (base / 'config.d/50-startup.kdl').write_text('// startup\n')
            path = base / 'config.kdl'
            path.write_text(legacy)
            path.chmod(0o600)
            self.assertTrue(backdrop_migration.migrate(path))
            updated = path.read_text()
            self.assertIn('match namespace="quickshell:iiBackdrop"', updated)
            self.assertIn('place-within-backdrop true', updated)
            self.assertEqual(path.with_name('config.kdl.before-backdrop-layer').read_text(), legacy)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertFalse(backdrop_migration.migrate(path))
            self.assertEqual(path.read_text(), updated)
            niri = shutil.which('niri')
            if niri:
                subprocess.run([niri, 'validate', '--config', str(path)], check=True)

    def test_unrelated_or_already_customized_config_is_preserved(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'config.kdl'
            for custom in (
                '// existing HP-OS preferences\n',
                'layer-rule {\n    match namespace="quickshell:iiBackdrop"\n    opacity 0.5\n}\nspawn-at-startup "hp-os" "run"\n',
            ):
                path.write_text(custom)
                self.assertFalse(backdrop_migration.migrate(path))
                self.assertEqual(path.read_text(), custom)


if __name__ == '__main__':
    unittest.main()
