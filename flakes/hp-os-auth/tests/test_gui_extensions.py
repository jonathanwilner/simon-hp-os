"""Unit tests for HarmonyOS 7 Immersive Light Sense GUI extensions, CSRF API endpoints, and CLI wiring."""

from __future__ import annotations

import io
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import threading
import unittest
from unittest import mock
import urllib.error
import urllib.request

_SRC = str(Path(__file__).resolve().parents[1] / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import hpos_auth.cli as hpos_cli
from hpos_auth_gui.server import (
    CSRF_HEADER_NAME,
    HposAuthRequestHandler,
    STATIC_DIR,
    _FORBIDDEN_SECRET_KEYS,
    create_server,
    load_backend,
    sanitize_no_secrets,
)

SAMPLE_BASE32_SECRET = "JBSWY3DPEHPK3PXP"
SAMPLE_OTPAUTH_URI = (
    f"otpauth://totp/GitHub:jonathan@teamwilner.com"
    f"?secret={SAMPLE_BASE32_SECRET}&issuer=GitHub&digits=6&period=30"
)
SAMPLE_PGP_ARMOR = """-----BEGIN PGP PUBLIC KEY BLOCK-----

mDMEZ0000BYJKwYBBAHaRw8BAQdA1234567890abcdef1234567890abcdef1234
tCVwdXJhLWhhcmltb255IDxqb25hdGhhbkB0ZWFtd2lsbmVyLmNvbT6IlgQTFggA
-----END PGP PUBLIC KEY BLOCK-----
"""


def _collect_all_keys(obj: object) -> set[str]:
    keys: set[str] = set()
    if isinstance(obj, dict):
        for k, v in obj.items():
            keys.add(str(k).strip().lower())
            keys.update(_collect_all_keys(v))
    elif isinstance(obj, list):
        for item in obj:
            keys.update(_collect_all_keys(item))
    return keys


class GuiExtensionsAndCliTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.cfg_dir = self.root / "hpos-config"
        self.state_dir = self.root / "hpos-state"
        self.passless_data = self.root / "share-passless"
        self.passless_cfg = self.root / "passless-config.toml"
        self._env_patch = mock.patch.dict(
            os.environ,
            {
                "HPOS_AUTH_CONFIG_DIR": str(self.cfg_dir),
                "HPOS_AUTH_STATE_DIR": str(self.state_dir),
                "HPOS_AUTH_SKIP_SYSTEMCTL": "1",
                "PASSLESS_DATA_DIR": str(self.passless_data),
                "PASSLESS_CONFIG_FILE": str(self.passless_cfg),
                "PASSWORD_STORE_DIR": str(self.root / "passless-store"),
            },
        )
        self._env_patch.start()

    def tearDown(self) -> None:
        self._env_patch.stop()
        self._tmp.cleanup()

    def _http_get_json(self, url: str) -> dict:
        with urllib.request.urlopen(url, timeout=3.0) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def _http_post_json(
        self,
        url: str,
        payload: dict,
        *,
        csrf_token: str | None = None,
    ) -> tuple[int, dict]:
        headers = {"Content-Type": "application/json"}
        if csrf_token is not None:
            headers[CSRF_HEADER_NAME] = csrf_token
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=3.0) as resp:
                return (resp.status, json.loads(resp.read().decode("utf-8")))
        except urllib.error.HTTPError as err:
            try:
                body = json.loads(err.read().decode("utf-8"))
            finally:
                err.close()
            return (err.code, body)

    def _run_suite_against_server(self, srv: object) -> None:
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        try:
            # 1. GET /api/state includes totp, harmonyVault, passwordRotate with zero forbidden secret keys
            state = self._http_get_json(f"{srv.base_url}/api/state")
            self.assertTrue(state["ok"])
            self.assertIn("totp", state)
            self.assertIn("status", state["totp"])
            self.assertIn("entries", state["totp"])
            self.assertIn("harmonyVault", state)
            self.assertIn("passwordRotate", state)
            self.assertEqual(_collect_all_keys(state) & set(_FORBIDDEN_SECRET_KEYS), set())
            self.assertNotIn("totpcode", _collect_all_keys(state))

            # 2. CSRF rejection on all new POST routes when X-HPOS-CSRF is missing
            for route in (
                "/api/totp/add",
                "/api/totp/code",
                "/api/totp/remove",
                "/api/vault/sync",
                "/api/harmony-vault/enroll-recipient",
                "/api/password-rotate",
            ):
                code403, body403 = self._http_post_json(f"{srv.base_url}{route}", {})
                self.assertEqual(code403, 403, f"Expected 403 without CSRF on {route}")
                self.assertEqual(body403["error"], "csrf_forbidden")

            # 3. POST /api/totp/add, /api/totp/code, /api/totp/remove
            status_add, add_resp = self._http_post_json(
                f"{srv.base_url}/api/totp/add",
                {
                    "domain": "github.com",
                    "account": "jonathan@teamwilner.com",
                    "secretOrUri": SAMPLE_OTPAUTH_URI,
                },
                csrf_token=srv.csrf_token,
            )
            self.assertEqual(status_add, 200)
            self.assertTrue(add_resp["ok"])
            self.assertEqual(len(add_resp["totp"]["entries"]), 1)
            add_serialized = json.dumps(add_resp)
            self.assertNotIn(SAMPLE_BASE32_SECRET, add_serialized)
            self.assertNotIn("otpauth://", add_serialized)
            self.assertNotIn("totpCode", add_serialized)
            self.assertEqual(_collect_all_keys(add_resp) & set(_FORBIDDEN_SECRET_KEYS), set())

            # State after add still never exposes Base32 seed, otpauth URI, or totpCode
            state_after_add = self._http_get_json(f"{srv.base_url}/api/state")
            state_serialized = json.dumps(state_after_add)
            self.assertNotIn(SAMPLE_BASE32_SECRET, state_serialized)
            self.assertNotIn("otpauth://", state_serialized)
            self.assertNotIn("totpCode", state_serialized)

            # POST /api/totp/code returns ephemeral 6-digit totpCode while scrubbing any seed/URI
            status_code, code_resp = self._http_post_json(
                f"{srv.base_url}/api/totp/code",
                {"domain": "github.com", "account": "jonathan@teamwilner.com"},
                csrf_token=srv.csrf_token,
            )
            self.assertEqual(status_code, 200)
            self.assertTrue(code_resp["ok"])
            cr = code_resp["codeResult"]
            self.assertRegex(str(cr["totpCode"]), r"^\d{6}$")
            self.assertGreaterEqual(int(cr["remainingSeconds"]), 1)
            self.assertLessEqual(int(cr["remainingSeconds"]), 30)
            code_serialized = json.dumps(code_resp)
            self.assertNotIn(SAMPLE_BASE32_SECRET, code_serialized)
            self.assertNotIn("otpauth://", code_serialized)
            # Audit entries must NOT contain the 6-digit totpCode
            self.assertNotIn("totpCode", json.dumps(code_resp["audit"]))

            # POST /api/totp/remove
            status_rm, rm_resp = self._http_post_json(
                f"{srv.base_url}/api/totp/remove",
                {"domain": "github.com", "account": "jonathan@teamwilner.com"},
                csrf_token=srv.csrf_token,
            )
            self.assertEqual(status_rm, 200)
            self.assertTrue(rm_resp["ok"])
            self.assertEqual(len(rm_resp["totp"]["entries"]), 0)

            # 4. POST /api/vault/sync and POST /api/harmony-vault/enroll-recipient
            status_sync, sync_resp = self._http_post_json(
                f"{srv.base_url}/api/vault/sync",
                {"gitPush": False, "limit": 25},
                csrf_token=srv.csrf_token,
            )
            self.assertEqual(status_sync, 200)
            self.assertTrue(sync_resp["ok"])
            self.assertIn("syncResult", sync_resp)
            self.assertIn("vault", sync_resp)
            self.assertIn("harmonyVault", sync_resp)
            web_api_info = sync_resp["harmonyVault"]["huaweiCloudWebApi"]
            if isinstance(web_api_info, dict):
                self.assertFalse(web_api_info["available"])
            else:
                self.assertFalse(web_api_info)

            status_enr, enr_resp = self._http_post_json(
                f"{srv.base_url}/api/harmony-vault/enroll-recipient",
                {
                    "name": "pura-harmony",
                    "publicKeyArmor": SAMPLE_PGP_ARMOR,
                    "gitPush": False,
                },
                csrf_token=srv.csrf_token,
            )
            self.assertEqual(status_enr, 200)
            self.assertTrue(enr_resp["ok"])
            self.assertTrue(enr_resp["harmonyVault"]["harmonyPhoneEnrolled"])
            self.assertIn("pura-harmony", enr_resp["harmonyVault"]["recipients"])

            # 5. POST /api/password-rotate: 400 on mismatch / <8 chars, 200 on valid rotation + buffer wipe
            captured_buffers: list[bytearray] = []
            orig_read = HposAuthRequestHandler._read_json_body

            def tracking_read_json_body(handler_self: HposAuthRequestHandler) -> tuple[dict, bytearray]:
                parsed, buf = orig_read(handler_self)
                captured_buffers.append(buf)
                return (parsed, buf)

            with mock.patch.object(HposAuthRequestHandler, "_read_json_body", tracking_read_json_body):
                # Mismatched confirmation -> HTTP 400 + wiped buffer
                st_mismatch, mismatch_resp = self._http_post_json(
                    f"{srv.base_url}/api/password-rotate",
                    {
                        "currentPassword": "OldPassword!123",
                        "newPassword": "NewPassword!456",
                        "confirmPassword": "DifferentPassword!789",
                    },
                    csrf_token=srv.csrf_token,
                )
                self.assertEqual(st_mismatch, 400)
                self.assertFalse(mismatch_resp["ok"])
                self.assertGreater(len(captured_buffers[-1]), 0)
                self.assertTrue(all(b == 0 for b in captured_buffers[-1]))

                # Short password (<8 chars) -> HTTP 400 + wiped buffer
                st_short, _ = self._http_post_json(
                    f"{srv.base_url}/api/password-rotate",
                    {
                        "currentPassword": "OldPassword!123",
                        "newPassword": "short",
                        "confirmPassword": "short",
                    },
                    csrf_token=srv.csrf_token,
                )
                self.assertEqual(st_short, 400)
                self.assertTrue(all(b == 0 for b in captured_buffers[-1]))

                # Valid password rotation -> HTTP 200 + wiped buffer + zero secret leakage
                st_rot, rot_resp = self._http_post_json(
                    f"{srv.base_url}/api/password-rotate",
                    {
                        "currentPassword": "OldPassword!123",
                        "newPassword": "NewPassword!456",
                        "confirmPassword": "NewPassword!456",
                        "updateAgenix": True,
                        "updateTpm": True,
                        "verifyCurrent": True,
                    },
                    csrf_token=srv.csrf_token,
                )
                self.assertEqual(st_rot, 200)
                self.assertTrue(rot_resp["ok"])
                self.assertIn("rotation", rot_resp)
                self.assertIn("tpmWallet", rot_resp)
                self.assertIn("passwordRotate", rot_resp)
                self.assertGreater(len(captured_buffers[-1]), 0)
                self.assertTrue(all(b == 0 for b in captured_buffers[-1]))
                rot_serialized = json.dumps(rot_resp)
                self.assertNotIn("OldPassword!123", rot_serialized)
                self.assertNotIn("NewPassword!456", rot_serialized)
                self.assertEqual(_collect_all_keys(rot_resp) & set(_FORBIDDEN_SECRET_KEYS), set())
        finally:
            srv.shutdown()
            srv.server_close()

    def test_fallback_backend_full_api_lifecycle_and_secret_scrubbing(self) -> None:
        srv = create_server(
            host="127.0.0.1",
            port=0,
            state_dir=self.state_dir,
            force_fallback=True,
            quiet=True,
        )
        self._run_suite_against_server(srv)

    def test_real_backend_with_mocked_sibling_modules_contracts(self) -> None:
        """Verify RealHposAuthBackend integrates cleanly with Lane 1 & Lane 2 module contracts."""

        class FakeTotpManager:
            def __init__(self) -> None:
                self._items: list[dict] = []

            def status(self) -> dict:
                return {
                    "ok": True,
                    "available": True,
                    "passDir": str(self.passDir),
                    "entryCount": len(self._items),
                    "domains": [i["domain"] for i in self._items],
                    "totp_secret": "MUST_BE_SCRUBBED",
                }

            @property
            def passDir(self) -> Path:
                return Path("/tmp/passless-store")

            def list_entries(self) -> list[dict]:
                return [
                    {
                        "domain": i["domain"],
                        "account": i["account"],
                        "entryPath": f"totp/{i['domain']}",
                        "source": "pass-otp",
                        "handle": f"otp://hpos/pass-otp/{i['domain']}/abcd1234",
                        "otpauth_uri": "otpauth://totp/MUST_BE_SCRUBBED",
                        "seed": SAMPLE_BASE32_SECRET,
                    }
                    for i in self._items
                ]

            def add_entry(self, domain: str, secret_or_uri: str, *, account: str = "", issuer: str = "", **_kw: object) -> dict:
                self._items = [i for i in self._items if not (i["domain"] == domain and i["account"] == account)]
                self._items.append({"domain": domain, "account": account, "issuer": issuer})
                return {
                    "ok": True,
                    "domain": domain,
                    "account": account,
                    "handle": f"otp://hpos/pass-otp/{domain}/abcd1234",
                    "base32_secret": secret_or_uri,
                }

            def remove_entry(self, domain: str, account: str | None = None) -> dict:
                before = len(self._items)
                self._items = [i for i in self._items if i["domain"] != domain]
                return {"ok": True, "domain": domain, "removed": len(self._items) < before}

            def generate_code(self, domain: str, account: str | None = None) -> dict:
                return {
                    "ok": True,
                    "found": True,
                    "domain": domain,
                    "account": account or "",
                    "issuer": "GitHub",
                    "totpCode": "654321",
                    "digits": 6,
                    "period": 30,
                    "remainingSeconds": 24,
                    "handle": f"otp://hpos/pass-otp/{domain}/abcd1234",
                    "seed": SAMPLE_BASE32_SECRET,
                    "otpauth": SAMPLE_OTPAUTH_URI,
                }

        class FakeHarmonySync:
            def __init__(self) -> None:
                self.recipients = ["armstrong", "slazenger", "goran", "krickstein"]
                self.phone = False

            def status(self) -> dict:
                return {
                    "ok": True,
                    "passDir": "/tmp/passless-store",
                    "storeInitialized": True,
                    "gitRepo": True,
                    "gitRemote": "git@github.com:jonathanwilner/passless-store.git",
                    "gitDirty": False,
                    "recipients": list(self.recipients),
                    "fingerprintCount": len(self.recipients),
                    "harmonyPhoneEnrolled": self.phone,
                    "vaultEntryCount": 12,
                    "totpEntryCount": 1,
                    "fido2EntryCount": 4,
                    "lastSyncAt": "2026-12-21T18:00:00Z",
                    "lastWrittenCount": 12,
                    "harmonyCompanionApp": "com.thewilners.passless",
                    "huaweiCloudWebApi": False,
                }

            def sync_chrome_to_pass(self, *, limit: int | None = None, git_push: bool = False, dry_run: bool = False) -> dict:
                return {
                    "ok": True,
                    "totalChromeCredentials": 18,
                    "writtenCount": limit or 18,
                    "unchangedCount": 0,
                    "recipientCount": len(self.recipients),
                    "gitCommitted": not dry_run,
                    "gitPushed": bool(git_push and not dry_run),
                }

            def enroll_harmony_recipient(self, name: str, armored_public_key: str, *, reencrypt_existing: bool = True, git_push: bool = False) -> dict:
                if name not in self.recipients:
                    self.recipients.append(name)
                self.phone = True
                return {"ok": True, "name": name, "enrolled": True, "reencrypted": reencrypt_existing, "gitPushed": git_push}

        class FakePasswordRotator:
            def status(self) -> dict:
                return {
                    "ok": True,
                    "host": "armstrong",
                    "user": "jonathan",
                    "tpmEnrolled": True,
                    "saltPresent": True,
                    "nixRepoDir": "/home/jonathan/src/nixos-amd",
                    "secretsNixPresent": True,
                    "osHashSecretPath": "secrets/jonathan-password-hash.age",
                    "walletSecretPath": "secrets/armstrong-kwallet-password.age",
                    "osHashSecretExists": True,
                    "walletSecretExists": True,
                    "tools": {"mkpasswd": True, "agenix": True},
                    "activationCommand": "nom-tmux deploy-armstrong -- sudo armstrong-deploy-root switch",
                    "ossStack": ["userborn", "agenix", "mkpasswd", "TPM 2.0 Owner"],
                }

            def rotate(self, current_password: str, new_password: str, *, confirm_password: str | None = None, **_kw: object) -> dict:
                if confirm_password is not None and new_password != confirm_password:
                    raise ValueError("Confirmation mismatch")
                return {
                    "ok": True,
                    "user": "jonathan",
                    "password_hash": "$y$j9T$MUST_BE_SCRUBBED",
                    "shadow_hash": "$y$j9T$MUST_BE_SCRUBBED",
                    "current_password": current_password,
                    "new_password": new_password,
                    "steps": [{"step": "agenix", "ok": True}],
                    "activationCommand": "nom-tmux deploy-armstrong -- sudo armstrong-deploy-root switch",
                }

        fake_totp = FakeTotpManager()
        fake_hv = FakeHarmonySync()
        fake_rot = FakePasswordRotator()

        backend, kind = load_backend(
            state_dir=self.state_dir,
            skip_systemctl=True,
            totp_factory=lambda: fake_totp,
            harmony_sync_factory=lambda: fake_hv,
            password_rotate_factory=lambda: fake_rot,
        )
        self.assertEqual(kind, "hpos_auth")
        srv = create_server(host="127.0.0.1", port=0, backend=backend, quiet=True)
        self._run_suite_against_server(srv)

    def test_real_unmocked_sibling_modules_collect_state_and_cli_status(self) -> None:
        """Verify live unmocked integration with hpos_auth.{totp,harmony_sync,password_rotate}."""
        backend, kind = load_backend(state_dir=self.state_dir, skip_systemctl=True)
        self.assertEqual(kind, "hpos_auth")
        srv = create_server(host="127.0.0.1", port=0, backend=backend, quiet=True)
        state = srv.collect_state()
        srv.server_close()
        self.assertTrue(state["ok"])
        self.assertIn("totp", state)
        self.assertIn("harmonyVault", state)
        self.assertIn("passwordRotate", state)
        self.assertEqual(_collect_all_keys(state) & set(_FORBIDDEN_SECRET_KEYS), set())
        self.assertNotIn("totpcode", _collect_all_keys(state))

        full_cli = hpos_cli.collect_full_status()
        self.assertTrue(full_cli["ok"])
        self.assertIn("totp", full_cli)
        self.assertIn("harmonyVault", full_cli)
        self.assertIn("passwordRotate", full_cli)

    def test_sanitize_no_secrets_blocks_all_new_forbidden_keys_but_allows_totp_code(self) -> None:
        dirty = {
            "totpCode": "123456",
            "totp_secret": "SECRET",
            "otpauth": "otpauth://totp/x",
            "otpauth_uri": "otpauth://totp/x",
            "seed": "JBSW",
            "base32_secret": "JBSW",
            "current_password": "pw1",
            "new_password": "pw2",
            "confirm_password": "pw2",
            "currentPassword": "pw1",
            "newPassword": "pw2",
            "confirmPassword": "pw2",
            "password_hash": "$y$hash",
            "shadow_hash": "$y$hash",
        }
        cleaned = sanitize_no_secrets(dirty)
        self.assertEqual(cleaned, {"totpCode": "123456"})

    def test_static_harmonyos7_light_dark_theme_surfaces_and_zero_apple_windows_chrome(self) -> None:
        index_html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
        style_css = (STATIC_DIR / "style.css").read_text(encoding="utf-8")
        app_js = (STATIC_DIR / "app.js").read_text(encoding="utf-8")

        # 1. All 3 new Wayland surface pills exist in index.html
        self.assertIn("wl://surf-harmony-sync · seat0", index_html)
        self.assertIn("wl://surf-totp · seat0", index_html)
        self.assertIn("wl://surf-pw-rotate · seat0", index_html)
        self.assertIn('id="theme-toggle-btn"', index_html)
        self.assertIn("com.thewilners.passless", index_html)
        self.assertIn("Huawei Cloud Web exposes no third-party Password Vault API.", index_html)
        self.assertIn("userborn · agenix · mkpasswd · TPM 2.0 Owner", index_html)

        # 2. HarmonyOS 7 Light & Dark Mode tokens in style.css + ?theme=light|dark in app.js
        self.assertIn(':root[data-theme="light"]', style_css)
        self.assertIn("@media (prefers-color-scheme: light)", style_css)
        self.assertIn(':root:not([data-theme="dark"])', style_css)
        self.assertIn("#EEF1F6", style_css)
        self.assertIn("#0A59F7", style_css)
        self.assertIn("#182431", style_css)
        self.assertIn("#536070", style_css)
        self.assertIn("backdrop-filter: blur(26px) saturate(1.45)", style_css)
        self.assertIn("tabular-nums", style_css)

        self.assertIn('params.get("theme")', app_js)
        self.assertIn("LIGHT · 浅色", app_js)
        self.assertIn("DARK · 深色", app_js)

        # 3. Zero Apple traffic-light (● ● ●) or Windows (— □ ×) window chrome anywhere
        combined = "\n".join([index_html, style_css, app_js])
        self.assertNotIn("● ● ●", combined)
        self.assertNotIn("— □ ×", combined)
        self.assertIsNone(re.search(r"traffic[-_ ]?light", combined, re.IGNORECASE))

        # 4. Also verify live HTTP serving of /?token=...&theme=light injects CSRF meta tag cleanly
        srv = create_server(host="127.0.0.1", port=0, state_dir=self.state_dir, force_fallback=True, quiet=True)
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        try:
            light_url = f"{srv.app_url}&theme=light"
            with urllib.request.urlopen(light_url, timeout=3.0) as resp:
                served_html = resp.read().decode("utf-8")
            self.assertIn(f'content="{srv.csrf_token}"', served_html)
            self.assertIn("wl://surf-totp · seat0", served_html)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_cli_totp_harmony_vault_and_rotate_password_subcommands(self) -> None:
        # Route CLI managers through isolated FallbackHposAuthBackend adapters so unit tests never mutate host GPG/TPM/agenix files
        from hpos_auth_gui.server import FallbackHposAuthBackend

        isolated_backend = FallbackHposAuthBackend(state_dir=self.state_dir)
        totp_adapter = hpos_cli._FallbackTotpCliAdapter(isolated_backend)
        hv_adapter = hpos_cli._FallbackHarmonyCliAdapter(isolated_backend)

        with (
            mock.patch.object(hpos_cli, "_require_totp_manager", return_value=totp_adapter),
            mock.patch.object(hpos_cli, "_try_load_totp_manager", return_value=totp_adapter),
            mock.patch.object(hpos_cli, "_require_harmony_sync", return_value=hv_adapter),
            mock.patch.object(hpos_cli, "_try_load_harmony_sync", return_value=hv_adapter),
            mock.patch.object(
                hpos_cli,
                "_require_password_rotator",
                side_effect=lambda user=None: hpos_cli._FallbackRotateCliAdapter(isolated_backend, user=user),
            ),
            mock.patch.object(
                hpos_cli,
                "_try_load_password_rotator",
                side_effect=lambda user=None: hpos_cli._FallbackRotateCliAdapter(isolated_backend, user=user),
            ),
        ):
            # 1. TOTP add refuses positional secret args (never exposed in ps aux) and reads --secret-stdin
            with mock.patch("sys.stderr", new_callable=io.StringIO):
                with self.assertRaises(SystemExit):
                    hpos_cli.main_auth(["totp", "add", "--domain", "github.com", SAMPLE_BASE32_SECRET])

            out = io.StringIO()
            with mock.patch("sys.stdin", io.StringIO(SAMPLE_OTPAUTH_URI + "\n")), mock.patch("sys.stdout", out):
                rc = hpos_cli.main_auth(["totp", "add", "--domain", "github.com", "--secret-stdin"])
            self.assertEqual(rc, 0)
            add_json = json.loads(out.getvalue())
            self.assertTrue(add_json["ok"])
            self.assertNotIn(SAMPLE_BASE32_SECRET, out.getvalue())

            # totp list --json
            out = io.StringIO()
            with mock.patch("sys.stdout", out):
                rc = hpos_cli.main_auth(["totp", "list", "--json"])
            self.assertEqual(rc, 0)
            list_json = json.loads(out.getvalue())
            self.assertEqual(list_json["count"], 1)

            # totp lookup
            out = io.StringIO()
            with mock.patch("sys.stdout", out):
                rc = hpos_cli.main_auth(["totp", "lookup", "--domain", "github.com"])
            self.assertEqual(rc, 0)
            self.assertTrue(json.loads(out.getvalue())["found"])

            # totp code --json
            out = io.StringIO()
            with mock.patch("sys.stdout", out):
                rc = hpos_cli.main_auth(["totp", "code", "--domain", "github.com", "--json"])
            self.assertEqual(rc, 0)
            code_json = json.loads(out.getvalue())
            self.assertRegex(code_json["totpCode"], r"^\d{6}$")

            # totp remove
            out = io.StringIO()
            with mock.patch("sys.stdout", out):
                rc = hpos_cli.main_auth(["totp", "remove", "--domain", "github.com"])
            self.assertEqual(rc, 0)
            self.assertTrue(json.loads(out.getvalue())["removed"])

            # 2. sync-pass and harmony-vault {status,sync,enroll-recipient}
            out = io.StringIO()
            with mock.patch("sys.stdout", out):
                rc = hpos_cli.main_auth(["sync-pass", "--dry-run"])
            self.assertEqual(rc, 0)
            self.assertTrue(json.loads(out.getvalue())["ok"])

            pubkey_file = self.root / "pura-harmony.asc"
            pubkey_file.write_text(SAMPLE_PGP_ARMOR, encoding="utf-8")
            out = io.StringIO()
            with mock.patch("sys.stdout", out):
                rc = hpos_cli.main_auth(
                    [
                        "harmony-vault",
                        "enroll-recipient",
                        "--name",
                        "pura-harmony",
                        "--pubkey-file",
                        str(pubkey_file),
                    ]
                )
            self.assertEqual(rc, 0)
            self.assertTrue(json.loads(out.getvalue())["enrolled"])

            out = io.StringIO()
            with mock.patch("sys.stdout", out):
                rc = hpos_cli.main_auth(["harmony-vault", "status", "--json"])
            self.assertEqual(rc, 0)
            self.assertTrue(json.loads(out.getvalue())["harmonyPhoneEnrolled"])

            # 3. rotate-status and rotate-password --passwords-stdin
            out = io.StringIO()
            with mock.patch("sys.stdout", out):
                rc = hpos_cli.main_auth(["rotate-status", "--user", "jonathan"])
            self.assertEqual(rc, 0)
            self.assertEqual(json.loads(out.getvalue())["user"], "jonathan")

            out = io.StringIO()
            with mock.patch("sys.stdin", io.StringIO("CurrentPass!1\nNewRotatedPass!2\n")), mock.patch(
                "sys.stdout", out
            ):
                rc = hpos_cli.main_auth(["rotate-password", "--user", "jonathan", "--passwords-stdin"])
            self.assertEqual(rc, 0)
            rot_json = json.loads(out.getvalue())
            self.assertTrue(rot_json["ok"])
            self.assertNotIn("CurrentPass!1", out.getvalue())
            self.assertNotIn("NewRotatedPass!2", out.getvalue())

            # 4. status (--json and human-readable) includes totp, harmonyVault, and passwordRotate
            out = io.StringIO()
            with mock.patch("sys.stdout", out):
                rc = hpos_cli.main_auth(["status", "--json"])
            self.assertEqual(rc, 0)
            full_status = json.loads(out.getvalue())
            self.assertIn("totp", full_status)
            self.assertIn("harmonyVault", full_status)
            self.assertIn("passwordRotate", full_status)

            out_human = io.StringIO()
            with mock.patch("sys.stdout", out_human):
                rc = hpos_cli.main_auth(["status"])
            self.assertEqual(rc, 0)
            self.assertIn("TOTP (RFC 6238):", out_human.getvalue())
            self.assertIn("HarmonyOS Sync:", out_human.getvalue())
            self.assertIn("Password Rotate:", out_human.getvalue())


if __name__ == "__main__":
    unittest.main()
