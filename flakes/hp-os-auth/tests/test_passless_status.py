"""Unit tests for local `passless` FIDO2 credential inventory and GFW-proof enrollment helper."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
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

from hpos_auth.allowlist import ensure_default_allowlist
from hpos_auth.passless_status import (
    PASSLESS_ENROLLMENT_TARGETS,
    collect_passless_status,
    open_passless_enrollment_target,
    resolve_enrollment_browser_command,
    scan_passless_credential_dir,
)
from hpos_auth_gui.server import CSRF_HEADER_NAME, RealHposAuthBackend, create_server, load_backend


class PasslessStatusTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.cfg_dir = self.root / "hpos-config"
        self.state_dir = self.root / "hpos-state"
        self.passless_data = self.root / "share-passless"
        self.passless_cfg = self.root / "passless-config.toml"
        self.uhid = self.root / "uhid"
        self.hidraw_root = self.root / "sysfs-hidraw"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _write_hidraw_uevent(
        self,
        dev_name: str,
        *,
        hid_id: str,
        hid_name: str,
        hid_phys: str = "virtual-fido",
    ) -> None:
        uevent = self.hidraw_root / dev_name / "device" / "uevent"
        uevent.parent.mkdir(parents=True, exist_ok=True)
        uevent.write_text(
            f"DRIVER=hid-generic\nHID_ID={hid_id}\nHID_NAME={hid_name}\nHID_PHYS={hid_phys}\n",
            encoding="utf-8",
        )

    def test_pass_backend_inventory_zero_file_reads_and_key_rp_readiness(self) -> None:
        store_dir = self.passless_data / "password-store"
        fido2_dir = store_dir / "fido2"
        (store_dir / ".gpg-id").parent.mkdir(parents=True, exist_ok=True)
        (store_dir / ".gpg-id").write_text("HPOS-TEST-RECIPIENT\n", encoding="utf-8")

        self.passless_cfg.write_text(
            f'backend_type = "pass"\n\n[pass]\npath = "fido2"\nstore_path = "{store_dir}"\n',
            encoding="utf-8",
        )

        # Populate 4 pingone.com keys and 2 openai.com keys; 0 microsoft.com keys (cloud-only scenario)
        cred_files: list[Path] = []
        for idx in range(4):
            p = fido2_dir / "pingone.com" / f"2c5a8f44d725c94a9173e408648365a9{idx:02x}.gpg"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b"OPAQUE_GPG_CIPHERTEXT")
            os.chmod(p, 0o000)  # Prove inventory NEVER opens or reads credential files!
            cred_files.append(p)

        for idx in range(2):
            p = fido2_dir / "openai.com" / f"02135694bf4361e9e6570b7dba1b8f28{idx:02x}.gpg"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b"OPAQUE_GPG_CIPHERTEXT")
            os.chmod(p, 0o000)
            cred_files.append(p)

        # Invalid filenames and hidden directories must be ignored
        (fido2_dir / ".git").mkdir(parents=True, exist_ok=True)
        (fido2_dir / ".git" / "deadbeef.gpg").write_bytes(b"ignore")
        (fido2_dir / "pingone.com" / "not-hex.gpg").write_bytes(b"ignore")
        (fido2_dir / "pingone.com" / "abc.gpg").write_bytes(b"odd-length-hex")

        self.uhid.write_text("", encoding="utf-8")
        self._write_hidraw_uevent(
            "hidraw2",
            hid_id="0003:00001050:00000402",
            hid_name="YubiKey FIDO",
        )

        def active_systemctl(cmd: list[str], **_kw: object) -> subprocess.CompletedProcess[bytes]:
            self.assertEqual(cmd, ["systemctl", "--user", "is-active", "passless.service"])
            return subprocess.CompletedProcess(cmd, 0, b"active\n", b"")

        try:
            allowlist = ensure_default_allowlist(self.cfg_dir / "allowlist.json")
            st = collect_passless_status(
                config_path=self.passless_cfg,
                data_dir=self.passless_data,
                uhid_path=self.uhid,
                sysfs_hidraw_dir=self.hidraw_root,
                allowlist_data=allowlist,
                cmd_runner=active_systemctl,
            )

            self.assertTrue(st["serviceActive"])
            self.assertTrue(st["uhidPresent"])
            self.assertTrue(st["virtualKeyPresent"])
            self.assertEqual(st["virtualKeyUsbId"], "1050:0402")
            self.assertEqual(st["virtualKeyName"], "YubiKey FIDO")
            self.assertEqual(st["hidrawDevice"], "/dev/hidraw2")
            self.assertTrue(st["transportReady"])
            self.assertEqual(st["backendType"], "pass")
            self.assertTrue(st["storageHealthy"])
            self.assertEqual(st["totalCredentials"], 6)
            self.assertEqual(st["rpCount"], 2)
            self.assertEqual(st["rpCounts"], {"pingone.com": 4, "openai.com": 2})
            self.assertTrue(st["pingoneReady"])
            self.assertFalse(st["microsoftReady"])
            self.assertEqual(st["keyRps"]["pingone.com"]["credentialCount"], 4)
            self.assertEqual(st["keyRps"]["microsoft.com"]["credentialCount"], 0)
            self.assertTrue(st["keyRps"]["microsoft.com"]["allowlisted"])
            self.assertEqual(st["secretBytes"], 0)
        finally:
            for p in cred_files:
                os.chmod(p, 0o600)

    def test_tpm_and_local_backends_and_subdomain_matching(self) -> None:
        tpm_dir = self.passless_data / "tpm"
        (tpm_dir / "login.microsoft.com").mkdir(parents=True, exist_ok=True)
        (tpm_dir / "login.microsoft.com" / "aabbccddeeff0011.tpm").write_bytes(b"SEALED")

        self.passless_cfg.write_text(
            f'backend_type = "tpm"\n\n[tpm]\npath = "{tpm_dir}"\n',
            encoding="utf-8",
        )
        self.uhid.write_text("", encoding="utf-8")
        self._write_hidraw_uevent(
            "hidraw0",
            hid_id="0003:000015D9:00000A37",
            hid_name="Virtual FIDO2 Authenticator",
        )

        allowlist = ensure_default_allowlist(self.cfg_dir / "allowlist.json")
        st = collect_passless_status(
            config_path=self.passless_cfg,
            data_dir=self.passless_data,
            uhid_path=self.uhid,
            sysfs_hidraw_dir=self.hidraw_root,
            allowlist_data=allowlist,
            skip_systemctl=True,
        )
        self.assertEqual(st["backendType"], "tpm")
        self.assertEqual(st["virtualKeyUsbId"], "15d9:0a37")
        self.assertEqual(st["totalCredentials"], 1)
        self.assertTrue(st["microsoftReady"])
        self.assertEqual(st["keyRps"]["microsoft.com"]["credentialCount"], 1)

        # Also verify direct local `.bin` scanner
        local_dir = self.passless_data / "local"
        (local_dir / "google.com").mkdir(parents=True, exist_ok=True)
        (local_dir / "google.com" / "11223344.bin").write_bytes(b"LOCAL_BIN")
        self.assertEqual(scan_passless_credential_dir(local_dir, "bin"), {"google.com": 1})

    def test_enrollment_launcher_strictly_validates_targets_and_avoids_app_mode(self) -> None:
        fake_browser = self.root / "fake-chrome"
        fake_browser.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        os.chmod(fake_browser, 0o755)

        captured_cmds: list[list[str]] = []

        with mock.patch.dict(
            os.environ,
            {"HPOS_AUTH_BROWSER": str(fake_browser), "WAYLAND_DISPLAY": "wayland-1"},
        ):
            cmd = resolve_enrollment_browser_command(PASSLESS_ENROLLMENT_TARGETS["microsoft-work"]["url"])
            assert cmd is not None
            self.assertEqual(cmd[0], str(fake_browser))
            self.assertIn("--ozone-platform-hint=auto", cmd)
            self.assertFalse(any(arg.startswith("--app=") for arg in cmd))

            for target_id, expected_url in (
                ("microsoft-work", "https://mysignins.microsoft.com/security-info"),
                ("microsoft-personal", "https://account.live.com/proofs/manage"),
                ("google", "https://myaccount.google.com/signinoptions/passkeys"),
            ):
                res = open_passless_enrollment_target(
                    target_id,
                    opener=lambda argv: (captured_cmds.append(argv), 9001)[1],
                )
                self.assertTrue(res["ok"])
                self.assertTrue(res["launched"])
                self.assertEqual(res["url"], expected_url)
                self.assertEqual(captured_cmds[-1][-1], expected_url)

        for bad_target in ("", "evil", "https://evil.example/phish", "file:///etc/passwd"):
            with self.assertRaises(ValueError):
                open_passless_enrollment_target(bad_target, opener=lambda _cmd: 1)

    def test_gui_server_exposes_passless_state_card_and_csrf_enrollment_endpoint(self) -> None:
        launched: list[list[str]] = []
        with mock.patch.dict(
            os.environ,
            {
                "HPOS_AUTH_CONFIG_DIR": str(self.cfg_dir),
                "HPOS_AUTH_STATE_DIR": str(self.state_dir),
                "HPOS_AUTH_SKIP_SYSTEMCTL": "1",
                "PASSLESS_DATA_DIR": str(self.passless_data),
                "PASSLESS_CONFIG_FILE": str(self.passless_cfg),
            },
        ):
            backend, kind = load_backend(
                state_dir=self.state_dir,
                enrollment_opener=lambda cmd: (launched.append(cmd), 4242)[1],
                skip_systemctl=True,
            )
            self.assertEqual(kind, "hpos_auth")
            self.assertIsInstance(backend, RealHposAuthBackend)

            srv = create_server(host="127.0.0.1", port=0, backend=backend, quiet=True)
            thread = threading.Thread(target=srv.serve_forever, daemon=True)
            thread.start()
            try:
                # 1. Index HTML includes the Local FIDO2 Passkeys card and 3-step guidance
                with urllib.request.urlopen(srv.app_url, timeout=3.0) as resp:
                    html = resp.read().decode("utf-8")
                self.assertIn("LOCAL FIDO2 PASSKEYS · PASSLESS", html)
                self.assertIn("Use a different device", html)
                self.assertIn("Google Password Manager", html)
                self.assertIn('data-enroll-target="microsoft-work"', html)
                self.assertIn('data-enroll-target="microsoft-personal"', html)
                self.assertIn('data-enroll-target="google"', html)

                # 2. /api/state includes passless payload with 0 secret bytes
                with urllib.request.urlopen(f"{srv.base_url}/api/state", timeout=3.0) as resp:
                    state = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(state["ok"])
                self.assertIn("passless", state)
                self.assertEqual(state["passless"]["secretBytes"], 0)
                self.assertIn("microsoft.com", state["passless"]["keyRps"])
                self.assertIn("pingone.com", state["passless"]["keyRps"])

                # 3. POST /api/passless/enroll-open without CSRF header returns 403
                bad_csrf_req = urllib.request.Request(
                    f"{srv.base_url}/api/passless/enroll-open",
                    data=json.dumps({"targetId": "microsoft-work"}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx403:
                    urllib.request.urlopen(bad_csrf_req, timeout=3.0)
                self.assertEqual(ctx403.exception.code, 403)
                ctx403.exception.close()

                # 4. POST /api/passless/enroll-open with valid CSRF launches allowlisted target and audits
                good_req = urllib.request.Request(
                    f"{srv.base_url}/api/passless/enroll-open",
                    data=json.dumps({"targetId": "microsoft-work"}).encode("utf-8"),
                    headers={
                        "Content-Type": "application/json",
                        CSRF_HEADER_NAME: srv.csrf_token,
                    },
                    method="POST",
                )
                with urllib.request.urlopen(good_req, timeout=3.0) as resp:
                    enroll_payload = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(enroll_payload["ok"])
                self.assertTrue(enroll_payload["enrollment"]["launched"])
                self.assertEqual(
                    enroll_payload["enrollment"]["url"],
                    "https://mysignins.microsoft.com/security-info",
                )
                self.assertEqual(len(launched), 1)
                self.assertEqual(enroll_payload["audit"][0]["event"], "passless_enrollment_opened")

                # 5. POST /api/passless/enroll-open rejects unknown target with 400
                invalid_req = urllib.request.Request(
                    f"{srv.base_url}/api/passless/enroll-open",
                    data=json.dumps({"targetId": "https://attacker.invalid"}).encode("utf-8"),
                    headers={
                        "Content-Type": "application/json",
                        CSRF_HEADER_NAME: srv.csrf_token,
                    },
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx400:
                    urllib.request.urlopen(invalid_req, timeout=3.0)
                self.assertEqual(ctx400.exception.code, 400)
                ctx400.exception.close()
            finally:
                srv.shutdown()
                srv.server_close()


if __name__ == "__main__":
    unittest.main()
