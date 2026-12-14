import os
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
INSTALLER = ROOT / "fleet/hp-os-auth/install-ubuntu-system.sh"
SNAPDRAGON_INSTALLER = ROOT / "fleet/ubuntu-snapdragon/install-system.sh"
SIMON_REMOTE_INSTALLER = ROOT / "goran/remote-access/install-simon-system.sh"
SIMON_UPDATE = ROOT / "goran/installer/update-desktop.sh"


class HpOsAuthUbuntuInstallerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.sysroot = self.base / "sysroot"
        self.bindir = self.base / "bin"
        self.log = self.base / "calls.log"
        self.groups_file = self.base / "groups.txt"
        self.groups_file.write_text("users\n")
        self.sysroot.mkdir()
        self.bindir.mkdir()

        # Pre-populate /etc/pam.d sentinel to verify zero PAM modifications.
        pam_dir = self.sysroot / "etc/pam.d"
        pam_dir.mkdir(parents=True)
        (pam_dir / "common-auth").write_text("auth required pam_unix.so\n")

        self._stub(
            "getent",
            f'''if [ "$1" = "passwd" ]; then
  [ "$2" = "alice" ] || [ "$2" = "simon" ]
  exit $?
fi
if [ "$1" = "group" ]; then
  grep -Fxq "$2" "{self.groups_file}"
  exit $?
fi
exit 1''',
        )
        self._stub(
            "groupadd",
            f'''echo "groupadd $*" >> "{self.log}"
echo "$2" >> "{self.groups_file}"''',
        )
        self._stub("usermod", f'echo "usermod $*" >> "{self.log}"')
        self._stub("modprobe", f'echo "modprobe $*" >> "{self.log}"; exit "${{TEST_MODPROBE_EXIT:-0}}"')
        self._stub("udevadm", f'echo "udevadm $*" >> "{self.log}"')

        self.env = dict(
            os.environ,
            PATH=f"{self.bindir}:{os.environ['PATH']}",
            HPOS_AUTH_SYSROOT=str(self.sysroot),
            HPOS_AUTH_TEST_ALLOW_NONROOT="1",
        )
        self.env.pop("SUDO_USER", None)

    def _stub(self, name: str, body: str) -> None:
        script = self.bindir / name
        script.write_text("#!/usr/bin/env bash\nset -e\n" + body + "\n")
        script.chmod(0o755)

    def test_shell_syntax_and_wiring(self):
        for script in (INSTALLER, SNAPDRAGON_INSTALLER, SIMON_REMOTE_INSTALLER, SIMON_UPDATE):
            subprocess.run(["bash", "-n", str(script)], check=True)
        self.assertIn("hp-os-auth/install-ubuntu-system.sh", SNAPDRAGON_INSTALLER.read_text())
        self.assertIn("hp-os-auth/install-ubuntu-system.sh", SIMON_REMOTE_INSTALLER.read_text())
        self.assertIn("hp-os-auth-install-ubuntu-system", SIMON_UPDATE.read_text())

    def test_idempotent_install_and_zero_pam_changes(self):
        (self.sysroot / "dev").mkdir(parents=True)
        (self.sysroot / "dev/uhid").touch()
        (self.sysroot / "dev/hidraw0").touch()
        (self.sysroot / "dev/tpmrm0").touch()

        env = dict(self.env, TEST_MODPROBE_EXIT="1")
        first = subprocess.run(["bash", str(INSTALLER), "alice"], env=env, capture_output=True, text=True)
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertIn("warning: modprobe uhid", first.stderr)

        second = subprocess.run(["bash", str(INSTALLER), "alice"], env=self.env, capture_output=True, text=True)
        self.assertEqual(second.returncode, 0, second.stderr)

        self.assertEqual((self.sysroot / "etc/modules-load.d/passless.conf").read_text(), "uhid\n")
        self.assertEqual(
            (self.sysroot / "etc/udev/rules.d/90-passless.rules").read_text().strip(),
            'KERNEL=="uhid", SUBSYSTEM=="misc", GROUP="passless", MODE="0660", TAG+="uaccess"',
        )
        hidraw_rules = (self.sysroot / "etc/udev/rules.d/70-passless-hidraw.rules").read_text()
        self.assertIn("15d9", hidraw_rules.lower())
        self.assertIn("0a37", hidraw_rules.lower())
        self.assertIn("1050", hidraw_rules.lower())
        self.assertIn("0402", hidraw_rules.lower())
        self.assertIn('TAG+="uaccess"', hidraw_rules)

        self.assertEqual(
            (self.sysroot / "etc/udev/rules.d/90-hpos-auth-tpm.rules").read_text().strip(),
            'KERNEL=="tpmrm0", MODE="0660", GROUP="tss", TAG+="uaccess"',
        )
        self.assertEqual(
            (self.sysroot / "etc/tmpfiles.d/hpos-auth.conf").read_text().strip(),
            "d /var/lib/hpos-auth 0755 root root -",
        )
        self.assertTrue((self.sysroot / "var/lib/hpos-auth").is_dir())

        # Zero /etc/pam.d changes!
        pam_files = list((self.sysroot / "etc/pam.d").iterdir())
        self.assertEqual([p.name for p in pam_files], ["common-auth"])
        self.assertEqual((self.sysroot / "etc/pam.d/common-auth").read_text(), "auth required pam_unix.so\n")

        calls = self.log.read_text()
        self.assertEqual(calls.count("groupadd --system passless"), 1)
        self.assertEqual(calls.count("groupadd --system tss"), 1)
        self.assertIn("usermod -aG passless,tss alice", calls)
        self.assertIn("udevadm control --reload-rules", calls)

    def test_rejects_root_or_unknown_user(self):
        bad_root = subprocess.run(["bash", str(INSTALLER), "root"], env=self.env, capture_output=True, text=True)
        self.assertNotEqual(bad_root.returncode, 0)
        bad_missing = subprocess.run(["bash", str(INSTALLER), "nobody_unknown"], env=self.env, capture_output=True, text=True)
        self.assertNotEqual(bad_missing.returncode, 0)


if __name__ == "__main__":
    unittest.main()
