"""Unit tests for TPM 2.0 Owner Hierarchy (No-PCR-7) KDE Wallet sealer and D-Bus auto-unlocker."""

from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest
from unittest import mock

from hpos_auth.cli import main_auth
from hpos_auth.tpm_wallet import (
    KDEWALLET_HASH_LEN,
    KDEWALLET_PBKDF2_ITERS,
    KDEWALLET_SALT_LEN,
    TPM_HIERARCHY,
    InMemoryMockTpmBackend,
    Tpm2ToolsBackend,
    TpmWalletManager,
    derive_kdewallet_hash,
    ensure_kdewallet_salt,
)


class TpmWalletTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.cfg_dir = self.root / "config"
        self.state_dir = self.root / "state"
        self.salt_path = self.root / "kwalletd" / "kdewallet.salt"
        self.audit_path = self.state_dir / "audit.jsonl"
        self.sys_flag = self.root / "sys_DISABLED"
        self.cmdline = self.root / "cmdline"
        self.cmdline.write_text("BOOT_IMAGE=/nix/store/vmlinuz quiet\n", encoding="utf-8")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_56_byte_kdewallet_salt_and_pbkdf2_sha512_derivation(self) -> None:
        salt = ensure_kdewallet_salt(self.salt_path)
        self.assertEqual(len(salt), KDEWALLET_SALT_LEN)
        self.assertEqual(stat.S_IMODE(self.salt_path.stat().st_mode), 0o600)

        # Calling again preserves existing 56-byte salt
        self.assertEqual(ensure_kdewallet_salt(self.salt_path), salt)

        derived = derive_kdewallet_hash("SlazengerWalletPass!2026", salt)
        self.assertEqual(len(derived), KDEWALLET_HASH_LEN)
        expected = hashlib.pbkdf2_hmac(
            "sha512",
            b"SlazengerWalletPass!2026",
            salt,
            KDEWALLET_PBKDF2_ITERS,
            dklen=56,
        )
        self.assertEqual(derived, expected)

        with self.assertRaises(ValueError):
            derive_kdewallet_hash("pass", b"short_salt")

    def test_pcr7_binding_is_strictly_prohibited(self) -> None:
        mock_backend = InMemoryMockTpmBackend()
        with self.assertRaises(ValueError):
            TpmWalletManager(state_dir=self.state_dir, backend=mock_backend, bind_pcr7=True)

        mgr = TpmWalletManager(
            state_dir=self.state_dir,
            config_dir=self.cfg_dir,
            salt_path=self.salt_path,
            audit_path=self.audit_path,
            backend=mock_backend,
            system_flag=self.sys_flag,
            cmdline_path=self.cmdline,
        )
        with self.assertRaises(ValueError):
            mgr.seal_wallet("MyWalletPass", bind_pcr7=True)
        with self.assertRaises(ValueError):
            mock_backend.seal(b"A" * 56, self.state_dir, bind_pcr7=True)
        with self.assertRaises(ValueError):
            Tpm2ToolsBackend().seal(b"A" * 56, self.state_dir, bind_pcr7=True)

    def test_tpm2_tools_backend_owner_hierarchy_stdin_pipe_and_unseal(self) -> None:
        secret_56b = bytes((i * 7 + 3) % 256 for i in range(56))
        captured_calls: list[tuple[list[str], bytes | None, str | None]] = []
        stored_blobs: dict[str, bytes] = {}

        def fake_tpm_runner(
            cmd: list[str],
            *,
            input_bytes: bytes | None = None,
            env: dict[str, str] | None = None,
            **_kw: object,
        ) -> subprocess.CompletedProcess[bytes]:
            tcti = (env or {}).get("TPM2TOOLS_TCTI")
            captured_calls.append((cmd, input_bytes, tcti))
            exe = cmd[0]
            if exe == "tpm2_createprimary":
                # Verify Owner Hierarchy `-C o` and zero PCR flags
                self.assertIn("-C", cmd)
                self.assertEqual(cmd[cmd.index("-C") + 1], "o")
                self.assertNotIn("-L", cmd)
                self.assertNotIn("pcr", " ".join(cmd).lower())
                ctx_path = Path(cmd[cmd.index("-c") + 1])
                ctx_path.write_bytes(b"PRIMARY_CTX")
                return subprocess.CompletedProcess(cmd, 0, b"", b"")
            if exe == "tpm2_create":
                # Verify secret is passed via stdin (`-i -`), NEVER on CLI argv
                self.assertEqual(cmd[cmd.index("-i") + 1], "-")
                self.assertEqual(input_bytes, secret_56b)
                pub_out = Path(cmd[cmd.index("-u") + 1])
                priv_out = Path(cmd[cmd.index("-r") + 1])
                pub_out.write_bytes(b"HW_TPM_PUB_BLOB")
                priv_out.write_bytes(b"HW_TPM_PRIV_BLOB")
                stored_blobs["sealed"] = bytes(input_bytes or b"")
                return subprocess.CompletedProcess(cmd, 0, b"", b"")
            if exe == "tpm2_load":
                item_ctx = Path(cmd[cmd.index("-c") + 1])
                item_ctx.write_bytes(b"ITEM_CTX")
                return subprocess.CompletedProcess(cmd, 0, b"", b"")
            if exe == "tpm2_unseal":
                return subprocess.CompletedProcess(cmd, 0, stored_blobs["sealed"], b"")
            if exe == "tpm2_flushcontext":
                self.assertEqual(cmd, ["tpm2_flushcontext", "-t"])
                return subprocess.CompletedProcess(cmd, 0, b"", b"")
            return subprocess.CompletedProcess(cmd, 1, b"", b"unexpected cmd")

        backend = Tpm2ToolsBackend(tpm_device="/dev/tpmrm0", cmd_runner=fake_tpm_runner)
        meta = backend.seal(secret_56b, self.state_dir)
        self.assertEqual(meta["hierarchy"], TPM_HIERARCHY)
        self.assertFalse(meta["bindPcr7"])
        self.assertEqual(meta["sealedBytes"], 56)

        for fname in ("kdewallet.tpm2.pub", "kdewallet.tpm2.priv", "kdewallet.tpm2.meta.json"):
            fpath = self.state_dir / fname
            self.assertTrue(fpath.is_file())
            self.assertEqual(stat.S_IMODE(fpath.stat().st_mode), 0o600)

        for cmd, _stdin, tcti in captured_calls:
            self.assertEqual(tcti, "device:/dev/tpmrm0")
            # Confirm secret bytes never appeared in any CLI argument
            self.assertNotIn(secret_56b.hex(), " ".join(cmd))

        unsealed = backend.unseal(self.state_dir)
        self.assertEqual(unsealed, secret_56b)

    def test_seal_unlock_expect_reply_false_busctl_and_poll_lifecycle(self) -> None:
        mock_tpm = InMemoryMockTpmBackend(owner_seed=b"slazenger-tpm-owner-seed")
        busctl_calls: list[list[str]] = []
        poll_counter = {"count": 0}

        def fake_dbus_runner(cmd: list[str], **_kw: object) -> subprocess.CompletedProcess[bytes]:
            busctl_calls.append(cmd)
            if "pamOpen" in cmd:
                # CRITICAL: verify --expect-reply=false is always passed!
                self.assertIn("--expect-reply=false", cmd)
                return subprocess.CompletedProcess(cmd, 0, b"", b"")
            if "get-property" in cmd and "Locked" in cmd:
                poll_counter["count"] += 1
                # First poll sees Locked=true, second poll sees Locked=false
                body = b"b true\n" if poll_counter["count"] == 1 else b"b false\n"
                return subprocess.CompletedProcess(cmd, 0, body, b"")
            return subprocess.CompletedProcess(cmd, 1, b"", b"")

        mgr = TpmWalletManager(
            state_dir=self.state_dir,
            config_dir=self.cfg_dir,
            salt_path=self.salt_path,
            audit_path=self.audit_path,
            backend=mock_tpm,
            system_flag=self.sys_flag,
            cmdline_path=self.cmdline,
            cmd_runner=fake_dbus_runner,
            sleep_fn=lambda _s: None,
        )

        # Before enrollment, unlock_wallet must succeed non-fatally with skipped="not_enrolled"
        pre = mgr.unlock_wallet()
        self.assertEqual(pre, {"ok": True, "unlocked": False, "skipped": "not_enrolled"})

        # Enroll wallet
        seal_res = mgr.seal_wallet("KdeWalletSecret!42")
        self.assertTrue(seal_res["ok"])
        self.assertTrue(seal_res["enrolled"])
        self.assertEqual(seal_res["hierarchy"], "ESYS_TR_RH_OWNER")
        self.assertFalse(seal_res["bindPcr7"])

        # Unlock wallet
        unlock_res = mgr.unlock_wallet()
        self.assertTrue(unlock_res["ok"])
        self.assertTrue(unlock_res["unlocked"])
        self.assertTrue(unlock_res["ksecretdOpen"])
        self.assertEqual(unlock_res["hierarchy"], "ESYS_TR_RH_OWNER")
        self.assertFalse(unlock_res["bindPcr7"])

        pam_calls = [c for c in busctl_calls if "pamOpen" in c]
        self.assertEqual(len(pam_calls), 2)
        services_called = {c[4] for c in pam_calls}
        self.assertEqual(services_called, {"org.kde.ksecretd", "org.kde.kwalletd6"})

        expected_hash = derive_kdewallet_hash("KdeWalletSecret!42", self.salt_path.read_bytes())
        for call_args in pam_calls:
            self.assertIn("--expect-reply=false", call_args)
            sig_idx = call_args.index("sayi")
            self.assertEqual(call_args[sig_idx + 1], "kdewallet")
            self.assertEqual(call_args[sig_idx + 2], "56")
            sent_bytes = bytes(int(x) for x in call_args[sig_idx + 3 : sig_idx + 3 + 56])
            self.assertEqual(sent_bytes, expected_hash)
            self.assertEqual(call_args[sig_idx + 3 + 56], "0")

        # Clear seal
        clear_res = mgr.clear_wallet_seal()
        self.assertTrue(clear_res["ok"])
        self.assertFalse(mgr.is_enrolled())

    def test_cli_unlock_wallet_always_exits_zero_for_login_safety(self) -> None:
        with mock.patch.dict(
            os.environ,
            {
                "HPOS_AUTH_CONFIG_DIR": str(self.cfg_dir),
                "HPOS_AUTH_STATE_DIR": str(self.state_dir),
                "HPOS_KWALLET_SALT_PATH": str(self.salt_path),
            },
        ):
            # 1. Unenrolled -> exit 0
            buf = io.StringIO()
            with mock.patch("sys.stdout", buf):
                rc = main_auth(["unlock-wallet"])
            self.assertEqual(rc, 0)
            self.assertEqual(json.loads(buf.getvalue())["skipped"], "not_enrolled")

            # 2. Corrupt seal artifacts causing unexpected exception -> non-strict still exits 0!
            self.state_dir.mkdir(parents=True, exist_ok=True)
            (self.state_dir / "kdewallet.tpm2.pub").write_bytes(b"corrupt")
            (self.state_dir / "kdewallet.tpm2.priv").write_bytes(b"corrupt")

            out_buf = io.StringIO()
            err_buf = io.StringIO()
            with mock.patch("sys.stdout", out_buf), mock.patch("sys.stderr", err_buf):
                rc_safe = main_auth(["unlock-wallet"])
            self.assertEqual(rc_safe, 0)
            self.assertFalse(json.loads(out_buf.getvalue())["ok"])

            # 3. With --strict, unexpected failure exits 1
            out_strict = io.StringIO()
            err_strict = io.StringIO()
            with mock.patch("sys.stdout", out_strict), mock.patch("sys.stderr", err_strict):
                rc_strict = main_auth(["unlock-wallet", "--strict"])
            self.assertEqual(rc_strict, 1)

    def test_gnome_keyring_pam_unlocked_detection_without_ksecretd(self) -> None:
        mock_tpm = InMemoryMockTpmBackend(owner_seed=b"goran-gnome-keyring-seed")
        collection_locked = {"locked": False}

        def fake_gnome_dbus_runner(cmd: list[str], **_kw: object) -> subprocess.CompletedProcess[bytes]:
            if "NameHasOwner" in cmd:
                bus_name = cmd[-1]
                if bus_name in ("org.freedesktop.secrets", "org.gnome.keyring"):
                    return subprocess.CompletedProcess(cmd, 0, b"b true\n", b"")
                return subprocess.CompletedProcess(cmd, 0, b"b false\n", b"")
            if "get-property" in cmd and "Locked" in cmd:
                obj_path = cmd[4]
                # On Ubuntu/GNOME, /collection/kdewallet is absent; /collection/login is unlocked by GDM PAM
                if obj_path == "/org/freedesktop/secrets/collection/kdewallet":
                    return subprocess.CompletedProcess(cmd, 1, b"", b"UnknownObject")
                if obj_path == "/org/freedesktop/secrets/collection/login":
                    val = b"b true\n" if collection_locked["locked"] else b"b false\n"
                    return subprocess.CompletedProcess(cmd, 0, val, b"")
            return subprocess.CompletedProcess(cmd, 1, b"", b"")

        with mock.patch("hpos_auth.tpm_wallet.shutil.which", return_value=None):
            mgr = TpmWalletManager(
                state_dir=self.state_dir,
                config_dir=self.cfg_dir,
                salt_path=self.salt_path,
                audit_path=self.audit_path,
                backend=mock_tpm,
                system_flag=self.sys_flag,
                cmdline_path=self.cmdline,
                cmd_runner=fake_gnome_dbus_runner,
                sleep_fn=lambda _s: None,
            )

            self.assertEqual(mgr._detect_keyring_backend(), "gnome-keyring")
            st = mgr.status()
            self.assertEqual(st["keyringBackend"], "gnome-keyring")
            self.assertTrue(st["ksecretdActive"])
            self.assertTrue(st["ksecretdOpen"])
            self.assertTrue(st["walletOpen"])
            self.assertFalse(st["enrolled"])

            # Unenrolled + gnome-keyring PAM-unlocked -> reports already_unlocked_by_pam
            res = mgr.unlock_wallet()
            self.assertEqual(
                res,
                {
                    "ok": True,
                    "unlocked": True,
                    "ksecretdOpen": True,
                    "keyringBackend": "gnome-keyring",
                    "skipped": "already_unlocked_by_pam",
                    "hierarchy": TPM_HIERARCHY,
                    "bindPcr7": False,
                },
            )

            # If gnome-keyring login collection is locked and unenrolled -> reports not_enrolled
            collection_locked["locked"] = True
            st_locked = mgr.status()
            self.assertEqual(st_locked["keyringBackend"], "gnome-keyring")
            self.assertTrue(st_locked["ksecretdActive"])
            self.assertFalse(st_locked["walletOpen"])
            self.assertEqual(
                mgr.unlock_wallet(),
                {"ok": True, "unlocked": False, "skipped": "not_enrolled"},
            )

            # Once sealed, unlock_wallet unseals gnome-keyring.tpm2.* and unlocks gnome-keyring
            seal_res = mgr.seal_wallet("gnome-master-pw")
            self.assertTrue(seal_res["gnomeKeyringSealed"])
            self.assertTrue(mgr.is_gnome_keyring_enrolled())
            mgr._unlock_gnome_keyring_dbus = lambda secret_bytes, _env: (  # type: ignore[method-assign]
                collection_locked.__setitem__("locked", secret_bytes != b"gnome-master-pw") or True
            )
            unl_res = mgr.unlock_wallet()
            self.assertTrue(unl_res["unlocked"])
            self.assertEqual(unl_res["keyringBackend"], "gnome-keyring")
            self.assertFalse(collection_locked["locked"])

            mgr.clear_wallet_seal()
            self.assertFalse(mgr.is_gnome_keyring_enrolled())


if __name__ == "__main__":
    unittest.main()
