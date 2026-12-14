"""Unit tests for VaultChain (Chrome 157 + ksecretd primary, pass fallback, opaque cred:// handles)."""

from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import unittest
from unittest import mock

from hpos_auth.allowlist import read_audit_events
from hpos_auth.cli import main_auth
from hpos_auth.vault import (
    CHROMIUM_AES_IV,
    CHROMIUM_FALLBACK_KEY,
    VaultChain,
    _get_chrome_safe_storage_secret,
    decrypt_chromium_v11,
    derive_chromium_aes_key,
    encrypt_chromium_v11,
)


def _find_nix_openssl_cli() -> str | None:
    import shutil

    direct = shutil.which("openssl")
    if direct:
        return direct
    nix_store = Path("/nix/store")
    if nix_store.is_dir():
        for candidate in nix_store.glob("*-openssl-*-bin/bin/openssl"):
            if os.access(candidate, os.X_OK):
                return str(candidate)
    return None


def _create_chrome_login_db(
    db_path: Path,
    *,
    meta_version: int,
    rows: list[tuple[str, str, str, bytes, int]],
) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    try:
        cur = conn.cursor()
        cur.execute("CREATE TABLE meta (key LONGVARCHAR NOT NULL UNIQUE PRIMARY KEY, value LONGVARCHAR)")
        cur.execute("INSERT INTO meta (key, value) VALUES ('version', ?)", (str(meta_version),))
        cur.execute(
            """
            CREATE TABLE logins (
                origin_url VARCHAR NOT NULL,
                signon_realm VARCHAR NOT NULL,
                username_value VARCHAR,
                password_value BLOB,
                blacklisted_by_user INTEGER NOT NULL DEFAULT 0,
                date_last_used INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        for origin_url, signon_realm, username, pw_blob, blacklisted in rows:
            cur.execute(
                """
                INSERT INTO logins (origin_url, signon_realm, username_value, password_value, blacklisted_by_user, date_last_used)
                VALUES (?, ?, ?, ?, ?, 13370000000000000)
                """,
                (origin_url, signon_realm, username, pw_blob, blacklisted),
            )
        conn.commit()
    finally:
        conn.close()


class VaultChainTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.cfg_dir = self.root / "config"
        self.state_dir = self.root / "state"
        self.chrome_dir = self.root / "google-chrome"
        self.pass_dir = self.root / "password-store"
        self.sys_flag = self.root / "sys_DISABLED"
        self.cmdline = self.root / "cmdline"
        self.cmdline.write_text("BOOT_IMAGE=/nix/store/kernel quiet splash\n", encoding="utf-8")
        self.audit_path = self.state_dir / "audit.jsonl"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_chromium_v11_meta_version_43_strips_32_byte_sha256_domain_prefix(self) -> None:
        safe_secret = b"SlazengerKSecretBase64Key=="
        domain = "login.hp.com"
        password = "Hp-OmniBook-Ultra-2026!#秘密"

        ct = encrypt_chromium_v11(
            password,
            safe_secret,
            db_meta_version=43,
            domain=domain,
        )
        self.assertTrue(ct.startswith(b"v11"))
        decrypted = decrypt_chromium_v11(ct, safe_secret, db_meta_version=43)
        self.assertEqual(decrypted, password)

        # Verify byte-for-byte parity with `openssl enc -aes-128-cbc` CLI binary when available
        openssl_cli = _find_nix_openssl_cli()
        if openssl_cli:
            aes_key = derive_chromium_aes_key(safe_secret, version_prefix=b"v11")
            expected_plain = hashlib.sha256(domain.encode("utf-8")).digest() + password.encode("utf-8")
            cli_enc = subprocess.run(
                [
                    openssl_cli,
                    "enc",
                    "-e",
                    "-aes-128-cbc",
                    "-K",
                    aes_key.hex(),
                    "-iv",
                    CHROMIUM_AES_IV.hex(),
                    "-nosalt",
                ],
                input=expected_plain,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=True,
            )
            self.assertEqual(ct, b"v11" + cli_enc.stdout)
            self.assertEqual(
                decrypt_chromium_v11(b"v11" + cli_enc.stdout, safe_secret, db_meta_version=43, openssl_bin=openssl_cli),
                password,
            )

    def test_chromium_legacy_meta_version_20_without_domain_prefix_and_v10_fallback(self) -> None:
        safe_secret = b"LegacySecretStorageKey123"
        # Use BOTH a short password and a >= 32-byte password to prove meta.version=20 never strips 32 bytes!
        for pw in ("ShortLegacyPass!", "LongLegacyPasswordExceedingThirtyTwoBytes_1234567890!"):
            with self.subTest(pw=pw):
                ct_v20 = encrypt_chromium_v11(pw, safe_secret, db_meta_version=20)
                self.assertEqual(decrypt_chromium_v11(ct_v20, safe_secret, db_meta_version=20), pw)

        # Test v10 (always uses b"peanuts" regardless of safe_storage_secret)
        ct_v10 = encrypt_chromium_v11("PeanutsV10Pass", b"ignored", db_meta_version=43, domain="hp.com", version_prefix=b"v10")
        self.assertTrue(ct_v10.startswith(b"v10"))
        self.assertEqual(decrypt_chromium_v11(ct_v10, b"completely-different", db_meta_version=43), "PeanutsV10Pass")

    def test_safe_storage_secret_lookup_fallback_chain(self) -> None:
        # 1. Primary v2 schema succeeds (exact bytes without trailing newline)
        def runner_v2(cmd: list[str], **_kw: object) -> subprocess.CompletedProcess[bytes]:
            if "chrome_libsecret_os_crypt_password_v2" in cmd:
                return subprocess.CompletedProcess(cmd, 0, b"ExactRawSecretNoNewline", b"")
            return subprocess.CompletedProcess(cmd, 1, b"", b"")

        self.assertEqual(_get_chrome_safe_storage_secret(runner_v2), b"ExactRawSecretNoNewline")

        # 2. Fallback to legacy Chrome Keys / Chrome Safe Storage
        def runner_v1(cmd: list[str], **_kw: object) -> subprocess.CompletedProcess[bytes]:
            if "Chrome Safe Storage" in cmd:
                return subprocess.CompletedProcess(cmd, 0, b"LegacyChromeKey", b"")
            return subprocess.CompletedProcess(cmd, 1, b"", b"")

        self.assertEqual(_get_chrome_safe_storage_secret(runner_v1), b"LegacyChromeKey")

        # 3. Fallback to b"peanuts"
        def runner_none(cmd: list[str], **_kw: object) -> subprocess.CompletedProcess[bytes]:
            return subprocess.CompletedProcess(cmd, 1, b"", b"")

        self.assertEqual(_get_chrome_safe_storage_secret(runner_none), CHROMIUM_FALLBACK_KEY)

    def test_chrome_sqlite_temp_copy_zero_plaintext_lookup_and_https_origin_enforcement(self) -> None:
        safe_secret = b"SlazengerVaultMasterKey99"
        hp_secret = "TopSecret-HP-SSO-Password!"
        ms_secret = "TopSecret-MS-Entra-Password!"

        hp_blob = encrypt_chromium_v11(hp_secret, safe_secret, db_meta_version=43, domain="hp.com")
        ms_blob = encrypt_chromium_v11(ms_secret, safe_secret, db_meta_version=20, domain="microsoftonline.com")

        db_default = self.chrome_dir / "Default" / "Login Data"
        db_prof1 = self.chrome_dir / "Profile 1" / "Login Data For Account"

        _create_chrome_login_db(
            db_default,
            meta_version=43,
            rows=[
                ("https://hp.com/login", "https://hp.com/", "jonathan@hp.com", hp_blob, 0),
                ("https://blocked.hp.com/", "https://blocked.hp.com/", "blocked", hp_blob, 1),
            ],
        )
        _create_chrome_login_db(
            db_prof1,
            meta_version=20,
            rows=[
                ("https://login.microsoftonline.com/", "https://login.microsoftonline.com/", "j@teamwilner.com", ms_blob, 0),
            ],
        )

        called_cmds: list[list[str]] = []

        def fake_runner(cmd: list[str], **_kw: object) -> subprocess.CompletedProcess[bytes]:
            called_cmds.append(cmd)
            if cmd[:2] == ["secret-tool", "lookup"] and "chrome_libsecret_os_crypt_password_v2" in cmd:
                return subprocess.CompletedProcess(cmd, 0, safe_secret, b"")
            if cmd[:3] == ["busctl", "--user", "get-property"]:
                return subprocess.CompletedProcess(cmd, 0, b"b false\n", b"")
            return subprocess.CompletedProcess(cmd, 1, b"", b"")

        # Keep an open SQLite lock on db_default to simulate running Chrome
        live_chrome_conn = sqlite3.connect(str(db_default))
        try:
            vault = VaultChain(
                chrome_config_dir=self.chrome_dir,
                pass_dir=self.pass_dir,
                config_dir=self.cfg_dir,
                audit_path=self.audit_path,
                system_flag=self.sys_flag,
                cmdline_path=self.cmdline,
                cmd_runner=fake_runner,
            )

            # Status must NOT decrypt passwords or call secret-tool
            st = vault.status()
            self.assertEqual(st["primary"], "chrome-ksecretd")
            self.assertEqual(st["fallback"], "pass")
            self.assertTrue(st["ksecretdUnlocked"])
            self.assertEqual(st["chromeLoginCount"], 2)  # blacklisted row excluded
            self.assertEqual(len([c for c in called_cmds if c[0] == "secret-tool"]), 0)

            # Lookup must return opaque cred:// handle with ZERO secret exposure and ZERO secret-tool decryption
            lookup_res = vault.lookup("hp.com")
            self.assertTrue(lookup_res["ok"])
            self.assertTrue(lookup_res["found"])
            self.assertEqual(lookup_res["source"], "chrome-ksecretd")
            self.assertEqual(lookup_res["domain"], "hp.com")
            self.assertEqual(lookup_res["username"], "jonathan@hp.com")
            self.assertFalse(lookup_res["secretExposedToLlm"])
            self.assertTrue(lookup_res["handle"].startswith("cred://hpos/chrome-ksecretd/hp.com/"))
            self.assertNotIn(hp_secret, json.dumps(lookup_res))
            self.assertEqual(len([c for c in called_cmds if c[0] == "secret-tool"]), 0)

            handle = lookup_res["handle"]

            # Origin enforcement checks: HTTP, wrong domain, evilhp.com, and userinfo URLs MUST fail
            for bad_origin in (
                "http://hp.com/login",
                "https://evil.com/login",
                "https://evilhp.com/login",
                "https://hp.com@evil.com/login",
                "",
            ):
                with self.subTest(bad_origin=bad_origin):
                    with self.assertRaises(PermissionError):
                        vault.resolve_secret_for_verified_origin(handle, bad_origin)

            # Valid subdomain HTTPS origin on a fresh VaultChain instance (stateless cross-process handle test!)
            vault2 = VaultChain(
                chrome_config_dir=self.chrome_dir,
                pass_dir=self.pass_dir,
                config_dir=self.cfg_dir,
                audit_path=self.audit_path,
                system_flag=self.sys_flag,
                cmdline_path=self.cmdline,
                cmd_runner=fake_runner,
            )
            resolved = vault2.resolve_secret_for_verified_origin(handle, "https://login.hp.com/oauth2/authorize")
            self.assertTrue(resolved["ok"])
            self.assertEqual(resolved["username"], "jonathan@hp.com")
            self.assertEqual(resolved["secret"], hp_secret)

            # Profile 1 legacy meta.version=20 credential also resolves accurately
            ms_lookup = vault2.lookup("login.microsoftonline.com")
            self.assertTrue(ms_lookup["found"])
            ms_resolved = vault2.resolve_secret_for_verified_origin(
                ms_lookup["handle"],
                "https://login.microsoftonline.com/common/oauth2",
            )
            self.assertEqual(ms_resolved["secret"], ms_secret)

            # Audit log records cred_handle_injected WITHOUT any secret material
            events = read_audit_events(audit_path=self.audit_path)
            self.assertEqual(len(events), 2)
            self.assertEqual(events[0]["event"], "cred_handle_injected")
            raw_audit = self.audit_path.read_text(encoding="utf-8")
            self.assertNotIn(hp_secret, raw_audit)
            self.assertNotIn(ms_secret, raw_audit)
        finally:
            live_chrome_conn.close()

    def test_fallback_to_pass_store_without_spawning_gpg_on_lookup(self) -> None:
        gpg_entry = self.pass_dir / "work" / "github.com" / "jonathan.gpg"
        gpg_entry.parent.mkdir(parents=True, exist_ok=True)
        gpg_entry.write_bytes(b"FAKE_GPG_CIPHERTEXT_BYTES")

        spawned_cmds: list[list[str]] = []

        def fake_runner(cmd: list[str], **_kw: object) -> subprocess.CompletedProcess[bytes]:
            spawned_cmds.append(cmd)
            if cmd[:2] == ["pass", "show"]:
                self.assertEqual(cmd[2], "work/github.com/jonathan")
                body = b"PassFallback-Secret-77!\nusername: jonathanwilner\notpauth://totp/ignore\n"
                return subprocess.CompletedProcess(cmd, 0, body, b"")
            return subprocess.CompletedProcess(cmd, 1, b"", b"")

        vault = VaultChain(
            chrome_config_dir=self.chrome_dir,
            pass_dir=self.pass_dir,
            config_dir=self.cfg_dir,
            audit_path=self.audit_path,
            system_flag=self.sys_flag,
            cmdline_path=self.cmdline,
            cmd_runner=fake_runner,
        )

        # Lookup finds pass entry without running `pass show` or `gpg`
        res = vault.lookup("github.com")
        self.assertTrue(res["found"])
        self.assertEqual(res["source"], "pass")
        self.assertEqual(res["domain"], "github.com")
        self.assertEqual(res["username"], "jonathan")
        self.assertTrue(res["handle"].startswith("cred://hpos/pass/github.com/"))
        self.assertFalse(any(c[0] in ("pass", "gpg") for c in spawned_cmds))

        # `evilgithub.com` must NOT match `github.com`
        evil_res = vault.lookup("evilgithub.com")
        self.assertFalse(evil_res["found"])
        self.assertIsNone(evil_res["handle"])

        # Resolve invokes `pass show` only after HTTPS origin check succeeds
        resolved = vault.resolve_secret_for_verified_origin(res["handle"], "https://gist.github.com/login")
        self.assertEqual(resolved["secret"], "PassFallback-Secret-77!")
        self.assertEqual(resolved["username"], "jonathanwilner")
        self.assertTrue(any(c[:2] == ["pass", "show"] for c in spawned_cmds))

        # CLI `hp-os-auth lookup` never exposes secret
        with mock.patch.dict(
            os.environ,
            {
                "HPOS_CHROME_CONFIG_DIR": str(self.chrome_dir),
                "PASSWORD_STORE_DIR": str(self.pass_dir),
                "HPOS_AUTH_CONFIG_DIR": str(self.cfg_dir),
                "HPOS_AUTH_STATE_DIR": str(self.state_dir),
            },
        ):
            buf = io.StringIO()
            with mock.patch("sys.stdout", buf):
                rc = main_auth(["lookup", "--domain", "github.com"])
            self.assertEqual(rc, 0)
            cli_out = json.loads(buf.getvalue())
            self.assertEqual(cli_out["handle"], res["handle"])
            self.assertNotIn("secret", cli_out)


if __name__ == "__main__":
    unittest.main()
