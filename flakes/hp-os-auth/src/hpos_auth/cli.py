"""CLI entrypoints for `hp-os-auth` and `hp-os-auth-escape`."""

from __future__ import annotations

import argparse
import getpass
import json
import sys
from typing import Any

from .allowlist import (
    default_allowlist_path,
    default_audit_path,
    default_config_dir,
    default_state_dir,
    ensure_default_allowlist,
    evaluate_rp_allowlist,
    load_allowlist,
    read_audit_events,
    remove_rule,
    upsert_rule,
)
from .escape import is_escaped, set_escape_state
from .passless_status import collect_passless_status
from .tpm_wallet import TpmWalletManager
from .vault import VaultChain


def _emit_json(payload: Any) -> None:
    sys.stdout.write(json.dumps(payload, indent=2, sort_keys=False) + "\n")
    sys.stdout.flush()


def collect_full_status() -> dict[str, Any]:
    """Gather consolidated HP-OS Auth runtime, allowlist, passless, vault, TPM, and escape status."""
    escape_info = is_escaped()
    allowlist_data = load_allowlist()
    vault_status = VaultChain().status()
    tpm_status = TpmWalletManager().status()
    passless_info = collect_passless_status(
        allowlist_data=allowlist_data,
        escape_active=bool(escape_info.get("escaped")),
    )
    return {
        "ok": True,
        "configDir": str(default_config_dir()),
        "stateDir": str(default_state_dir()),
        "allowlistPath": str(default_allowlist_path()),
        "auditPath": str(default_audit_path()),
        "escape": escape_info,
        "allowlist": {
            "ruleCount": len(allowlist_data.get("rules", [])),
            "enabledCount": sum(1 for r in allowlist_data.get("rules", []) if r.get("enabled", True)),
            "updatedAt": allowlist_data.get("updatedAt"),
        },
        "passless": passless_info,
        "vault": vault_status,
        "tpmWallet": tpm_status,
    }


def _build_auth_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="hp-os-auth",
        description="HP-OS Auth Core Runtime CLI (VaultChain, TPM 2.0 Owner Sealer, RP Allowlist, Audit).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_status = sub.add_parser("status", help="Show overall HP-OS Auth status.")
    p_status.add_argument("--json", action="store_true", help="Emit machine-readable JSON.")

    p_allow = sub.add_parser("allowlist", help="Manage relying-party allowlist rules.")
    allow_sub = p_allow.add_subparsers(dest="allowlist_cmd", required=True)

    p_allow_list = allow_sub.add_parser("list", help="List allowlist rules.")
    p_allow_list.add_argument("--json", action="store_true", help="Emit JSON output.")

    allow_sub.add_parser("ensure-defaults", help="Create default allowlist.json (0600) if missing.")

    p_allow_add = allow_sub.add_parser("add", help="Add or update a domain allowlist rule.")
    p_allow_add.add_argument("domain", help="Domain or *.domain pattern.")
    p_allow_add.add_argument("--group", default="Custom", help="Logical rule group (default: Custom).")
    p_allow_add.add_argument(
        "--no-subdomains",
        action="store_true",
        help="Match only the exact domain rather than subdomains.",
    )
    p_allow_add.add_argument(
        "--allow-registration",
        action="store_true",
        help="Permit unattended passkey registration on this domain.",
    )

    p_allow_rm = allow_sub.add_parser("remove", help="Remove a domain from the allowlist.")
    p_allow_rm.add_argument("domain", help="Domain to remove.")

    p_allow_chk = allow_sub.add_parser("check", help="Check whether an RP ID is allowlisted.")
    p_allow_chk.add_argument("rp_id", help="WebAuthn relying-party ID.")
    p_allow_chk.add_argument(
        "--registration",
        action="store_true",
        help="Evaluate for passkey registration instead of assertion.",
    )

    p_lookup = sub.add_parser("lookup", help="Look up an opaque cred:// handle for a domain.")
    p_lookup.add_argument("--domain", required=True, help="Target domain (e.g. hp.com).")
    p_lookup.add_argument("--username", default=None, help="Optional username filter.")

    p_seal = sub.add_parser(
        "seal-wallet",
        help="Seal 56-byte KDE Wallet PBKDF2-SHA512 hash into TPM 2.0 Owner Hierarchy (No PCR 7).",
    )
    p_seal.add_argument(
        "--password-stdin",
        action="store_true",
        help="Read KDE Wallet password from stdin.",
    )

    p_unlock = sub.add_parser(
        "unlock-wallet",
        help="Silently unseal and auto-open ksecretd/kwalletd6 via D-Bus pamOpen.",
    )
    p_unlock.add_argument(
        "--strict",
        action="store_true",
        help="Return non-zero exit code on unexpected TPM or D-Bus errors.",
    )

    sub.add_parser("clear-wallet-seal", help="Remove TPM 2.0 sealed wallet blobs.")

    p_audit = sub.add_parser("audit", help="Read scrubbed JSONL audit events.")
    p_audit.add_argument("--limit", type=int, default=50, help="Maximum number of recent events.")

    return parser


def main_auth(argv: list[str] | None = None) -> int:
    """Entrypoint for `hp-os-auth`."""
    parser = _build_auth_parser()
    args = parser.parse_args(argv)

    if args.command == "status":
        payload = collect_full_status()
        if args.json:
            _emit_json(payload)
        else:
            esc = "ESCAPED (DISABLED)" if payload["escape"]["escaped"] else "ACTIVE"
            tpm = "ENROLLED" if payload["tpmWallet"]["enrolled"] else "NOT_ENROLLED"
            unlocked = "UNLOCKED" if payload["vault"]["ksecretdUnlocked"] else "LOCKED"
            pl = payload["passless"]
            pl_svc = "ACTIVE" if pl["serviceActive"] else "INACTIVE"
            pl_key = f"{pl['virtualKeyName']} ({pl['virtualKeyUsbId']})" if pl["virtualKeyPresent"] else "ABSENT"
            ms_rdy = "READY" if pl["microsoftReady"] else "NO_LOCAL_KEY"
            pg_rdy = "READY" if pl["pingoneReady"] else "NO_LOCAL_KEY"
            lines = [
                f"HP-OS Auth Status: {esc}",
                f"  Allowlist Rules: {payload['allowlist']['enabledCount']}/{payload['allowlist']['ruleCount']} enabled ({payload['allowlistPath']})",
                f"  Passless UHID:   service={pl_svc}, uhid={pl_key}, localKeys={pl['totalCredentials']} ({pl['rpCount']} RPs; microsoft.com={ms_rdy}, pingone.com={pg_rdy})",
                f"  VaultChain:      primary={payload['vault']['primary']} ({payload['vault']['chromeLoginCount']} logins, ksecretd={unlocked}), fallback={payload['vault']['fallback']} ({payload['vault']['passEntryCount']} entries)",
                f"  TPM 2.0 Wallet:  {tpm} (hierarchy={payload['tpmWallet']['hierarchy']}, bindPcr7={payload['tpmWallet']['bindPcr7']}, device={payload['tpmWallet']['tpmDevice']})",
            ]
            sys.stdout.write("\n".join(lines) + "\n")
        return 0

    if args.command == "allowlist":
        cmd = args.allowlist_cmd
        if cmd == "list":
            data = load_allowlist()
            _emit_json(data)
            return 0
        if cmd == "ensure-defaults":
            data = ensure_default_allowlist()
            _emit_json(data)
            return 0
        if cmd == "add":
            res = upsert_rule(
                args.domain,
                group=args.group,
                include_subdomains=not args.no_subdomains,
                enabled=True,
                allow_registration=bool(args.allow_registration),
            )
            _emit_json(res)
            return 0
        if cmd == "remove":
            res = remove_rule(args.domain)
            _emit_json(res)
            return 0
        if cmd == "check":
            verdict = evaluate_rp_allowlist(
                args.rp_id,
                is_registration=bool(args.registration),
            )
            _emit_json(verdict)
            return 0 if verdict["allowed"] else 1

    if args.command == "lookup":
        result = VaultChain().lookup(args.domain, username=args.username)
        _emit_json(result)
        return 0

    if args.command == "seal-wallet":
        if args.password_stdin:
            password = sys.stdin.readline().rstrip("\r\n")
        else:
            password = getpass.getpass("KDE Wallet password: ")
        if not password:
            sys.stderr.write("Error: empty KDE Wallet password provided.\n")
            return 1
        res = TpmWalletManager().seal_wallet(password, bind_pcr7=False)
        _emit_json(res)
        return 0

    if args.command == "unlock-wallet":
        try:
            res = TpmWalletManager().unlock_wallet()
            _emit_json(res)
            if args.strict and not res.get("unlocked") and not res.get("skipped"):
                return 1
            return 0
        except Exception as exc:  # Non-blocking login safety guarantee
            sys.stderr.write(f"Warning: HP-OS TPM wallet auto-unlock failed: {exc}\n")
            _emit_json({"ok": False, "unlocked": False, "warning": str(exc)})
            return 1 if args.strict else 0

    if args.command == "clear-wallet-seal":
        res = TpmWalletManager().clear_wallet_seal()
        _emit_json(res)
        return 0

    if args.command == "audit":
        events = read_audit_events(limit=args.limit)
        _emit_json({"ok": True, "count": len(events), "events": events})
        return 0

    return 1


def _build_escape_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="hp-os-auth-escape",
        description="Emergency Triple Escape Valve CLI for HP-OS Auth.",
    )
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("disable", help="Immediately disable unattended HP-OS Auth and stop services.")
    sub.add_parser("enable", help="Clear escape valve flags and restart HP-OS Auth user services.")
    sub.add_parser("status", help="Inspect current Triple Escape Valve state.")
    sub.add_parser("reset-wallet-seal", help="Delete TPM 2.0 sealed KDE Wallet blobs.")
    return parser


def main_escape(argv: list[str] | None = None) -> int:
    """Entrypoint for `hp-os-auth-escape`."""
    parser = _build_escape_parser()
    args = parser.parse_args(argv)

    if args.action == "disable":
        res = set_escape_state(True)
        _emit_json(res)
        return 0
    if args.action == "enable":
        res = set_escape_state(False)
        _emit_json(res)
        return 0
    if args.action == "status":
        res = is_escaped()
        _emit_json(res)
        return 0
    if args.action == "reset-wallet-seal":
        res = TpmWalletManager().clear_wallet_seal()
        _emit_json(res)
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main_auth())
