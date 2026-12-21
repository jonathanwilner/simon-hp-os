"""Unit tests for `PasswordSyncRotator` (`password_rotate.py`) and `HarmonyVaultSync` (`harmony_sync.py`)."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile
import unittest

from hpos_auth.harmony_sync import (
    HarmonyVaultSync,
    read_gpg_id_fingerprints,
    sanitize_vault_entry_relpath,
)
from hpos_auth.password_rotate import (
    PasswordSyncRotator,
    discover_nix_repo_dir,
    generate_linux_password_hash,
    parse_secrets_nix_recipients,
)
from hpos_auth.tpm_wallet import (
    InMemoryMockTpmBackend,
    TpmWalletManager,
    derive_kdewallet_hash,
)
from hpos_auth.vault import CHROMIUM_FALLBACK_KEY, VaultChain, encrypt_chromium_v11


def _init_gpg_keypair(gnupghome: Path, uid: str) -> tuple[str, str, str]:
    """Generate a fast Ed25519+Cv25519 test keypair in `gnupghome`; return (fpr, pub_armor, sec_armor)."""
    gnupghome.mkdir(parents=True, exist_ok=True, mode=0o700)
    base = ["gpg", "--homedir", str(gnupghome), "--batch"]
    subprocess.run(
        [*base, "--passphrase", "", "--quick-gen-key", uid, "ed25519", "cert,sign", "1y"],
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    colons = subprocess.run(
        [*base, "--with-colons", "--list-keys"],
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    ).stdout
    fpr = ""
    saw_pub = False
    for line in colons.splitlines():
        parts = line.split(":")
        if parts[0] == "pub":
            saw_pub = True
        elif parts[0] == "fpr" and saw_pub:
            fpr = parts[9].strip().upper()
            break
    if not fpr:
        raise RuntimeError("Failed to extract generated test GPG primary fingerprint")

    subprocess.run(
        [*base, "--passphrase", "", "--quick-add-key", fpr, "cv25519", "encr", "1y"],
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    pub_armor = subprocess.run(
        [*base, "--armor", "--export", fpr],
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    ).stdout
    sec_armor = subprocess.run(
        [*base, "--pinentry-mode", "loopback", "--passphrase", "", "--armor", "--export-secret-keys", fpr],
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    ).stdout
    return fpr, pub_armor, sec_armor


def _kill_gpg_agent(gnupghome: Path) -> None:
    if shutil.which("gpgconf") and gnupghome.is_dir():
        subprocess.run(
            ["gpgconf", "--homedir", str(gnupghome), "--kill", "gpg-agent"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )


def _create_chrome_login_db(db_path: Path, rows: list[tuple[str, str, str, int]]) -> None:
    """Create a Chromium v11 `Login Data` SQLite file with meta.version = 43."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    db_path.unlink(missing_ok=True)
    conn = sqlite3.connect(str(db_path))
    try:
        cur = conn.cursor()
        cur.execute("CREATE TABLE meta (key VARCHAR NOT NULL UNIQUE PRIMARY KEY, value VARCHAR)")
        cur.execute("INSERT INTO meta (key, value) VALUES ('version', '43')")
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
        for origin_url, username, plaintext_pw, last_used in rows:
            domain = origin_url.split("://", 1)[-1].split("/", 1)[0]
            blob = encrypt_chromium_v11(
                plaintext_pw,
                CHROMIUM_FALLBACK_KEY,
                db_meta_version=43,
                domain=domain,
            )
            cur.execute(
                """
                INSERT INTO logins (origin_url, signon_realm, username_value, password_value, blacklisted_by_user, date_last_used)
                VALUES (?, ?, ?, ?, 0, ?)
                """,
                (origin_url, origin_url, username, sqlite3.Binary(blob), last_used),
            )
        conn.commit()
    finally:
        conn.close()


class PasswordRotateTests(unittest.TestCase):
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

        self.repo_dir = self.root / "nix-repo"
        (self.repo_dir / "secrets").mkdir(parents=True, exist_ok=True)

        # Generate two real age keys (or deterministic fallback if age-keygen absent).
        self.host_age_key_file = self.root / "host-age.key"
        self.admin_age_key_file = self.root / "admin-age.key"
        self.host_age_pub = self._gen_age_key(self.host_age_key_file)
        self.admin_age_pub = self._gen_age_key(self.admin_age_key_file)

        self.host_ssh_pub_file = self.root / "ssh_host_ed25519_key.pub"
        self.host_ssh_pub_file.write_text(f"{self.host_age_pub}\n", encoding="utf-8")

        (self.repo_dir / "secrets.nix").write_text(
            f"""let
  # Host & admin keys (including # hash inside comment test)
  tweener = "{self.host_age_pub}";
  jonathan = "{self.admin_age_pub}";
in
{{
  "secrets/jonathan-password-hash.age".publicKeys = [ tweener jonathan ];
}}
""",
            encoding="utf-8",
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    @staticmethod
    def _gen_age_key(key_path: Path) -> str:
        res = subprocess.run(
            ["age-keygen", "-o", str(key_path)],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        combined = (res.stdout + "\n" + res.stderr + "\n" + key_path.read_text(encoding="utf-8"))
        for line in combined.splitlines():
            stripped = line.strip()
            if "age1" in stripped:
                idx = stripped.index("age1")
                return stripped[idx:].split()[0]
        raise RuntimeError("Failed to parse age1 public key from age-keygen")

    def _make_cmd_runner(self, *, fail_second_age: bool = False):
        age_calls = {"count": 0}

        def runner(
            cmd: list[str],
            *,
            input_bytes: bytes | None = None,
            env: dict[str, str] | None = None,
            timeout: float = 15.0,
        ) -> subprocess.CompletedProcess[bytes]:
            if cmd and cmd[0] == "busctl":
                if "NameHasOwner" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, b"b false\n", b"")
                return subprocess.CompletedProcess(cmd, 0, b"", b"")
            if cmd and cmd[0] == "age":
                age_calls["count"] += 1
                if fail_second_age and age_calls["count"] >= 2:
                    return subprocess.CompletedProcess(cmd, 1, b"", b"simulated age write failure")
            return subprocess.run(
                cmd,
                input=input_bytes,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=env,
                check=False,
                timeout=timeout,
            )

        return runner

    def _make_tpm_manager(self, cmd_runner=None) -> TpmWalletManager:
        return TpmWalletManager(
            state_dir=self.state_dir,
            config_dir=self.cfg_dir,
            salt_path=self.salt_path,
            audit_path=self.audit_path,
            backend=InMemoryMockTpmBackend(owner_seed=b"lane2-owner-seed"),
            system_flag=self.sys_flag,
            cmdline_path=self.cmdline,
            cmd_runner=cmd_runner or self._make_cmd_runner(),
            poll_attempts=1,
            poll_interval_s=0.0,
        )

    def test_parse_real_repo_secrets_nix_and_fallback(self) -> None:
        real_secrets = Path("/home/jonathan/src/nixos-amd/secrets.nix")
        if real_secrets.is_file():
            os_keys = parse_secrets_nix_recipients(real_secrets, "secrets/jonathan-password-hash.age")
            self.assertGreaterEqual(len(os_keys), 1)
            self.assertTrue(all(k.startswith("ssh-ed25519 ") for k in os_keys))

            gor_keys = parse_secrets_nix_recipients(real_secrets, "secrets/goran-kwallet-password.age")
            self.assertEqual(len(gor_keys), 2)
            self.assertTrue(any("root@goran" in k for k in gor_keys))
            self.assertTrue(any(k.startswith("age1") for k in gor_keys))

            multi_keys = parse_secrets_nix_recipients(real_secrets, "secrets/npd-mftp-password.age")
            self.assertEqual(len(multi_keys), 2)

            slaz_keys = parse_secrets_nix_recipients(real_secrets, "secrets/slazenger-kwallet-password.age")
            self.assertEqual(len(slaz_keys), 1)
            self.assertIn("root@panther", slaz_keys[0])

        # Fallback for unlisted host wallet secret uses host_pubkey_path + jonathan binding
        fb_keys = parse_secrets_nix_recipients(
            self.repo_dir / "secrets.nix",
            "secrets/armstrong-kwallet-password.age",
            host_pubkey_path=self.host_ssh_pub_file,
        )
        self.assertEqual(fb_keys, [self.host_age_pub, self.admin_age_pub])

    def test_discover_repo_and_activation_commands(self) -> None:
        self.assertEqual(discover_nix_repo_dir(self.repo_dir, host="armstrong"), self.repo_dir)
        self.assertIsNone(discover_nix_repo_dir(self.root / "missing-dir", host="armstrong"))

        rot = PasswordSyncRotator(
            tpm_manager=self._make_tpm_manager(),
            nix_repo_dir=self.repo_dir,
            host="armstrong",
            host_pubkey_path=self.host_ssh_pub_file,
        )
        self.assertEqual(
            rot.activation_command_for_host("armstrong"),
            "nom-tmux deploy-armstrong -- sudo armstrong-deploy-root switch",
        )
        self.assertEqual(
            rot.activation_command_for_host("edberg"),
            "nom-tmux deploy-edberg -- sudo nixos-rebuild switch --flake /home/jonathan/src/nixos-amd/hosts/edberg#edberg",
        )
        self.assertEqual(
            rot.activation_command_for_host("goran"),
            "nom-tmux deploy-goran -- home-manager switch --flake /home/jonathan/src/nixos-amd/goran#jonathan",
        )
        self.assertEqual(
            rot.activation_command_for_host("slazenger"),
            "nom-tmux deploy-slazenger -- sudo nixos-rebuild switch",
        )

    def test_generate_linux_password_hash_never_exposes_argv(self) -> None:
        seen_cmds: list[list[str]] = []
        pw = "UltraSecretPass!2026"

        def spy_runner(cmd: list[str], *, input_bytes: bytes | None = None, **_kw):
            seen_cmds.append(list(cmd))
            for arg in cmd:
                self.assertNotIn(pw, arg)
            return subprocess.run(cmd, input=input_bytes, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

        hashed = generate_linux_password_hash(pw, cmd_runner=spy_runner)
        self.assertTrue(hashed.startswith(("$y$", "$6$")))
        self.assertGreaterEqual(len(seen_cmds), 1)

    def test_full_rotate_success_and_zero_secret_leakage(self) -> None:
        runner = self._make_cmd_runner()
        mgr = self._make_tpm_manager(cmd_runner=runner)
        old_pw = "InitialWalletPass#2025"
        new_pw = "RotatedFleetPass#2026!"
        mgr.seal_wallet(old_pw, bind_pcr7=False)

        rotator = PasswordSyncRotator(
            tpm_manager=mgr,
            nix_repo_dir=self.repo_dir,
            host="armstrong",
            user="jonathan",
            cmd_runner=runner,
            host_pubkey_path=self.host_ssh_pub_file,
        )
        st = rotator.status()
        self.assertTrue(st["ok"])
        self.assertTrue(st["tpmEnrolled"])
        self.assertEqual(st["osHashRecipientsCount"], 2)
        self.assertEqual(st["walletRecipientsCount"], 2)
        self.assertEqual(st["secretBytes"], 0)

        res = rotator.rotate(old_pw, new_pw, confirm_password=new_pw)
        self.assertTrue(res["ok"])
        self.assertTrue(res["tpmVerified"])
        self.assertEqual(len(res["agenixFilesUpdated"]), 2)
        self.assertEqual(res["secretBytes"], 0)

        serialized = json.dumps(res)
        self.assertNotIn(old_pw, serialized)
        self.assertNotIn(new_pw, serialized)
        self.assertNotIn("$y$", serialized)
        self.assertNotIn("$6$", serialized)

        audit_raw = self.audit_path.read_text(encoding="utf-8")
        self.assertIn("password_wallet_sync_rotated", audit_raw)
        self.assertNotIn(old_pw, audit_raw)
        self.assertNotIn(new_pw, audit_raw)
        self.assertNotIn("$y$", audit_raw)

        # Verify TPM seal now unseals to the new 56-byte KDE Wallet hash
        unsealed = mgr.backend.unseal(mgr.state_dir)
        self.assertEqual(unsealed, derive_kdewallet_hash(new_pw, mgr.salt_path.read_bytes()))

        # Decrypt both .age files with the admin age identity to verify exact payloads
        os_age_file = self.repo_dir / "secrets/jonathan-password-hash.age"
        wallet_age_file = self.repo_dir / "secrets/armstrong-kwallet-password.age"
        dec_hash = subprocess.run(
            ["age", "-d", "-i", str(self.admin_age_key_file), str(os_age_file)],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        ).stdout
        self.assertTrue(dec_hash.endswith("\n"))
        self.assertTrue(dec_hash.strip().startswith(("$y$", "$6$")))

        dec_wallet = subprocess.run(
            ["age", "-d", "-i", str(self.host_age_key_file), str(wallet_age_file)],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        ).stdout
        self.assertEqual(dec_wallet, new_pw.encode("utf-8"))

    def test_current_password_mismatch_rejected_before_any_mutation(self) -> None:
        runner = self._make_cmd_runner()
        mgr = self._make_tpm_manager(cmd_runner=runner)
        old_pw = "CorrectOldPass#2025"
        mgr.seal_wallet(old_pw, bind_pcr7=False)
        pub_before = mgr.pub_path.read_bytes()
        priv_before = mgr.priv_path.read_bytes()

        rotator = PasswordSyncRotator(
            tpm_manager=mgr,
            nix_repo_dir=self.repo_dir,
            host="armstrong",
            cmd_runner=runner,
            host_pubkey_path=self.host_ssh_pub_file,
        )
        with self.assertRaisesRegex(ValueError, "does not match enrolled TPM 2.0"):
            rotator.rotate("WrongCurrentPass#999", "BrandNewPass#2026!")

        self.assertEqual(mgr.pub_path.read_bytes(), pub_before)
        self.assertEqual(mgr.priv_path.read_bytes(), priv_before)
        self.assertFalse((self.repo_dir / "secrets/jonathan-password-hash.age").exists())
        self.assertFalse((self.repo_dir / "secrets/armstrong-kwallet-password.age").exists())

    def test_automatic_rollback_restores_prior_tpm_seal_and_age_files_on_downstream_failure(self) -> None:
        good_runner = self._make_cmd_runner(fail_second_age=False)
        mgr = self._make_tpm_manager(cmd_runner=good_runner)
        old_pw = "StablePriorPass#2025"
        mgr.seal_wallet(old_pw, bind_pcr7=False)
        pub_before = mgr.pub_path.read_bytes()
        priv_before = mgr.priv_path.read_bytes()
        expected_old_hash = derive_kdewallet_hash(old_pw, mgr.salt_path.read_bytes())

        os_age = self.repo_dir / "secrets/jonathan-password-hash.age"
        os_age.write_bytes(b"PRIOR_OS_AGE_CIPHERTEXT")

        failing_runner = self._make_cmd_runner(fail_second_age=True)
        rotator = PasswordSyncRotator(
            tpm_manager=mgr,
            nix_repo_dir=self.repo_dir,
            host="armstrong",
            cmd_runner=failing_runner,
            host_pubkey_path=self.host_ssh_pub_file,
        )
        with self.assertRaisesRegex(RuntimeError, "age encryption failed"):
            rotator.rotate(old_pw, "AttemptedNewPass#2026!")

        # Prior TPM seal AND prior .age file are 100% restored; newly created second .age file is absent!
        self.assertEqual(mgr.pub_path.read_bytes(), pub_before)
        self.assertEqual(mgr.priv_path.read_bytes(), priv_before)
        self.assertEqual(mgr.backend.unseal(mgr.state_dir), expected_old_hash)
        self.assertEqual(os_age.read_bytes(), b"PRIOR_OS_AGE_CIPHERTEXT")
        self.assertFalse((self.repo_dir / "secrets/armstrong-kwallet-password.age").exists())
        self.assertIn("password_wallet_sync_rolled_back", self.audit_path.read_text(encoding="utf-8"))

    def test_escape_valve_refuses_rotation(self) -> None:
        self.sys_flag.write_text("DISABLED\n", encoding="utf-8")
        rotator = PasswordSyncRotator(
            tpm_manager=self._make_tpm_manager(),
            nix_repo_dir=self.repo_dir,
            host="armstrong",
            host_pubkey_path=self.host_ssh_pub_file,
        )
        with self.assertRaises(PermissionError):
            rotator.rotate("", "ValidNewPass#2026", verify_current=False)


class HarmonyVaultSyncTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.host_gpg = self.root / "host-gnupg"
        self.phone_gpg = self.root / "phone-gnupg"
        self.pass_dir = self.root / "passless-store"
        (self.pass_dir / "recipients").mkdir(parents=True, exist_ok=True)
        (self.pass_dir / "fido2" / "hp.com").mkdir(parents=True, exist_ok=True)
        (self.pass_dir / "fido2" / "hp.com" / "deadbeef.gpg").write_bytes(b"UNTOUCHED_FIDO2_CRED")

        self.cfg_dir = self.root / "config"
        self.state_dir = self.root / "state"
        self.audit_path = self.state_dir / "audit.jsonl"
        self.sys_flag = self.root / "sys_DISABLED"
        self.cmdline = self.root / "cmdline"
        self.cmdline.write_text("BOOT_IMAGE=/nix/store/vmlinuz quiet\n", encoding="utf-8")

        self.host_fpr, self.host_pub, self.host_sec = _init_gpg_keypair(
            self.host_gpg,
            "Armstrong Host <armstrong@passless.invalid>",
        )
        self.phone_fpr, self.phone_pub, self.phone_sec = _init_gpg_keypair(
            self.phone_gpg,
            "HarmonyOS Mate Phone <harmony@passless.invalid>",
        )

        (self.pass_dir / "recipients" / "armstrong.asc").write_text(self.host_pub, encoding="utf-8")
        (self.pass_dir / ".gpg-id").write_text(f"{self.host_fpr}\n", encoding="utf-8")

        self.chrome_dir = self.root / "google-chrome"
        self.login_db = self.chrome_dir / "Default" / "Login Data"
        self.pw_hp_v1 = "HpLoginSecret!Alpha1"
        self.pw_gh_v1 = "GitHubTokenSecret!Beta2"
        _create_chrome_login_db(
            self.login_db,
            [
                ("https://login.hp.com/auth", "jonathan@hp.com", self.pw_hp_v1, 200),
                ("https://github.com/login", "jonathanwilner", self.pw_gh_v1, 100),
                ("https://internal.hp.com/", "", "DefaultUserSecret!Gamma3", 50),
            ],
        )

    def tearDown(self) -> None:
        _kill_gpg_agent(self.host_gpg)
        _kill_gpg_agent(self.phone_gpg)
        self._tmp.cleanup()

    def _no_dbus_runner(
        self,
        cmd: list[str],
        *,
        input_bytes: bytes | None = None,
        env: dict[str, str] | None = None,
        timeout: float = 15.0,
    ) -> subprocess.CompletedProcess[bytes]:
        if cmd and cmd[0] == "busctl" and "NameHasOwner" in cmd:
            return subprocess.CompletedProcess(cmd, 0, b"b false\n", b"")
        return subprocess.run(
            cmd,
            input=input_bytes,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            check=False,
            timeout=timeout,
        )

    def _make_sync(self) -> tuple[HarmonyVaultSync, VaultChain]:
        vc = VaultChain(
            chrome_config_dir=self.chrome_dir,
            pass_dir=self.pass_dir,
            config_dir=self.cfg_dir,
            audit_path=self.audit_path,
            system_flag=self.sys_flag,
            cmdline_path=self.cmdline,
            cmd_runner=self._no_dbus_runner,
        )
        syncer = HarmonyVaultSync(
            pass_dir=self.pass_dir,
            gnupghome=self.host_gpg,
            chrome_config_dir=self.chrome_dir,
            state_dir=self.state_dir,
            config_dir=self.cfg_dir,
            audit_path=self.audit_path,
            vault_chain=vc,
            system_flag=self.sys_flag,
            cmdline_path=self.cmdline,
            cmd_runner=self._no_dbus_runner,
        )
        return syncer, vc

    def test_path_sanitization_bounds_and_safety(self) -> None:
        self.assertEqual(sanitize_vault_entry_relpath("https://hp.com/login", ""), "vault/hp.com/default.gpg")
        self.assertEqual(
            sanitize_vault_entry_relpath("login.hp.com", "jonathan@hp.com"),
            "vault/login.hp.com/jonathan@hp.com.gpg",
        )
        unsafe = sanitize_vault_entry_relpath("example.com", "../../etc/passwd\nfoo bar")
        self.assertTrue(unsafe.startswith("vault/example.com/"))
        self.assertNotIn("..", unsafe)
        self.assertNotIn(" ", unsafe)
        self.assertEqual(len(unsafe.split("/")), 3)

        long_rel = sanitize_vault_entry_relpath("sub." * 30 + "hp.com", "u" * 300)
        self.assertLess(len(long_rel), 180)

    def test_sync_repeat_idempotency_totp_preservation_and_phone_enrollment(self) -> None:
        syncer, vc = self._make_sync()

        # 1. Initial sync from synthetic Chrome v11 Login Data
        first = syncer.sync_chrome_to_pass(vault_chain=vc)
        self.assertTrue(first["ok"])
        self.assertEqual(first["totalChromeCredentials"], 3)
        self.assertEqual(first["writtenCount"], 3)
        self.assertEqual(first["unchangedCount"], 0)
        self.assertEqual(first["skippedCount"], 0)
        self.assertEqual(first["recipientCount"], 1)
        self.assertEqual(first["secretBytes"], 0)
        self.assertNotIn(self.pw_hp_v1, json.dumps(first))

        # Manifest & HMAC key must be 0600 and contain zero plaintext secrets
        self.assertEqual(os.stat(syncer.manifest_path).st_mode & 0o777, 0o600)
        self.assertEqual(os.stat(syncer.hmac_key_path).st_mode & 0o777, 0o600)
        manifest_raw = syncer.manifest_path.read_text(encoding="utf-8")
        self.assertNotIn(self.pw_hp_v1, manifest_raw)
        self.assertNotIn(self.pw_gh_v1, manifest_raw)

        hp_gpg = self.pass_dir / "vault" / "login.hp.com" / "jonathan@hp.com.gpg"
        self.assertTrue(hp_gpg.is_file())

        # Verify explicit recipient key ID (never hidden 0000000000000000) for OpenPGP.js compatibility
        packets = subprocess.run(
            ["gpg", "--homedir", str(self.host_gpg), "--batch", "--list-packets", str(hp_gpg)],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        pkt_text = packets.stdout + "\n" + packets.stderr
        self.assertIn("pubkey enc packet", pkt_text)
        self.assertNotIn("0000000000000000", pkt_text)

        dec_hp = subprocess.run(
            ["gpg", "--homedir", str(self.host_gpg), "--batch", "--quiet", "--decrypt", str(hp_gpg)],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        ).stdout
        self.assertEqual(
            dec_hp.splitlines(),
            [
                self.pw_hp_v1,
                "username: jonathan@hp.com",
                "url: https://login.hp.com/auth",
            ],
        )

        # 2. Repeat sync with unchanged DB -> 0 re-encryptions, 3 unchanged
        second = syncer.sync_chrome_to_pass(vault_chain=vc)
        self.assertEqual(second["writtenCount"], 0)
        self.assertEqual(second["unchangedCount"], 3)

        # 3. Inject an enrolled TOTP otpauth:// line into login.hp.com entry, then rotate Chrome password
        totp_uri = "otpauth://totp/HP:jonathan@hp.com?secret=JBSWY3DPEHPK3PXP&issuer=HP"
        enriched_plain = (dec_hp + totp_uri + "\n").encode("utf-8")
        reenc = subprocess.run(
            [
                "gpg",
                "--homedir",
                str(self.host_gpg),
                "--batch",
                "--yes",
                "--trust-model",
                "always",
                "--no-throw-keyids",
                "--rfc4880",
                "--recipient",
                self.host_fpr,
                "--encrypt",
            ],
            input=enriched_plain,
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        ).stdout
        hp_gpg.write_bytes(reenc)

        pw_hp_v2 = "HpRotatedLoginSecret!Omega9"
        _create_chrome_login_db(
            self.login_db,
            [
                ("https://login.hp.com/auth", "jonathan@hp.com", pw_hp_v2, 300),
                ("https://github.com/login", "jonathanwilner", self.pw_gh_v1, 100),
                ("https://internal.hp.com/", "", "DefaultUserSecret!Gamma3", 50),
            ],
        )
        third = syncer.sync_chrome_to_pass(vault_chain=vc)
        self.assertEqual(third["writtenCount"], 1)
        self.assertEqual(third["unchangedCount"], 2)

        dec_hp_after = subprocess.run(
            ["gpg", "--homedir", str(self.host_gpg), "--batch", "--quiet", "--decrypt", str(hp_gpg)],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        ).stdout
        self.assertEqual(dec_hp_after.splitlines()[0], pw_hp_v2)
        self.assertIn(totp_uri, dec_hp_after.splitlines())

        # 4. Private key armor MUST be rejected during recipient enrollment
        with self.assertRaises(ValueError):
            syncer.enroll_harmony_recipient("bad-private", self.phone_sec)
        # Mixed public + secret key block must also be rejected via --with-colons sec/ssb check
        with self.assertRaises(ValueError):
            syncer.enroll_harmony_recipient("bad-mixed", self.phone_pub + "\n" + self.phone_sec)

        st_before = syncer.status()
        self.assertFalse(st_before["harmonyPhoneEnrolled"])
        self.assertEqual(st_before["vaultEntryCount"], 3)

        # 5. Enroll HarmonyOS phone public key and re-encrypt existing vault entries
        enrolled = syncer.enroll_harmony_recipient("harmony-mate70", self.phone_pub, reencrypt_existing=True)
        self.assertTrue(enrolled["ok"])
        self.assertEqual(enrolled["fingerprint"], self.phone_fpr)
        self.assertEqual(enrolled["recipientCount"], 2)
        self.assertEqual(enrolled["reencryptedCount"], 3)
        self.assertEqual(read_gpg_id_fingerprints(self.pass_dir), [self.host_fpr, self.phone_fpr])

        # Isolated HarmonyOS phone GPG keyring can now decrypt every synced vault entry!
        phone_dec = subprocess.run(
            ["gpg", "--homedir", str(self.phone_gpg), "--batch", "--quiet", "--decrypt", str(hp_gpg)],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        ).stdout
        self.assertEqual(phone_dec.splitlines()[0], pw_hp_v2)
        self.assertIn(totp_uri, phone_dec.splitlines())

        # fido2/ directory was never altered
        self.assertEqual(
            (self.pass_dir / "fido2" / "hp.com" / "deadbeef.gpg").read_bytes(),
            b"UNTOUCHED_FIDO2_CRED",
        )

        # Repeat sync right after phone enrollment also sees 0 writes!
        fourth = syncer.sync_chrome_to_pass(vault_chain=vc)
        self.assertEqual(fourth["writtenCount"], 0)
        self.assertEqual(fourth["unchangedCount"], 3)

        st_after = syncer.status()
        self.assertTrue(st_after["harmonyPhoneEnrolled"])
        self.assertEqual(st_after["fingerprintCount"], 2)
        self.assertFalse(st_after["huaweiCloudWebApi"]["available"])

    def test_iter_decrypted_chrome_credentials_protocol_and_git_push(self) -> None:
        # Initialize bare origin git repo on `main` and clone/link pass_dir
        bare_remote = self.root / "remote.git"
        subprocess.run(
            ["git", "init", "--bare", "--initial-branch=main", str(bare_remote)],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        subprocess.run(
            ["git", "-C", str(self.pass_dir), "init", "--initial-branch=main"],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        subprocess.run(
            ["git", "-C", str(self.pass_dir), "config", "user.name", "Test Bot"],
            check=True,
        )
        subprocess.run(
            ["git", "-C", str(self.pass_dir), "config", "user.email", "bot@example.invalid"],
            check=True,
        )
        subprocess.run(
            ["git", "-C", str(self.pass_dir), "remote", "add", "origin", str(bare_remote)],
            check=True,
        )
        subprocess.run(
            ["git", "-C", str(self.pass_dir), "add", ".gpg-id", "recipients"],
            check=True,
        )
        subprocess.run(
            ["git", "-C", str(self.pass_dir), "-c", "commit.gpgsign=false", "commit", "-m", "init"],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        subprocess.run(
            ["git", "-C", str(self.pass_dir), "push", "-u", "origin", "main"],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

        class _StubVaultChain:
            def iter_decrypted_chrome_credentials(self):
                yield {
                    "domain": "portal.hp.com",
                    "username": "jonathan",
                    "password": "ProtocolPassword!42",
                    "originUrl": "https://portal.hp.com/sso",
                    "dateLastUsed": 999,
                }

        syncer, _vc = self._make_sync()
        res = syncer.sync_chrome_to_pass(vault_chain=_StubVaultChain(), git_push=True)
        self.assertTrue(res["ok"])
        self.assertEqual(res["writtenCount"], 1)
        self.assertTrue(res["gitCommitted"])
        self.assertTrue(res["gitPushed"])

        # Verify fido2/deadbeef.gpg was NEVER staged or committed to origin/main
        remote_tree = subprocess.run(
            ["git", "--git-dir", str(bare_remote), "ls-tree", "-r", "--name-only", "main"],
            check=True,
            stdout=subprocess.PIPE,
            text=True,
        ).stdout.splitlines()
        self.assertIn("vault/portal.hp.com/jonathan.gpg", remote_tree)
        self.assertNotIn("fido2/hp.com/deadbeef.gpg", remote_tree)


if __name__ == "__main__":
    unittest.main()
