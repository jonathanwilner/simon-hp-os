"""Unit tests for the HP-OS Auth Triple Escape Valve controller and CLI."""

from __future__ import annotations

import io
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest
from unittest import mock

from hpos_auth.allowlist import ensure_default_allowlist, evaluate_rp_allowlist, read_audit_events
from hpos_auth.cli import main_escape
from hpos_auth.escape import (
    ESCAPE_START_USER_UNITS,
    ESCAPE_STOP_USER_UNITS,
    is_escaped,
    set_escape_state,
)
from hpos_auth.tpm_wallet import InMemoryMockTpmBackend, TpmWalletManager
from hpos_auth.vault import VaultChain


class EscapeValveTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.cfg_dir = self.root / "config"
        self.state_dir = self.root / "state"
        self.pass_dir = self.root / "password-store"
        self.chrome_dir = self.root / "google-chrome"
        self.salt_path = self.root / "kwalletd" / "kdewallet.salt"
        self.sys_flag = self.root / "var_lib_hpos_auth" / "DISABLED"
        self.cmdline = self.root / "proc_cmdline"
        self.cmdline.write_text("BOOT_IMAGE=/nix/store/kernel quiet splash\n", encoding="utf-8")
        self.audit_path = self.state_dir / "audit.jsonl"

        self._env = mock.patch.dict(
            os.environ,
            {
                "HPOS_AUTH_CONFIG_DIR": str(self.cfg_dir),
                "HPOS_AUTH_STATE_DIR": str(self.state_dir),
            },
        )
        self._env.start()

    def tearDown(self) -> None:
        self._env.stop()
        self._tmp.cleanup()

    def test_kernel_cmdline_standalone_token_detection(self) -> None:
        # Clean cmdline -> not escaped
        clean = is_escaped(config_dir=self.cfg_dir, system_flag=self.sys_flag, cmdline_path=self.cmdline)
        self.assertFalse(clean["escaped"])
        self.assertFalse(clean["kernelCmdlineOff"])

        # Substring lookalikes must NOT trigger standalone token check
        self.cmdline.write_text("BOOT_IMAGE=/vmlinuz foo_hpos.auth=off hpos.auth=off_debug\n", encoding="utf-8")
        lookalike = is_escaped(config_dir=self.cfg_dir, system_flag=self.sys_flag, cmdline_path=self.cmdline)
        self.assertFalse(lookalike["escaped"])
        self.assertFalse(lookalike["kernelCmdlineOff"])

        # Standalone `hpos.auth=off` MUST trigger escape valve
        self.cmdline.write_text("BOOT_IMAGE=/vmlinuz quiet hpos.auth=off splash\n", encoding="utf-8")
        active = is_escaped(config_dir=self.cfg_dir, system_flag=self.sys_flag, cmdline_path=self.cmdline)
        self.assertTrue(active["escaped"])
        self.assertTrue(active["kernelCmdlineOff"])
        self.assertIn("kernel_cmdline:hpos.auth=off", active["reasons"])

    def test_disable_and_enable_lifecycle_blocks_passkeys_vault_and_tpm_unlock(self) -> None:
        ensure_default_allowlist(self.cfg_dir / "allowlist.json")

        # Seed a pass entry for VaultChain testing
        gpg_file = self.pass_dir / "hp.com" / "jonathan.gpg"
        gpg_file.parent.mkdir(parents=True, exist_ok=True)
        gpg_file.write_bytes(b"MOCK_GPG")

        def fake_cmd_runner(cmd: list[str], **_kw: object) -> subprocess.CompletedProcess[bytes]:
            if cmd[:2] == ["pass", "show"]:
                return subprocess.CompletedProcess(cmd, 0, b"HpVaultPass123\n", b"")
            return subprocess.CompletedProcess(cmd, 1, b"", b"")

        vault = VaultChain(
            chrome_config_dir=self.chrome_dir,
            pass_dir=self.pass_dir,
            config_dir=self.cfg_dir,
            audit_path=self.audit_path,
            system_flag=self.sys_flag,
            cmdline_path=self.cmdline,
            cmd_runner=fake_cmd_runner,
        )
        handle = vault.lookup("hp.com")["handle"]
        self.assertIsNotNone(handle)

        tpm_mgr = TpmWalletManager(
            state_dir=self.state_dir,
            config_dir=self.cfg_dir,
            salt_path=self.salt_path,
            audit_path=self.audit_path,
            backend=InMemoryMockTpmBackend(),
            system_flag=self.sys_flag,
            cmdline_path=self.cmdline,
            cmd_runner=fake_cmd_runner,
            sleep_fn=lambda _s: None,
        )
        tpm_mgr.seal_wallet("KdeWalletPass!")

        systemctl_cmds: list[list[str]] = []

        def fake_systemctl(cmd: list[str]) -> subprocess.CompletedProcess[str]:
            systemctl_cmds.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, "", "")

        # Activate Escape Valve (`disabled=True`)
        # passless.service must stay running in prompt-only mode so /dev/uhid remains connected.
        self.assertNotIn("passless.service", ESCAPE_STOP_USER_UNITS)
        self.assertEqual(
            ESCAPE_STOP_USER_UNITS,
            ("hpos-tpm-wallet-unlock.service", "agent-auth-broker.service"),
        )
        self.assertEqual(
            ESCAPE_START_USER_UNITS,
            ("passless.service", "hpos-tpm-wallet-unlock.service"),
        )
        dis_res = set_escape_state(
            True,
            config_dir=self.cfg_dir,
            systemctl_runner=fake_systemctl,
            system_flag=self.sys_flag,
            cmdline_path=self.cmdline,
            audit_path=self.audit_path,
        )
        self.assertTrue(dis_res["ok"])
        self.assertTrue(dis_res["escaped"])
        user_flag = self.cfg_dir / "DISABLED"
        self.assertTrue(user_flag.is_file())
        self.assertEqual(stat.S_IMODE(user_flag.stat().st_mode), 0o600)
        self.assertEqual(
            systemctl_cmds[0],
            ["systemctl", "--user", "stop", *ESCAPE_STOP_USER_UNITS],
        )
        self.assertNotIn("passless.service", systemctl_cmds[0])

        # 1. Unattended passkey allowlist evaluation MUST reject while escaped
        rp_verdict = evaluate_rp_allowlist("login.hp.com", path=self.cfg_dir / "allowlist.json", check_escape=True)
        self.assertFalse(rp_verdict["allowed"])
        self.assertTrue(rp_verdict["escaped"])
        self.assertEqual(rp_verdict["reason"], "escape_valve_active")

        # 2. VaultChain cred:// resolution MUST raise PermissionError while escaped
        with self.assertRaises(PermissionError):
            vault.resolve_secret_for_verified_origin(handle, "https://login.hp.com/")

        # 3. TPM wallet auto-unlock MUST skip cleanly without failing login
        tpm_verdict = tpm_mgr.unlock_wallet()
        self.assertEqual(tpm_verdict, {"ok": True, "unlocked": False, "skipped": "escape_valve_active"})

        # Clear Escape Valve (`disabled=False`)
        systemctl_cmds.clear()
        en_res = set_escape_state(
            False,
            config_dir=self.cfg_dir,
            systemctl_runner=fake_systemctl,
            system_flag=self.sys_flag,
            cmdline_path=self.cmdline,
            audit_path=self.audit_path,
        )
        self.assertTrue(en_res["ok"])
        self.assertFalse(en_res["escaped"])
        self.assertFalse(user_flag.exists())
        self.assertEqual(
            systemctl_cmds,
            [
                ["systemctl", "--user", "reset-failed"],
                ["systemctl", "--user", "start", *ESCAPE_START_USER_UNITS],
            ],
        )

        # Verify passkey allowlist and VaultChain cred:// resolution resume immediately
        rp_after = evaluate_rp_allowlist("login.hp.com", path=self.cfg_dir / "allowlist.json", check_escape=True)
        self.assertTrue(rp_after["allowed"])
        self.assertFalse(rp_after["escaped"])

        resolved_after = vault.resolve_secret_for_verified_origin(handle, "https://login.hp.com/")
        self.assertEqual(resolved_after["secret"], "HpVaultPass123")

        events = [e["event"] for e in read_audit_events(audit_path=self.audit_path)]
        self.assertIn("escape_valve_activated", events)
        self.assertIn("escape_valve_cleared", events)

    def test_cli_hp_os_auth_escape_commands(self) -> None:
        with mock.patch("hpos_auth.escape._default_systemctl_runner") as mock_sys:
            mock_sys.return_value = subprocess.CompletedProcess(["systemctl"], 0, "", "")

            buf = io.StringIO()
            with mock.patch("sys.stdout", buf):
                self.assertEqual(main_escape(["disable"]), 0)
            self.assertTrue(json.loads(buf.getvalue())["escaped"])

            buf = io.StringIO()
            with mock.patch("sys.stdout", buf):
                self.assertEqual(main_escape(["status"]), 0)
            self.assertTrue(json.loads(buf.getvalue())["escaped"])

            buf = io.StringIO()
            with mock.patch("sys.stdout", buf):
                self.assertEqual(main_escape(["enable"]), 0)
            # Only non-root /var/lib/hpos-auth/DISABLED is absent, so escaped == False
            self.assertFalse(json.loads(buf.getvalue())["escaped"])

            buf = io.StringIO()
            with mock.patch("sys.stdout", buf):
                self.assertEqual(main_escape(["reset-wallet-seal"]), 0)
            self.assertTrue(json.loads(buf.getvalue())["ok"])


if __name__ == "__main__":
    unittest.main()
