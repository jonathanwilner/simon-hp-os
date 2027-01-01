#!/usr/bin/env python3
import importlib.machinery
import importlib.util
import json
import pathlib
import subprocess
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('profile', HERE / 'prepare-profile.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class UbuntuN1xBootstrapTests(unittest.TestCase):
    def test_identity_is_data_and_pins_nvidia_bridge(self):
        with tempfile.TemporaryDirectory() as directory:
            run = pathlib.Path(directory)
            module.profile(
                run,
                'alice',
                '/home/alice',
                'a' * 40,
                '620.85.02',
                'sha256-h30YwEDEoCJG7wpY3zQ9xgajWTrbn8NCvEnm/Tb4vfI=',
            )
            values = json.loads((run / 'profile/identity.json').read_text())
            self.assertEqual(values['home.username'], 'alice')
            self.assertEqual(values['home.homeDirectory'], '/home/alice')
            self.assertEqual(values['targets.genericLinux.gpu.nvidia.version'], '620.85.02')
            source = (run / 'profile/flake.nix').read_text()
            self.assertIn('simon-hp-os/' + 'a' * 40, source)
            self.assertIn('homeModules.ubuntuN1x', source)
            self.assertNotIn('assistant-ost', source)

    def test_launcher_handles_home_with_spaces(self):
        with tempfile.TemporaryDirectory(prefix='hp os ') as directory:
            home = pathlib.Path(directory)
            (home / '.local/bin').mkdir(parents=True)
            (home / '.local/share/applications').mkdir(parents=True)
            module.launcher(home / 'run', home)
            subprocess.run(['sh', '-n', str(home / '.local/bin/hp-os-n1x-update')], check=True)
            desktop = (home / '.local/share/applications/hp-os-n1x-update.desktop').read_text()
            self.assertIn('Terminal=true', desktop)
            self.assertIn('Exec="', desktop)

    def test_scripts_syntax_and_guardrail_contracts(self):
        for script_name in ('bootstrap.sh', 'build-profile.sh', 'install-system.sh', 'update-nvidia-driver.sh'):
            script = HERE / script_name
            subprocess.run(['bash', '-n', str(script)], check=True)
        res = subprocess.run(['bash', str(HERE / 'bootstrap.sh'), '--help'], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0)
        self.assertIn('--upgrade-nvidia', res.stdout)

        res2 = subprocess.run(['bash', str(HERE / 'update-nvidia-driver.sh'), '--help'], capture_output=True, text=True)
        self.assertEqual(res2.returncode, 0)
        self.assertIn('--prebuilt-sha256', res2.stdout)

        driver = json.loads((HERE / 'driver.json').read_text())
        self.assertEqual(driver['nvidiaPciVendor'], '0x10de')
        self.assertEqual(len(driver['nixInstallerSha256']), 64)
        self.assertEqual(len(driver['prebuiltModulesSha256']), 64)

        boot_text = (HERE / 'bootstrap.sh').read_text()
        self.assertIn(driver['nixInstallerSha256'], boot_text)
        self.assertIn('release-channel', boot_text)
        self.assertIn('0x10de', boot_text)

        nv_text = (HERE / 'update-nvidia-driver.sh').read_text()
        self.assertIn('is_secure_boot_enabled', nv_text)
        self.assertIn('is_mok_enrolled', nv_text)
        self.assertIn('MIN_BOOT_FREE_KIB', nv_text)
        self.assertIn('filter="data"', nv_text)

    def test_deb_builder_agent_updater_and_harmonyos7_webapp(self):
        with tempfile.TemporaryDirectory() as tmp:
            out_deb = pathlib.Path(tmp) / 'test.deb'
            res = subprocess.run(
                ['python3', str(HERE / 'deb/build-deb.py'), str(out_deb)],
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertTrue(out_deb.is_file())
            raw = out_deb.read_bytes()
            self.assertTrue(raw.startswith(b'!<arch>\ndebian-binary'))
            self.assertIn(b'control.tar.gz', raw)
            self.assertIn(b'data.tar.gz', raw)
            self.assertEqual(len(res.stdout.split()[0]), 64)

        agent_out = subprocess.run(
            ['python3', str(HERE / 'deb/hp-os-n1x-agent'), '--once'],
            capture_output=True,
            text=True,
            check=True,
        )
        status = json.loads(agent_out.stdout)
        self.assertEqual(status['targetNvidiaVersion'], '620.85.02')
        self.assertIn('secureBoot', status)

        loader = importlib.machinery.SourceFileLoader('n1x_upd', str(HERE / 'deb/hp-os-n1x-updater'))
        upd_spec = importlib.util.spec_from_loader('n1x_upd', loader)
        upd_mod = importlib.util.module_from_spec(upd_spec)
        upd_spec.loader.exec_module(upd_mod)
        req = upd_mod.parse_request(['hpos-updater://launch?channel=fleet-stable&nvidia=0&dry_run=1'])
        self.assertEqual(req['channel'], 'fleet-stable')
        self.assertFalse(req['nvidia'])
        self.assertTrue(req['dry_run'])
        # Unknown channel falls back safely to main
        req2 = upd_mod.parse_request(['hpos-updater://launch?channel=;rm+-rf+/;&revision=not-a-sha'])
        self.assertEqual(req2['channel'], 'main')
        self.assertEqual(req2['revision'], '')

        html = (HERE / 'web/index.html').read_text()
        self.assertIn('harmonyos7-tokens.css', html)
        self.assertIn('harmonyos7-light-sense.js', html)
        self.assertIn('hds-specular-rim', html)
        self.assertIn('hds-light-follow', html)
        self.assertNotIn('status-pill', html)
        self.assertNotIn('badge', html)


if __name__ == '__main__':
    unittest.main()
