"""Unit tests for HP-OS Auth allowlist store and scrubbed JSONL audit logger."""

from __future__ import annotations

import io
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest import mock

_SRC = str(Path(__file__).resolve().parents[1] / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

from hpos_auth.allowlist import (
    DEFAULT_RULES,
    append_audit_event,
    ensure_default_allowlist,
    evaluate_rp_allowlist,
    load_allowlist,
    normalize_domain,
    read_audit_events,
    remove_rule,
    save_allowlist,
    set_unattended_enabled,
    upsert_rule,
)
from hpos_auth.cli import main_auth


class AllowlistAndAuditTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.cfg_dir = self.root / "config"
        self.state_dir = self.root / "state"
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

    def test_thirteen_default_rules_seeded_with_mode_0600(self) -> None:
        self.assertEqual(len(DEFAULT_RULES), 13)
        allowlist_path = self.cfg_dir / "allowlist.json"
        self.assertFalse(allowlist_path.exists())

        data = ensure_default_allowlist(allowlist_path)
        self.assertTrue(allowlist_path.is_file())
        mode = stat.S_IMODE(allowlist_path.stat().st_mode)
        self.assertEqual(mode, 0o600)

        rules = data["rules"]
        self.assertEqual(len(rules), 13)
        by_group: dict[str, set[str]] = {"HP": set(), "Microsoft": set(), "Google": set()}
        for rule in rules:
            by_group[rule["group"]].add(rule["domain"])
            self.assertTrue(rule["includeSubdomains"])
            self.assertTrue(rule["enabled"])
            self.assertFalse(rule["allowRegistration"])

        self.assertEqual(
            by_group["HP"],
            {"hp.com", "hpe.com", "hpconsumertests.com", "pingone.com"},
        )
        self.assertEqual(
            by_group["Microsoft"],
            {
                "microsoft.com",
                "microsoftonline.com",
                "live.com",
                "office.com",
                "microsoft365.com",
                "sharepoint.com",
            },
        )
        self.assertEqual(by_group["Google"], {"google.com", "gmail.com", "youtube.com"})

    def test_ensure_default_allowlist_never_overwrites_user_edits(self) -> None:
        allowlist_path = self.cfg_dir / "allowlist.json"
        ensure_default_allowlist(allowlist_path)
        upsert_rule("internal.hp-lab.io", group="Custom", allow_registration=True, path=allowlist_path)
        remove_rule("youtube.com", path=allowlist_path)

        # Calling ensure_default_allowlist again must preserve user edits
        reloaded = ensure_default_allowlist(allowlist_path)
        domains = {r["domain"] for r in reloaded["rules"]}
        self.assertIn("internal.hp-lab.io", domains)
        self.assertNotIn("youtube.com", domains)
        self.assertEqual(len(domains), 13)

    def test_normalize_domain_valid_and_invalid_inputs(self) -> None:
        self.assertEqual(normalize_domain("  *.HP.com. "), ("hp.com", True))
        self.assertEqual(normalize_domain("https://login.microsoftonline.com."), ("login.microsoftonline.com", False))
        self.assertEqual(normalize_domain("localhost"), ("localhost", False))

        for invalid in ("", "   ", "hp.com/path", "hp.com:8443", "hp .com", "singlelabel", "*.bad..com", "-bad.com"):
            with self.subTest(invalid=invalid):
                with self.assertRaises(ValueError):
                    normalize_domain(invalid)

    def test_subdomain_matching_and_evilhp_rejection(self) -> None:
        allowlist_path = self.cfg_dir / "allowlist.json"
        ensure_default_allowlist(allowlist_path)

        for allowed_rp, expected_base, expected_group in (
            ("hp.com", "hp.com", "HP"),
            ("login.hp.com", "hp.com", "HP"),
            ("sso.auth.hpe.com", "hpe.com", "HP"),
            ("portal.hpconsumertests.com", "hpconsumertests.com", "HP"),
            ("auth.pingone.com", "pingone.com", "HP"),
            ("login.microsoftonline.com", "microsoftonline.com", "Microsoft"),
            ("my.sharepoint.com", "sharepoint.com", "Microsoft"),
            ("accounts.google.com", "google.com", "Google"),
            ("mail.gmail.com", "gmail.com", "Google"),
        ):
            with self.subTest(rp=allowed_rp):
                verdict = evaluate_rp_allowlist(allowed_rp, path=allowlist_path, check_escape=False)
                self.assertTrue(verdict["allowed"], verdict)
                self.assertEqual(verdict["matchedDomain"], expected_base)
                self.assertEqual(verdict["group"], expected_group)
                self.assertFalse(verdict["escaped"])

        for evil_rp in (
            "evilhp.com",
            "phish-microsoftonline.com",
            "fakegoogle.com",
            "hp.com.attacker.net",
            "*.hp.com",
            "not_a_valid_rp",
        ):
            with self.subTest(evil_rp=evil_rp):
                verdict = evaluate_rp_allowlist(evil_rp, path=allowlist_path, check_escape=False)
                self.assertFalse(verdict["allowed"], verdict)
                self.assertIsNone(verdict["matchedDomain"])

    def test_registration_guard_and_specific_subdomain_override(self) -> None:
        allowlist_path = self.cfg_dir / "allowlist.json"
        ensure_default_allowlist(allowlist_path)

        # Default rules forbid unattended registration
        reg_default = evaluate_rp_allowlist("login.hp.com", is_registration=True, path=allowlist_path, check_escape=False)
        self.assertFalse(reg_default["allowed"])
        self.assertEqual(reg_default["reason"], "registration_not_allowed")
        self.assertEqual(reg_default["matchedDomain"], "hp.com")

        # Specific subdomain rule allowing registration overrides parent rule
        upsert_rule("enroll.hp.com", group="HP", allow_registration=True, path=allowlist_path)
        reg_enroll = evaluate_rp_allowlist("enroll.hp.com", is_registration=True, path=allowlist_path, check_escape=False)
        self.assertTrue(reg_enroll["allowed"])
        self.assertEqual(reg_enroll["matchedDomain"], "enroll.hp.com")

        # Exact-only rule without subdomains
        upsert_rule("exact.example.org", include_subdomains=False, path=allowlist_path)
        self.assertTrue(evaluate_rp_allowlist("exact.example.org", path=allowlist_path, check_escape=False)["allowed"])
        self.assertFalse(evaluate_rp_allowlist("sub.exact.example.org", path=allowlist_path, check_escape=False)["allowed"])

        # Global unattended toggle
        set_unattended_enabled(False, path=allowlist_path)
        paused = evaluate_rp_allowlist("login.hp.com", path=allowlist_path, check_escape=False)
        self.assertFalse(paused["allowed"])
        self.assertEqual(paused["reason"], "unattended_disabled")
        set_unattended_enabled(True, path=allowlist_path)
        self.assertTrue(evaluate_rp_allowlist("login.hp.com", path=allowlist_path, check_escape=False)["allowed"])

    def test_atomic_save_load_and_audit_secret_scrubbing(self) -> None:
        allowlist_path = self.cfg_dir / "allowlist.json"
        saved = save_allowlist(
            {
                "version": 1,
                "rules": [
                    {"domain": "*.HP.COM.", "group": "HP", "enabled": True, "allowRegistration": False},
                ],
            },
            path=allowlist_path,
        )
        self.assertEqual(saved["rules"][0]["domain"], "hp.com")
        self.assertTrue(saved["rules"][0]["includeSubdomains"])
        loaded = load_allowlist(allowlist_path)
        self.assertEqual(len(loaded["rules"]), 1)

        audit_file = self.state_dir / "audit.jsonl"
        append_audit_event(
            "unit_test_secret_scrub",
            {
                "domain": "hp.com",
                "password": "SUPER_SECRET_PASSWORD_123",
                "secret": "RAW_VAULT_SECRET",
                "otp": "482910",
                "blob": b"raw-binary-blob",
                "key": "AES_KEY_HEX_VALUE",
                "nested": {
                    "Password": "NESTED_PASSWORD",
                    "safeField": "kept",
                },
            },
            audit_path=audit_file,
        )
        self.assertEqual(stat.S_IMODE(audit_file.stat().st_mode), 0o600)
        raw_disk_text = audit_file.read_text(encoding="utf-8")
        for forbidden_val in (
            "SUPER_SECRET_PASSWORD_123",
            "RAW_VAULT_SECRET",
            "482910",
            "AES_KEY_HEX_VALUE",
            "NESTED_PASSWORD",
        ):
            self.assertNotIn(forbidden_val, raw_disk_text)

        events = read_audit_events(limit=10, audit_path=audit_file)
        self.assertEqual(len(events), 1)
        details = events[0]["details"]
        self.assertEqual(details["domain"], "hp.com")
        self.assertEqual(details["nested"], {"safeField": "kept"})
        for scrubbed_key in ("password", "secret", "otp", "blob", "key"):
            self.assertNotIn(scrubbed_key, details)

    def test_cli_allowlist_subcommands(self) -> None:
        buf = io.StringIO()
        with mock.patch("sys.stdout", buf):
            rc = main_auth(["allowlist", "ensure-defaults"])
        self.assertEqual(rc, 0)

        buf = io.StringIO()
        with mock.patch("sys.stdout", buf):
            rc_ok = main_auth(["allowlist", "check", "login.hp.com"])
        self.assertEqual(rc_ok, 0)
        self.assertTrue(json.loads(buf.getvalue())["allowed"])

        buf = io.StringIO()
        with mock.patch("sys.stdout", buf):
            rc_deny = main_auth(["allowlist", "check", "evilhp.com"])
        self.assertEqual(rc_deny, 1)
        self.assertFalse(json.loads(buf.getvalue())["allowed"])


if __name__ == "__main__":
    unittest.main()
