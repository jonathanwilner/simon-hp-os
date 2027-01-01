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

            import io
            import tarfile
            idx = raw.index(b'data.tar.gz')
            # Verify data.tar.gz inside .deb contains rollback desktop entry and pin-desktop-links.py
            ar_hdr_end = idx + 60
            ar_size = int(raw[idx + 48:idx + 58].decode('ascii').strip())
            with tarfile.open(fileobj=io.BytesIO(raw[ar_hdr_end:ar_hdr_end + ar_size]), mode='r:gz') as tf:
                names = set(tf.getnames())
            self.assertIn('./usr/share/applications/hp-os-n1x-updater.desktop', names)
            self.assertIn('./usr/share/applications/hp-os-n1x-rollback.desktop', names)
            self.assertIn('./usr/share/hp-os-n1x/pin-desktop-links.py', names)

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

        # hpos-updater://rollback opens the Rollback GUI tab directly without auto-running an update
        req_rb = upd_mod.parse_request(['hpos-updater://rollback'])
        self.assertEqual(req_rb['initial_tab'], 'rollback')
        self.assertFalse(req_rb['from_uri'])

        css_light = upd_mod.build_harmony_css('light').decode('utf-8')
        css_dark = upd_mod.build_harmony_css('dark').decode('utf-8')
        self.assertIn('#0A59F7', css_light)
        self.assertIn('#F1F3F5', css_light)
        self.assertIn('#5291FF', css_dark)
        self.assertIn('#18181A', css_dark)
        self.assertIn('font-feature-settings: "tnum";', css_light)

        with tempfile.TemporaryDirectory() as tmp:
            state = pathlib.Path(tmp) / 'state'
            profiles = state / 'nix/profiles'
            profiles.mkdir(parents=True)
            for num, rev in ((7, 'a' * 40), (8, 'b' * 40)):
                gdir = pathlib.Path(tmp) / f'gen-{num}'
                gdir.mkdir()
                (gdir / 'activate').write_text('#!/bin/sh\nexit 0\n')
                (gdir / 'activate').chmod(0o755)
                (profiles / f'home-manager-{num}-link').symlink_to(gdir)
                rdir = state / f'hp-os-n1x/run-{num}'
                rdir.mkdir(parents=True)
                (rdir / 'candidate').symlink_to(gdir)
                (rdir / 'source-revision').write_text(rev + '\n')
                (rdir / 'release-channel').write_text('main\n')
            (profiles / 'home-manager').symlink_to(pathlib.Path(tmp) / 'gen-8')
            gens = upd_mod.discover_generations(state)
            self.assertEqual([g['number'] for g in gens], [8, 7])
            self.assertTrue(gens[0]['isCurrent'])
            self.assertFalse(gens[1]['isCurrent'])
            self.assertEqual(gens[1]['revision'], 'a' * 40)

            # Verify pin-desktop-links.py pins dock icon and writes executable ~/Desktop/*.desktop links
            pin_spec = importlib.util.spec_from_file_location('pin_links', HERE / 'pin-desktop-links.py')
            pin_mod = importlib.util.module_from_spec(pin_spec)
            pin_spec.loader.exec_module(pin_mod)
            fake_home = pathlib.Path(tmp) / 'home'
            hpos_cfg = fake_home / '.config/hp-os/config.json'
            hpos_cfg.parent.mkdir(parents=True)
            hpos_cfg.write_text(json.dumps({
                'dock': {
                    'pinnedApps': ['com.system76.CosmicFiles', 'hp-os-settings'],
                    'ignoredAppRegexes': ['hp-os-n1x-updater'],
                }
            }))
            self.assertTrue(pin_mod.reconcile_hpos_dock(hpos_cfg))
            updated_cfg = json.loads(hpos_cfg.read_text())
            self.assertIn('hp-os-n1x-updater', updated_cfg['dock']['pinnedApps'])
            self.assertEqual(updated_cfg['dock']['ignoredAppRegexes'], [])
            shortcuts = pin_mod.install_desktop_shortcuts(fake_home, '/usr/bin/hp-os-n1x-updater')
            self.assertEqual(len(shortcuts), 3)
            self.assertTrue((fake_home / 'Desktop/hp-os-n1x-updater.desktop').is_file())
            self.assertTrue((fake_home / 'Desktop/hp-os-n1x-rollback.desktop').is_file())
            self.assertIn('--rollback-gui', (fake_home / 'Desktop/hp-os-n1x-rollback.desktop').read_text())

        html = (HERE / 'web/index.html').read_text()
        self.assertIn('harmonyos7-tokens.css', html)
        self.assertIn('harmonyos7-light-sense.js', html)
        self.assertIn('hds-specular-rim', html)
        self.assertIn('hds-light-follow', html)
        self.assertNotIn('status-pill', html)
        self.assertNotIn('badge', html)


if __name__ == '__main__':
    unittest.main()
