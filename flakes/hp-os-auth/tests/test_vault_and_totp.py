"""Unit tests for VaultChain passless fallback/exclusions, Chrome sync helper, and RFC 6238 TotpManager."""

from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

_SRC = str(Path(__file__).resolve().parents[1] / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

from hpos_auth.allowlist import read_audit_events
from hpos_auth.totp import (
    TotpManager,
    build_otpauth_uri,
    compute_totp,
    normalize_base32_secret,
    parse_otpauth_uri,
)
from hpos_auth.vault import (
    VaultChain,
    default_pass_dir,
    default_pass_gnupghome,
    encrypt_chromium_v11,
    is_excluded_pass_relpath,
    iter_vault_pass_gpg_files,
)


# Official RFC 6238 Appendix B test seeds (ASCII) encoded to Base32
RFC6238_SEED_SHA1_B32 = base64.b32encode(b"12345678901234567890").decode("ascii")
RFC6238_SEED_SHA256_B32 = base64.b32encode(b"12345678901234567890123456789012").decode("ascii")
RFC6238_SEED_SHA512_B32 = base64.b32encode(
    b"1234567890123456789012345678901234567890123456789012345678901234"
).decode("ascii")

# (timestamp, algorithm, seed_b32, expected_8digit_otp)
RFC6238_VECTORS: tuple[tuple[int, str, str, str], ...] = (
    (59, "SHA1", RFC6238_SEED_SHA1_B32, "94287082"),
    (59, "SHA256", RFC6238_SEED_SHA256_B32, "46119246"),
    (59, "SHA512", RFC6238_SEED_SHA512_B32, "90693936"),
    (1111111109, "SHA1", RFC6238_SEED_SHA1_B32, "07081804"),
    (1111111109, "SHA256", RFC6238_SEED_SHA256_B32, "68084774"),
    (1111111109, "SHA512", RFC6238_SEED_SHA512_B32, "25091201"),
    (1111111111, "SHA1", RFC6238_SEED_SHA1_B32, "14050471"),
    (1111111111, "SHA256", RFC6238_SEED_SHA256_B32, "67062674"),
    (1111111111, "SHA512", RFC6238_SEED_SHA512_B32, "99943326"),
    (1234567890, "SHA1", RFC6238_SEED_SHA1_B32, "89005924"),
    (1234567890, "SHA256", RFC6238_SEED_SHA256_B32, "91819424"),
    (1234567890, "SHA512", RFC6238_SEED_SHA512_B32, "93441116"),
    (2000000000, "SHA1", RFC6238_SEED_SHA1_B32, "69279037"),
    (2000000000, "SHA256", RFC6238_SEED_SHA256_B32, "90698825"),
    (2000000000, "SHA512", RFC6238_SEED_SHA512_B32, "38618901"),
    (20000000000, "SHA1", RFC6238_SEED_SHA1_B32, "65353130"),
    (20000000000, "SHA256", RFC6238_SEED_SHA256_B32, "77737706"),
    (20000000000, "SHA512", RFC6238_SEED_SHA512_B32, "47863826"),
)


def _init_temp_gpg_keyring(gnupg_dir: Path) -> str:
    """Create an isolated temporary Ed25519/Cv25519 GPG keyring and return its fingerprint."""
    gnupg_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(gnupg_dir, 0o700)
    batch_spec = (
        "%no-protection\n"
        "Key-Type: eddsa\n"
        "Key-Curve: ed25519\n"
        "Key-Usage: cert,sign\n"
        "Subkey-Type: ecdh\n"
        "Subkey-Curve: cv25519\n"
        "Subkey-Usage: encrypt\n"
        "Name-Real: HPOS Vault Test\n"
        "Name-Email: vault-test@hpos.local\n"
        "Expire-Date: 0\n"
        "%commit\n"
    ).encode("utf-8")
    gen = subprocess.run(
        ["gpg", "--homedir", str(gnupg_dir), "--batch", "--quiet", "--gen-key"],
        input=batch_spec,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=True,
        timeout=15.0,
    )
    _ = gen
    listing = subprocess.run(
        [
            "gpg",
            "--homedir",
            str(gnupg_dir),
            "--batch",
            "--with-colons",
            "--list-keys",
            "vault-test@hpos.local",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=True,
        timeout=10.0,
    )
    for line in listing.stdout.decode("utf-8").splitlines():
        if line.startswith("fpr:"):
            parts = line.split(":")
            if len(parts) > 9 and parts[9]:
                return parts[9]
    raise RuntimeError("Failed to extract generated GPG key fingerprint")


class Rfc6238TotpTests(unittest.TestCase):
    def test_rfc6238_official_vectors_sha1_sha256_sha512(self) -> None:
        for ts, alg, seed_b32, expected_code in RFC6238_VECTORS:
            with self.subTest(ts=ts, alg=alg):
                res = compute_totp(
                    seed_b32,
                    for_time=ts,
                    digits=8,
                    period=30,
                    algorithm=alg,
                )
                self.assertEqual(res["totpCode"], expected_code)
                self.assertEqual(res["digits"], 8)
                self.assertEqual(res["period"], 30)
                self.assertEqual(res["counter"], ts // 30)
                self.assertEqual(res["remainingSeconds"], 30 - (ts % 30))

    def test_parse_and_build_otpauth_uri_and_rejections(self) -> None:
        # 1. Raw Base32 with spaces and hyphens (Google / Microsoft authenticator setup format)
        spaced_secret = "jbsw y3dp - ehpk 3pxp"
        raw_bytes = normalize_base32_secret(spaced_secret)
        self.assertEqual(base64.b32encode(raw_bytes).decode("ascii"), "JBSWY3DPEHPK3PXP")

        parsed_raw = parse_otpauth_uri(
            spaced_secret,
            default_domain="microsoft.com",
            default_account="jonathan@hp.com",
        )
        self.assertEqual(parsed_raw["secret"], "JBSWY3DPEHPK3PXP")
        self.assertEqual(parsed_raw["domain"], "microsoft.com")
        self.assertEqual(parsed_raw["account"], "jonathan@hp.com")
        self.assertEqual(parsed_raw["algorithm"], "SHA1")
        self.assertEqual(parsed_raw["digits"], 6)
        self.assertEqual(parsed_raw["period"], 30)

        # 2. Standard Google / Microsoft / PingID otpauth://totp/... URIs
        ms_uri = (
            "otpauth://totp/Microsoft:jonathan%40hp.com"
            "?secret=JBSWY3DPEHPK3PXP&issuer=Microsoft&algorithm=SHA256&digits=6&period=30"
        )
        parsed_ms = parse_otpauth_uri(ms_uri, default_domain="login.microsoftonline.com")
        self.assertEqual(parsed_ms["issuer"], "Microsoft")
        self.assertEqual(parsed_ms["account"], "jonathan@hp.com")
        self.assertEqual(parsed_ms["algorithm"], "SHA256")
        self.assertEqual(parsed_ms["digits"], 6)
        self.assertEqual(parsed_ms["period"], 30)
        self.assertEqual(parsed_ms["domain"], "login.microsoftonline.com")

        ping_uri = build_otpauth_uri(
            secret_b32=spaced_secret,
            domain="pingone.com",
            account="jonathan@hp.com",
            issuer="HP PingID",
            algorithm="SHA512",
            digits=8,
            period=60,
        )
        reparsed = parse_otpauth_uri(ping_uri)
        self.assertEqual(reparsed["secret"], "JBSWY3DPEHPK3PXP")
        self.assertEqual(reparsed["issuer"], "HP PingID")
        self.assertEqual(reparsed["account"], "jonathan@hp.com")
        self.assertEqual(reparsed["algorithm"], "SHA512")
        self.assertEqual(reparsed["digits"], 8)
        self.assertEqual(reparsed["period"], 60)

        # URI parameters override compute_totp defaults automatically
        code_from_uri = compute_totp(
            f"otpauth://totp/RFC:test?secret={RFC6238_SEED_SHA256_B32}&algorithm=SHA256&digits=8&period=30",
            for_time=1234567890,
        )
        self.assertEqual(code_from_uri["totpCode"], "91819424")

        # 3. Rejections: empty/invalid Base32, otpauth://hotp, bad digits/period/algorithm
        for bad_secret in ("", "   ", "0189INVALIDBASE32!!", "A"):
            with self.subTest(bad_secret=bad_secret):
                with self.assertRaises(ValueError):
                    normalize_base32_secret(bad_secret)

        for bad_uri in (
            "otpauth://hotp/Example:alice?secret=JBSWY3DPEHPK3PXP&counter=1",
            "http://totp/Example:alice?secret=JBSWY3DPEHPK3PXP",
            "otpauth://totp/Example:alice?issuer=Example",
            "otpauth://totp/Example:alice?secret=JBSWY3DPEHPK3PXP&algorithm=MD5",
            "otpauth://totp/Example:alice?secret=JBSWY3DPEHPK3PXP&digits=5",
            "otpauth://totp/Example:alice?secret=JBSWY3DPEHPK3PXP&digits=9",
            "otpauth://totp/Example:alice?secret=JBSWY3DPEHPK3PXP&period=10",
            "otpauth://totp/Example:alice?secret=JBSWY3DPEHPK3PXP&period=300",
        ):
            with self.subTest(bad_uri=bad_uri):
                with self.assertRaises(ValueError):
                    parse_otpauth_uri(bad_uri)


class VaultExclusionsAndChromeExportTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.fake_home = self.root / "home"
        self.cfg_dir = self.root / "config"
        self.state_dir = self.root / "state"
        self.chrome_dir = self.root / "google-chrome"
        self.passless_root = self.fake_home / ".local" / "share" / "passless"
        self.pass_dir = self.passless_root / "password-store"
        self.gnupg_dir = self.passless_root / "gnupg"
        self.sys_flag = self.root / "sys_DISABLED"
        self.cmdline = self.root / "cmdline"
        self.cmdline.write_text("BOOT_IMAGE=/nix/store/kernel quiet\n", encoding="utf-8")
        self.audit_path = self.state_dir / "audit.jsonl"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_default_pass_dir_and_gnupghome_autodetection(self) -> None:
        clean_env = {
            k: v
            for k, v in os.environ.items()
            if k not in ("HPOS_PASS_DIR", "PASSWORD_STORE_DIR", "HPOS_PASS_GNUPGHOME", "GNUPGHOME")
        }
        clean_env["HOME"] = str(self.fake_home)

        with mock.patch.dict(os.environ, clean_env, clear=True):
            # Fallback to ~/.password-store before passless .gpg-id exists
            self.assertEqual(default_pass_dir(), self.fake_home / ".password-store")

            # Once ~/.local/share/passless/password-store/.gpg-id exists, it wins automatically
            self.pass_dir.mkdir(parents=True, exist_ok=True)
            (self.pass_dir / ".gpg-id").write_text("FPR123\n", encoding="utf-8")
            self.gnupg_dir.mkdir(parents=True, exist_ok=True)
            self.assertEqual(default_pass_dir(), self.pass_dir)
            self.assertEqual(default_pass_gnupghome(self.pass_dir), self.gnupg_dir)

            # Env overrides win in documented order
            override_store = self.root / "custom-store"
            with mock.patch.dict(os.environ, {"PASSWORD_STORE_DIR": str(override_store)}):
                self.assertEqual(default_pass_dir(), override_store)
                with mock.patch.dict(os.environ, {"HPOS_PASS_DIR": str(self.root / "hpos-store")}):
                    self.assertEqual(default_pass_dir(), self.root / "hpos-store")

    def test_vault_excludes_fido2_checks_recipients_totp_and_hidden_while_matching_vault_entries(
        self,
    ) -> None:
        self.pass_dir.mkdir(parents=True, exist_ok=True)
        (self.pass_dir / ".gpg-id").write_text("TESTKEY\n", encoding="utf-8")
        self.gnupg_dir.mkdir(parents=True, exist_ok=True)

        # Excluded non-password files
        excluded_files = [
            "fido2/pingone.com/2c5a8f44d725c94a.gpg",
            "fido2/microsoft.com/aabbccdd00112233.gpg",
            "checks/healthprobe.com/canary.gpg",
            "recipients/admin.gpg",
            "totp/totponly.com/jonathan@hp.com.gpg",
            ".git/objects/aa/deadbeef.gpg",
            "vault/.hidden/secret.com/user.gpg",
        ]
        for rel in excluded_files:
            self.assertTrue(is_excluded_pass_relpath(rel), rel)
            p = self.pass_dir / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b"CBOR_OR_NON_PASSWORD_CIPHERTEXT")

        # Valid website password files
        valid_files = [
            "vault/hp.com/jonathan@hp.com.gpg",
            "github.com/jonathanwilner.gpg",
        ]
        for rel in valid_files:
            self.assertFalse(is_excluded_pass_relpath(rel), rel)
            p = self.pass_dir / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b"PASSWORD_GPG_CIPHERTEXT")

        discovered = [p.relative_to(self.pass_dir).as_posix() for p in iter_vault_pass_gpg_files(self.pass_dir)]
        self.assertEqual(discovered, sorted(valid_files))

        captured_envs: list[dict[str, str] | None] = []

        def fake_runner(
            cmd: list[str],
            *,
            env: dict[str, str] | None = None,
            **_kw: object,
        ) -> subprocess.CompletedProcess[bytes]:
            if cmd[:2] == ["pass", "show"]:
                captured_envs.append(env)
                return subprocess.CompletedProcess(
                    cmd,
                    0,
                    b"VaultSyncedHpPass!\nusername: jonathan@hp.com\n",
                    b"",
                )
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
        st = vault.status()
        self.assertEqual(st["passEntryCount"], 2)
        self.assertEqual(st["passCount"], 2)
        self.assertEqual(st["vaultEntries"], 1)
        self.assertEqual(st["totpEntries"], 1)
        self.assertTrue(st["passAvailable"])

        # Excluded domains from fido2/, checks/, and totp/ MUST NOT match cred:// lookups
        for forbidden_domain in ("pingone.com", "microsoft.com", "healthprobe.com", "totponly.com", "secret.com"):
            with self.subTest(forbidden_domain=forbidden_domain):
                res = vault.lookup(forbidden_domain)
                self.assertFalse(res["found"])
                self.assertIsNone(res["handle"])

        # Valid vault/<domain>/<user>.gpg matches cleanly and passes --homedir to pass/gpg
        hp_res = vault.lookup("hp.com")
        self.assertTrue(hp_res["found"])
        self.assertEqual(hp_res["source"], "pass")
        self.assertEqual(hp_res["domain"], "hp.com")
        self.assertEqual(hp_res["username"], "jonathan@hp.com")

        resolved = vault.resolve_secret_for_verified_origin(hp_res["handle"], "https://login.hp.com/")
        self.assertEqual(resolved["secret"], "VaultSyncedHpPass!")
        self.assertEqual(len(captured_envs), 1)
        assert captured_envs[0] is not None
        self.assertEqual(captured_envs[0]["GNUPGHOME"], str(self.gnupg_dir))
        self.assertIn(f"--homedir {self.gnupg_dir}", captured_envs[0]["PASSWORD_STORE_GPG_OPTS"])

    def test_iter_decrypted_chrome_credentials_deduplicates_by_recency(self) -> None:
        safe_secret = b"TestSafeStorageMasterKey"
        db_path = self.chrome_dir / "Default" / "Login Data"
        db_path.parent.mkdir(parents=True, exist_ok=True)

        old_pw = encrypt_chromium_v11("OldHpPassword1", safe_secret, db_meta_version=43, domain="hp.com")
        new_pw = encrypt_chromium_v11("NewHpPassword2", safe_secret, db_meta_version=43, domain="hp.com")
        gh_pw = encrypt_chromium_v11("GithubPass99", safe_secret, db_meta_version=43, domain="github.com")
        empty_pw = encrypt_chromium_v11("", safe_secret, db_meta_version=43, domain="empty.com")

        conn = sqlite3.connect(str(db_path))
        try:
            cur = conn.cursor()
            cur.execute("CREATE TABLE meta (key LONGVARCHAR NOT NULL UNIQUE PRIMARY KEY, value LONGVARCHAR)")
            cur.execute("INSERT INTO meta (key, value) VALUES ('version', '43')")
            cur.execute(
                """
                CREATE TABLE logins (
                    origin_url VARCHAR NOT NULL,
                    signon_realm VARCHAR NOT NULL,
                    username_value VARCHAR,
                    password_value BLOB,
                    blacklisted_by_user INTEGER NOT NULL DEFAULT 0,
                    date_password_modified INTEGER NOT NULL DEFAULT 0,
                    date_last_used INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            rows = [
                ("https://hp.com/old", "https://hp.com/", "jonathan@hp.com", old_pw, 0, 100, 500),
                ("https://hp.com/new", "https://hp.com/", "jonathan@hp.com", new_pw, 0, 200, 400),
                ("https://github.com/login", "https://github.com/", "jwilner", gh_pw, 0, 50, 900),
                ("https://blocked.com/", "https://blocked.com/", "blk", gh_pw, 1, 999, 999),
                ("https://empty.com/", "https://empty.com/", "emp", empty_pw, 0, 999, 999),
            ]
            cur.executemany(
                "INSERT INTO logins VALUES (?, ?, ?, ?, ?, ?, ?)",
                rows,
            )
            conn.commit()
        finally:
            conn.close()

        def fake_runner(cmd: list[str], **_kw: object) -> subprocess.CompletedProcess[bytes]:
            if "NameHasOwner" in cmd:
                return subprocess.CompletedProcess(cmd, 0, b"b true\n", b"")
            if cmd[:2] == ["secret-tool", "lookup"] and "chrome_libsecret_os_crypt_password_v2" in cmd:
                return subprocess.CompletedProcess(cmd, 0, safe_secret, b"")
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
        exported = vault.iter_decrypted_chrome_credentials()
        self.assertEqual(len(exported), 2)
        by_domain = {item["domain"]: item for item in exported}
        self.assertEqual(by_domain["hp.com"]["password"], "NewHpPassword2")
        self.assertEqual(by_domain["hp.com"]["username"], "jonathan@hp.com")
        self.assertEqual(by_domain["hp.com"]["originUrl"], "https://hp.com/new")
        self.assertEqual(by_domain["github.com"]["password"], "GithubPass99")
        self.assertEqual(by_domain["github.com"]["dateLastUsed"], 900)
        self.assertFalse(self.audit_path.exists())


@unittest.skipUnless(shutil.which("gpg"), "gpg binary is required for real keyring round-trip test")
class TotpManagerGpgRoundTripTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.gnupg_dir = self.root / "gnupg"
        self.pass_dir = self.root / "password-store"
        self.audit_path = self.root / "state" / "audit.jsonl"
        self.fpr = _init_temp_gpg_keyring(self.gnupg_dir)
        self.pass_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        (self.pass_dir / ".gpg-id").write_text(f"{self.fpr}\n", encoding="utf-8")

    def tearDown(self) -> None:
        gpgconf = shutil.which("gpgconf")
        if gpgconf and self.gnupg_dir.is_dir():
            subprocess.run(
                [gpgconf, "--homedir", str(self.gnupg_dir), "--kill", "all"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
        self._tmp.cleanup()

    def _assert_no_secrets_leaked(self, payload: object, *forbidden_secrets: str) -> None:
        serialized = json.dumps(payload)
        for sec in forbidden_secrets:
            self.assertNotIn(sec, serialized)
            self.assertNotIn(sec.lower(), serialized.lower())
        if isinstance(payload, dict):
            for banned_key in ("secret", "uri", "otpauth", "seed"):
                self.assertNotIn(banned_key, payload)

    def test_real_gpg_totp_lifecycle_and_vault_otpauth_fallback_zero_secret_leakage(self) -> None:
        mgr = TotpManager(
            pass_dir=self.pass_dir,
            gnupghome=self.gnupg_dir,
            audit_path=self.audit_path,
        )

        # 1. Initial empty status
        st0 = mgr.status()
        self.assertTrue(st0["ok"])
        self.assertTrue(st0["available"])
        self.assertEqual(st0["entryCount"], 0)
        self.assertEqual(st0["domains"], [])
        self.assertEqual(st0["secretBytes"], 0)

        # 2. Enroll dedicated TOTP entry (SHA1 RFC6238 seed so expected code at t=59 is deterministic)
        enroll_res = mgr.add_entry(
            "hp.com",
            RFC6238_SEED_SHA1_B32,
            account="jonathan@hp.com",
            issuer="HP PingID",
            algorithm="SHA1",
            digits=8,
            period=30,
        )
        self.assertTrue(enroll_res["ok"])
        self.assertEqual(enroll_res["domain"], "hp.com")
        self.assertEqual(enroll_res["account"], "jonathan@hp.com")
        self.assertTrue(enroll_res["handle"].startswith("otp://hpos/pass/hp.com/"))
        self._assert_no_secrets_leaked(enroll_res, RFC6238_SEED_SHA1_B32)

        gpg_path = self.pass_dir / "totp" / "hp.com" / "jonathan@hp.com.gpg"
        self.assertTrue(gpg_path.is_file())
        self.assertEqual(stat.S_IMODE(gpg_path.stat().st_mode), 0o600)
        self.assertNotIn(RFC6238_SEED_SHA1_B32.encode("ascii"), gpg_path.read_bytes())

        # 3. list_entries and lookup_handle scan filesystem WITHOUT spawning gpg
        no_gpg_mgr = TotpManager(
            pass_dir=self.pass_dir,
            gnupghome=self.gnupg_dir,
            audit_path=self.audit_path,
            cmd_runner=lambda cmd, **_kw: (_ for _ in ()).throw(
                AssertionError(f"Filesystem scan must never spawn {cmd!r}")
            ),
        )
        st1 = no_gpg_mgr.status()
        self.assertEqual(st1["entryCount"], 1)
        self.assertEqual(st1["domains"], ["hp.com"])

        entries = no_gpg_mgr.list_entries()
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["domain"], "hp.com")
        self.assertEqual(entries[0]["account"], "jonathan@hp.com")
        self.assertEqual(entries[0]["source"], "totp")
        self.assertEqual(entries[0]["handle"], enroll_res["handle"])
        self._assert_no_secrets_leaked(entries, RFC6238_SEED_SHA1_B32)

        lookup_res = no_gpg_mgr.lookup_handle("hp.com", account="jonathan@hp.com")
        self.assertTrue(lookup_res["found"])
        self.assertEqual(lookup_res["handle"], enroll_res["handle"])
        self.assertFalse(lookup_res["secretExposedToLlm"])
        self._assert_no_secrets_leaked(lookup_res, RFC6238_SEED_SHA1_B32)

        # 4. generate_code decrypts via real gpg and returns exact RFC 6238 code with zero seed keys
        gen_res = mgr.generate_code("hp.com", account="jonathan@hp.com", for_time=59)
        self.assertTrue(gen_res["ok"])
        self.assertTrue(gen_res["found"])
        self.assertEqual(gen_res["totpCode"], "94287082")
        self.assertEqual(gen_res["digits"], 8)
        self.assertEqual(gen_res["period"], 30)
        self.assertEqual(gen_res["remainingSeconds"], 1)
        self.assertEqual(gen_res["issuer"], "HP PingID")
        self.assertEqual(gen_res["handle"], enroll_res["handle"])
        self._assert_no_secrets_leaked(gen_res, RFC6238_SEED_SHA1_B32)

        # 5. Fallback reading of an `otpauth://totp/...` line inside `vault/example.com/alice.gpg`
        vault_entry_file = self.pass_dir / "vault" / "example.com" / "alice.gpg"
        vault_entry_file.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        vault_plaintext = (
            "AliceWebsiteLoginPassword!99\n"
            "username: alice@example.com\n"
            f"otpauth://totp/ExampleCorp:alice%40example.com?secret={RFC6238_SEED_SHA256_B32}&issuer=ExampleCorp&algorithm=SHA256&digits=8&period=30\n"
        ).encode("utf-8")
        enc_vault = subprocess.run(
            [
                "gpg",
                "--homedir",
                str(self.gnupg_dir),
                "--batch",
                "--yes",
                "--trust-model",
                "always",
                "--encrypt",
                "--recipient",
                self.fpr,
            ],
            input=vault_plaintext,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=True,
        )
        vault_entry_file.write_bytes(enc_vault.stdout)
        os.chmod(vault_entry_file, 0o600)

        # VaultChain resolves line 1 password via `gpg --homedir` fallback even if `pass` CLI is absent
        def gpg_only_runner(
            cmd: list[str],
            *,
            input_bytes: bytes | None = None,
            env: dict[str, str] | None = None,
            timeout: float = 10.0,
        ) -> subprocess.CompletedProcess[bytes]:
            if cmd and cmd[0] == "pass":
                return subprocess.CompletedProcess(cmd, 127, b"", b"pass: not installed")
            return subprocess.run(
                cmd,
                input=input_bytes,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=env,
                check=False,
                timeout=timeout,
            )

        vc = VaultChain(
            chrome_config_dir=self.root / "no-chrome",
            pass_dir=self.pass_dir,
            pass_gnupghome=self.gnupg_dir,
            config_dir=self.root / "cfg",
            audit_path=self.audit_path,
            system_flag=self.root / "no-flag",
            cmdline_path=self.root / "no-cmdline",
            cmd_runner=gpg_only_runner,
        )
        pw_lookup = vc.lookup("example.com")
        self.assertTrue(pw_lookup["found"])
        pw_resolved = vc.resolve_secret_for_verified_origin(pw_lookup["handle"], "https://example.com/login")
        self.assertEqual(pw_resolved["secret"], "AliceWebsiteLoginPassword!99")
        self.assertEqual(pw_resolved["username"], "alice@example.com")

        # TotpManager falls back to vault/example.com/alice.gpg and computes the SHA256 TOTP code
        vault_handle_res = no_gpg_mgr.lookup_handle("example.com", account="alice")
        self.assertTrue(vault_handle_res["found"])
        self.assertTrue(vault_handle_res["handle"].startswith("otp://hpos/pass/example.com/"))
        self._assert_no_secrets_leaked(vault_handle_res, RFC6238_SEED_SHA256_B32)

        vault_totp_res = mgr.generate_code("example.com", account="alice", for_time=1234567890)
        self.assertTrue(vault_totp_res["ok"])
        self.assertTrue(vault_totp_res["found"])
        self.assertEqual(vault_totp_res["totpCode"], "91819424")
        self.assertEqual(vault_totp_res["account"], "alice@example.com")
        self.assertEqual(vault_totp_res["issuer"], "ExampleCorp")
        self._assert_no_secrets_leaked(vault_totp_res, RFC6238_SEED_SHA256_B32, "AliceWebsiteLoginPassword!99")

        # 6. remove_entry deletes totp/hp.com/jonathan@hp.com.gpg and cleans empty totp/hp.com directory
        rm_res = mgr.remove_entry("hp.com", account="jonathan@hp.com")
        self.assertTrue(rm_res["ok"])
        self.assertTrue(rm_res["removed"])
        self.assertEqual(rm_res["removedEntries"], ["totp/hp.com/jonathan@hp.com"])
        self.assertFalse(gpg_path.exists())
        self.assertFalse((self.pass_dir / "totp" / "hp.com").exists())
        self.assertEqual(mgr.status()["entryCount"], 0)

        # 7. Audit log has all lifecycle events and ZERO secret seeds, passwords, or TOTP codes
        audit_text = self.audit_path.read_text(encoding="utf-8")
        for forbidden in (
            RFC6238_SEED_SHA1_B32,
            RFC6238_SEED_SHA256_B32,
            "AliceWebsiteLoginPassword!99",
            "94287082",
            "91819424",
            "otpauth://",
        ):
            self.assertNotIn(forbidden, audit_text)
            self.assertNotIn(forbidden.lower(), audit_text.lower())

        event_names = [e["event"] for e in read_audit_events(audit_path=self.audit_path)]
        for expected_event in (
            "totp_entry_enrolled",
            "totp_handle_looked_up",
            "totp_code_generated",
            "totp_entry_removed",
        ):
            self.assertIn(expected_event, event_names)


if __name__ == "__main__":
    unittest.main()
