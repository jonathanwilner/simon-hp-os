"""Unit tests for guarded, idempotent TPM 2.0 wallet enrollment from secret files."""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

from hpos_auth.tpm_enroll_guard import enroll_wallet_from_password_file
from hpos_auth.tpm_wallet import (
    KDEWALLET_HASH_LEN,
    TPM_HIERARCHY,
    InMemoryMockTpmBackend,
    TpmWalletManager,
)


class _CorruptUnsealBackend(InMemoryMockTpmBackend):
    def unseal(self, state_dir: Path) -> bytes:
        return b"\x00" * KDEWALLET_HASH_LEN


class _FailingSealBackend(InMemoryMockTpmBackend):
    def seal(self, data_56b: bytes, state_dir: Path, *, bind_pcr7: bool = False) -> dict:
        super().seal(data_56b, state_dir, bind_pcr7=bind_pcr7)
        raise RuntimeError("simulated TPM write failure")


class TpmEnrollGuardTests(unittest.TestCase):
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
        self.pw_file = self.root / "wallet-password"
        self.secret_text = "SuperSecretWalletPass!2026"
        self.pw_file.write_text(self.secret_text + "\n", encoding="utf-8")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _make_manager(self, backend: InMemoryMockTpmBackend | None = None) -> TpmWalletManager:
        return TpmWalletManager(
            state_dir=self.state_dir,
            config_dir=self.cfg_dir,
            salt_path=self.salt_path,
            audit_path=self.audit_path,
            backend=backend or InMemoryMockTpmBackend(owner_seed=b"test-seed-1"),
            system_flag=self.sys_flag,
            cmdline_path=self.cmdline,
        )

    def test_fresh_seal_and_idempotent_second_run(self) -> None:
        mgr = self._make_manager()
        first = enroll_wallet_from_password_file(self.pw_file, mgr)
        self.assertTrue(first["ok"])
        self.assertTrue(first["enrolled"])
        self.assertTrue(first["verified"])
        self.assertEqual(first["action"], "sealed")
        self.assertEqual(first["hierarchy"], TPM_HIERARCHY)
        self.assertFalse(first["bindPcr7"])
        self.assertNotIn(self.secret_text, json.dumps(first))

        second = enroll_wallet_from_password_file(self.pw_file, mgr)
        self.assertEqual(second["action"], "unchanged")
        self.assertTrue(second["verified"])

    def test_reseals_when_password_rotates(self) -> None:
        mgr = self._make_manager()
        enroll_wallet_from_password_file(self.pw_file, mgr)
        self.pw_file.write_text("RotatedWalletPass!2027\n", encoding="utf-8")
        res = enroll_wallet_from_password_file(self.pw_file, mgr)
        self.assertEqual(res["action"], "sealed")
        self.assertTrue(res["verified"])

    def test_rolls_back_on_unseal_mismatch(self) -> None:
        mgr = self._make_manager(backend=_CorruptUnsealBackend(owner_seed=b"test-seed-2"))
        with self.assertRaisesRegex(RuntimeError, "mismatch"):
            enroll_wallet_from_password_file(self.pw_file, mgr, rollback_on_failure=True)
        self.assertFalse(mgr.is_enrolled())
        self.assertFalse(mgr.pub_path.exists())
        self.assertFalse(mgr.priv_path.exists())
        self.assertFalse(mgr.meta_path.exists())
        audit_text = self.audit_path.read_text(encoding="utf-8")
        self.assertNotIn(self.secret_text, audit_text)
        self.assertIn("tpm_wallet_enroll_guarded_failed", audit_text)

    def test_rolls_back_on_seal_error(self) -> None:
        mgr = self._make_manager(backend=_FailingSealBackend(owner_seed=b"test-seed-3"))
        with self.assertRaisesRegex(RuntimeError, "simulated TPM write failure"):
            enroll_wallet_from_password_file(self.pw_file, mgr, rollback_on_failure=True)
        self.assertFalse(mgr.is_enrolled())

    def test_escape_valve_skips_enrollment(self) -> None:
        self.sys_flag.write_text("disabled\n", encoding="utf-8")
        mgr = self._make_manager()
        res = enroll_wallet_from_password_file(self.pw_file, mgr)
        self.assertTrue(res["ok"])
        self.assertEqual(res["action"], "skipped_escape_valve")
        self.assertFalse(mgr.is_enrolled())


if __name__ == "__main__":
    unittest.main()
