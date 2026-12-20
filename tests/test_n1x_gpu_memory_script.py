import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/configure-omnibook-ultra-128gb-gpu-memory.sh"
UPDATE_HPOS = ROOT / "update-hp-os.sh"
MERGE_UPDATE = ROOT / "goran/installer/merge-desktop-update.sh"
UPDATE_DESKTOP = ROOT / "goran/installer/update-desktop.sh"

EFIVAR_NAME = "EXPOSED_DISP_FRM-4b086294-0740-4f71-a7b5-85a329c7ec5f"

# Exact 25-byte factory payload captured on Goran (HP OmniBook Ultra 16-bk0xxx, 128 GB N1X)
# prior to the 18 Dec 2026 change: 64,000 MiB (0x0000FA00 = 62.50 GiB) + 0x20 OEM marker.
GORAN_FACTORY_25B = (
    b"\x07\x00\x00\x00"
    + struct.pack("<I", 64000)
    + b"\x00\x00\x00\x20\x00\x00\x00\x00\x00\x00\x00\x00\x01\x00\x00\x00"
    + b"\x00"
)
GORAN_FACTORY_SHA256 = "8be75bedc4d3a0cc99b78a6d64cf08893635a60bd6ce10b6ff8c2f216113bddb"

GORAN_TARGET_4GIB_25B = (
    b"\x07\x00\x00\x00"
    + struct.pack("<I", 4096)
    + b"\x00\x00\x00\x20\x00\x00\x00\x00\x00\x00\x00\x00\x01\x00\x00\x00"
    + b"\x01"
)


class N1xGpuMemoryScriptTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.sysroot = self.base / "sysroot"
        self.user_home = self.base / "home/ajit"
        self.checkout = self.user_home / "src/simon-hp-os"
        self.bindir = self.base / "bin"
        self.attr_log = self.base / "chattr.log"

        self.efivars_dir = self.sysroot / "sys/firmware/efi/efivars"
        self.dmi_dir = self.sysroot / "sys/class/dmi/id"
        self.acpi_dir = self.sysroot / "sys/bus/acpi/devices/NVDA0200:00"
        self.pci_dir = self.sysroot / "sys/bus/pci/devices/0000:01:00.0"
        self.nvidia_dir = self.sysroot / "sys/module/nvidia"
        self.proc_dir = self.sysroot / "proc"

        for d in (
            self.efivars_dir,
            self.dmi_dir,
            self.acpi_dir,
            self.pci_dir,
            self.nvidia_dir,
            self.proc_dir,
            self.user_home,
            self.bindir,
        ):
            d.mkdir(parents=True, exist_ok=True)

        (self.dmi_dir / "sys_vendor").write_text("HP\n")
        (self.dmi_dir / "product_name").write_text("HP OmniBook Ultra Laptop 16-bk0xxx\n")
        (self.dmi_dir / "bios_version").write_text("F.12\n")
        (self.dmi_dir / "bios_date").write_text("11/15/2026\n")
        (self.pci_dir / "vendor").write_text("0x10de\n")
        (self.pci_dir / "device").write_text("0x2e06\n")
        (self.nvidia_dir / "version").write_text("620.73.04\n")
        (self.proc_dir / "cmdline").write_text(
            "BOOT_IMAGE=/boot/vmlinuz-7.0.14-2020-n1x-hibernate "
            "crashkernel=2G-4G:320M,4G-32G:512M,32G-64G:1024M,64G-128G:2048M,128G-:4096M\n"
        )
        self._write_meminfo_gib(59.40)
        (self.efivars_dir / EFIVAR_NAME).write_bytes(GORAN_FACTORY_25B)

        # Stub chattr / lsattr so immutable flag toggling is verified without root.
        self.immutable_flag = self.base / "efivar.immutable"
        self.immutable_flag.write_text("1\n")
        self._stub(
            "lsattr",
            f'''if [ "$(cat '{self.immutable_flag}')" = "1" ]; then
  echo "----i----------------- $1"
else
  echo "---------------------- $1"
fi''',
        )
        self._stub(
            "chattr",
            f'''echo "chattr $*" >> '{self.attr_log}'
if [ "$1" = "-i" ]; then
  echo "0" > '{self.immutable_flag}'
elif [ "$1" = "+i" ]; then
  echo "1" > '{self.immutable_flag}'
fi''',
        )

        # Initialize a minimal simon-hp-os Git checkout for backup & Nix commit verification.
        (self.checkout / "goran/installer").mkdir(parents=True, exist_ok=True)
        (self.checkout / "goran/installer/simon-home.nix").write_text("{ }\n")
        (self.checkout / "goran/installer/n1x-gpu-memory-machine.nix").write_text(
            "{ lib, ... }: { programs.hp-os-n1x-memory.enable = lib.mkDefault true; }\n"
        )
        subprocess.run(["git", "init", "-q", "-b", "omnibook-ultra-128gb-n1x", str(self.checkout)], check=True)
        subprocess.run(["git", "-C", str(self.checkout), "add", "."], check=True)
        subprocess.run(
            [
                "git",
                "-C",
                str(self.checkout),
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@hp.invalid",
                "-c",
                "commit.gpgsign=false",
                "commit",
                "-qm",
                "seed simon-hp-os branch",
            ],
            check=True,
        )

        self.env = dict(
            os.environ,
            PATH=f"{self.bindir}:{os.environ['PATH']}",
            HPOS_N1X_SYSROOT=str(self.sysroot),
            HPOS_N1X_ARCH="aarch64",
            HPOS_N1X_TEST_ALLOW_NONROOT="1",
            HPOS_N1X_TEST_SKIP_CUDA="1",
            HPOS_N1X_USER_HOME=str(self.user_home),
            SUDO_USER="ajit",
        )

    def _stub(self, name: str, body: str) -> None:
        p = self.bindir / name
        p.write_text("#!/usr/bin/env bash\nset -e\n" + body + "\n")
        p.chmod(0o755)

    def _write_meminfo_gib(self, gib: float) -> None:
        kb = int(round(gib * 1024 * 1024))
        avail = int(round(kb * 0.86))
        (self.proc_dir / "meminfo").write_text(
            f"MemTotal:       {kb} kB\n"
            f"MemFree:        {avail // 2} kB\n"
            f"MemAvailable:   {avail} kB\n"
            f"SwapTotal:      33554428 kB\n"
        )

    def _run(self, *args: str, stdin_text: str | None = None) -> subprocess.CompletedProcess:
        return subprocess.run(
            [
                "bash",
                str(SCRIPT),
                "--checkout",
                str(self.checkout),
                "--hostname",
                "ajit-daytona",
                "--user",
                "ajit",
                *args,
            ],
            input=stdin_text,
            env=self.env,
            capture_output=True,
            text=True,
        )

    def test_factory_sha256_and_shell_syntax(self):
        self.assertEqual(hashlib.sha256(GORAN_FACTORY_25B).hexdigest(), GORAN_FACTORY_SHA256)
        for sh in (SCRIPT, UPDATE_HPOS, MERGE_UPDATE, UPDATE_DESKTOP):
            subprocess.run(["bash", "-n", str(sh)], check=True)

    def test_decline_prompt_makes_zero_firmware_or_git_changes(self):
        head_before = subprocess.check_output(
            ["git", "-C", str(self.checkout), "rev-parse", "HEAD"], text=True
        ).strip()
        res = self._run(stdin_text="n\n")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("CONFIGURATION CHANGE REQUIRED", res.stdout)
        self.assertIn("64000 MiB (62.5 GiB)", res.stdout)
        self.assertEqual((self.efivars_dir / EFIVAR_NAME).read_bytes(), GORAN_FACTORY_25B)
        head_after = subprocess.check_output(
            ["git", "-C", str(self.checkout), "rev-parse", "HEAD"], text=True
        ).strip()
        self.assertEqual(head_before, head_after)
        self.assertFalse(self.attr_log.exists())

    def test_confirm_applies_4gib_commits_backup_and_restores_cleanly(self):
        res = self._run(stdin_text="Y\n")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("SUCCESS: UEFI Unified Memory Reservation Updated", res.stdout)
        self.assertEqual((self.efivars_dir / EFIVAR_NAME).read_bytes(), GORAN_TARGET_4GIB_25B)
        self.assertEqual(self.immutable_flag.read_text().strip(), "1")

        attr_calls = self.attr_log.read_text()
        self.assertIn("chattr -i", attr_calls)
        self.assertIn("chattr +i", attr_calls)

        # Verify root-protected factory backup exists
        factory_bin = self.sysroot / "var/lib/hp-os-n1x-memory/factory-original.efivar"
        self.assertEqual(factory_bin.read_bytes(), GORAN_FACTORY_25B)

        # Verify Git machine branch, backup manifest, and declarative Nix module commit
        branch = subprocess.check_output(
            ["git", "-C", str(self.checkout), "symbolic-ref", "--short", "HEAD"], text=True
        ).strip()
        self.assertEqual(branch, "machine/ajit-daytona-n1x-128gb")

        clean_status = subprocess.check_output(
            ["git", "-C", str(self.checkout), "status", "--porcelain"], text=True
        ).strip()
        self.assertEqual(clean_status, "")

        manifest = json.loads(
            (self.checkout / "goran/installer/backups/ajit-daytona/manifest.json").read_text()
        )
        self.assertEqual(manifest["original"]["reservation_mib"], 64000)
        self.assertEqual(manifest["original"]["sha256"], GORAN_FACTORY_SHA256)
        self.assertEqual(manifest["applied"]["reservation_mib"], 4096)

        nix_text = (self.checkout / "goran/installer/n1x-gpu-memory-machine.nix").read_text()
        self.assertIn("targetDisplayReservationMiB = 4096;", nix_text)
        self.assertIn(f'firmwareBackupSha256 = "{GORAN_FACTORY_SHA256}";', nix_text)
        self.assertIn('containerMemoryLimit = "108g";', nix_text)
        self.assertIn('containerMemorySwapLimit = "136g";', nix_text)

        # Before reboot (59.40 GiB MemTotal), re-running reports staged_pending_reboot
        pending = self._run()
        self.assertEqual(pending.returncode, 0, pending.stderr)
        self.assertIn("FIRMWARE ALREADY CONFIGURED (REBOOT PENDING)", pending.stdout)

        # Simulate post-reboot Goran MemTotal (117.83 GiB = 123,554,128 kB)
        self._write_meminfo_gib(117.83)
        active = self._run()
        self.assertEqual(active.returncode, 0, active.stderr)
        self.assertIn("RESULT: NO CHANGE NEEDED.", active.stdout)

        # Test --restore back to factory 64,000 MiB (62.50 GiB)
        restored = self._run("--restore", stdin_text="y\n")
        self.assertEqual(restored.returncode, 0, restored.stderr)
        self.assertEqual((self.efivars_dir / EFIVAR_NAME).read_bytes(), GORAN_FACTORY_25B)

    def test_refuses_32gb_sku_without_override(self):
        efivar_32g = (
            b"\x07\x00\x00\x00"
            + struct.pack("<I", 32768)
            + b"\x00\x00\x00\x40\x00\x00\x00\x00\x00\x00\x00\x00\x01\x00\x00\x00"
            + b"\x00"
        )
        (self.efivars_dir / EFIVAR_NAME).write_bytes(efivar_32g)
        self._write_meminfo_gib(28.5)
        res = self._run("--check")
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("< 96 GiB", res.stderr)


if __name__ == "__main__":
    unittest.main()
