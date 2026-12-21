"""CLI entrypoints for `hp-os-auth` and `hp-os-auth-escape`."""

from __future__ import annotations

import argparse
import getpass
import importlib
import inspect
import json
from pathlib import Path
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


def _try_load_totp_manager() -> Any | None:
    try:
        mod = importlib.import_module("hpos_auth.totp")
        return mod.TotpManager()
    except ImportError:
        return None


def _require_totp_manager() -> Any:
    mgr = _try_load_totp_manager()
    if mgr is None:
        try:
            from hpos_auth_gui.server import FallbackHposAuthBackend

            return _FallbackTotpCliAdapter(FallbackHposAuthBackend())
        except Exception as exc:
            raise RuntimeError("hpos_auth.totp module is unavailable.") from exc
    return mgr


def _try_load_harmony_sync() -> Any | None:
    try:
        mod = importlib.import_module("hpos_auth.harmony_sync")
        return mod.HarmonyVaultSync()
    except ImportError:
        return None


def _require_harmony_sync() -> Any:
    mgr = _try_load_harmony_sync()
    if mgr is None:
        try:
            from hpos_auth_gui.server import FallbackHposAuthBackend

            return _FallbackHarmonyCliAdapter(FallbackHposAuthBackend())
        except Exception as exc:
            raise RuntimeError("hpos_auth.harmony_sync module is unavailable.") from exc
    return mgr


def _instantiate_with_optional_user(cls: Any, user: str | None) -> Any:
    if user:
        try:
            sig = inspect.signature(cls)
            params = sig.parameters
            has_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
            if "user" in params or has_kw:
                return cls(user=user)
            if "username" in params:
                return cls(username=user)
        except (TypeError, ValueError):
            pass
    return cls()


def _try_load_password_rotator(user: str | None = None) -> Any | None:
    try:
        mod = importlib.import_module("hpos_auth.password_rotate")
        return _instantiate_with_optional_user(mod.PasswordSyncRotator, user)
    except ImportError:
        return None


def _require_password_rotator(user: str | None = None) -> Any:
    mgr = _try_load_password_rotator(user=user)
    if mgr is None:
        try:
            from hpos_auth_gui.server import FallbackHposAuthBackend

            return _FallbackRotateCliAdapter(FallbackHposAuthBackend(), user=user)
        except Exception as exc:
            raise RuntimeError("hpos_auth.password_rotate module is unavailable.") from exc
    return mgr


class _FallbackTotpCliAdapter:
    def __init__(self, backend: Any) -> None:
        self._b = backend

    def status(self) -> dict[str, Any]:
        return self._b.totp_status()

    def list_entries(self) -> list[dict[str, Any]]:
        return self._b.totp_list_entries()

    def lookup_handle(self, domain: str, account: str | None = None) -> dict[str, Any]:
        return self._b.totp_lookup(domain, account=account)

    def add_entry(
        self,
        domain: str,
        secret_or_uri: str,
        *,
        account: str = "",
        issuer: str = "",
        algorithm: str = "SHA1",
        digits: int = 6,
        period: int = 30,
    ) -> dict[str, Any]:
        return self._b.totp_add(
            domain,
            secret_or_uri,
            account=account,
            issuer=issuer,
            algorithm=algorithm,
            digits=digits,
            period=period,
        )

    def remove_entry(self, domain: str, account: str | None = None) -> dict[str, Any]:
        return self._b.totp_remove(domain, account=account)

    def generate_code(self, domain: str, account: str | None = None) -> dict[str, Any]:
        return self._b.totp_code(domain, account=account)


class _FallbackHarmonyCliAdapter:
    def __init__(self, backend: Any) -> None:
        self._b = backend

    def status(self) -> dict[str, Any]:
        return self._b.harmony_vault_status()

    def sync_chrome_to_pass(
        self,
        *,
        limit: int | None = None,
        git_push: bool = False,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        return self._b.vault_sync(limit=limit, git_push=git_push, dry_run=dry_run)

    def enroll_harmony_recipient(
        self,
        name: str,
        armored_public_key: str,
        *,
        reencrypt_existing: bool = True,
        git_push: bool = False,
    ) -> dict[str, Any]:
        return self._b.harmony_enroll_recipient(
            name,
            armored_public_key,
            reencrypt_existing=reencrypt_existing,
            git_push=git_push,
        )


class _FallbackRotateCliAdapter:
    def __init__(self, backend: Any, user: str | None = None) -> None:
        self._b = backend
        self._user = user

    def status(self) -> dict[str, Any]:
        st = dict(self._b.password_rotate_status())
        if self._user:
            st["user"] = self._user
        return st

    def rotate(
        self,
        current_password: str,
        new_password: str,
        *,
        confirm_password: str | None = None,
        update_tpm: bool = True,
        update_agenix: bool = True,
        verify_current: bool = True,
    ) -> dict[str, Any]:
        res = dict(
            self._b.password_rotate(
                current_password,
                new_password,
                confirm_password=confirm_password,
                update_tpm=update_tpm,
                update_agenix=update_agenix,
                verify_current=verify_current,
            )
        )
        if self._user:
            res["user"] = self._user
        return res


def _safe_optional_status(loader: Any, unavailable_payload: dict[str, Any]) -> dict[str, Any]:
    try:
        inst = loader()
        if inst is None:
            return dict(unavailable_payload)
        st = inst.status()
        return dict(st) if isinstance(st, dict) else dict(unavailable_payload)
    except Exception as exc:
        return {**unavailable_payload, "ok": False, "error": str(exc)}


def collect_full_status() -> dict[str, Any]:
    """Gather consolidated HP-OS Auth runtime, allowlist, passless, vault, TPM, TOTP, HarmonyOS sync, password-rotate, and escape status."""
    escape_info = is_escaped()
    allowlist_data = load_allowlist()
    vault_status = VaultChain().status()
    tpm_status = TpmWalletManager().status()
    passless_info = collect_passless_status(
        allowlist_data=allowlist_data,
        escape_active=bool(escape_info.get("escaped")),
    )
    totp_status = _safe_optional_status(
        _try_load_totp_manager,
        {
            "ok": False,
            "available": False,
            "entryCount": 0,
            "domains": [],
            "reason": "module_unavailable",
        },
    )
    harmony_status = _safe_optional_status(
        _try_load_harmony_sync,
        {
            "ok": False,
            "storeInitialized": False,
            "recipients": [],
            "fingerprintCount": 0,
            "harmonyPhoneEnrolled": False,
            "vaultEntryCount": 0,
            "totpEntryCount": 0,
            "fido2EntryCount": 0,
            "harmonyCompanionApp": "com.thewilners.passless",
            "huaweiCloudWebApi": False,
            "reason": "module_unavailable",
        },
    )
    rotate_status = _safe_optional_status(
        _try_load_password_rotator,
        {
            "ok": False,
            "tpmEnrolled": bool(tpm_status.get("enrolled")),
            "osHashSecretExists": False,
            "walletSecretExists": False,
            "ossStack": ["userborn", "agenix", "mkpasswd", "TPM 2.0 Owner"],
            "reason": "module_unavailable",
        },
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
        "totp": totp_status,
        "harmonyVault": harmony_status,
        "passwordRotate": rotate_status,
    }


def _build_auth_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="hp-os-auth",
        description="HP-OS Auth Core Runtime CLI (VaultChain, TPM 2.0 Owner Sealer, RP Allowlist, TOTP, HarmonyOS Sync, Password Rotate, Audit).",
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

    # TOTP subcommands (RFC 6238 / pass-otp)
    p_totp = sub.add_parser("totp", help="Manage RFC 6238 / pass-otp TOTP entries and generate codes.")
    totp_sub = p_totp.add_subparsers(dest="totp_cmd", required=True)

    p_totp_list = totp_sub.add_parser("list", help="List enrolled TOTP domains and opaque handles.")
    p_totp_list.add_argument("--json", action="store_true", help="Emit JSON output.")

    p_totp_add = totp_sub.add_parser(
        "add",
        help="Enroll a TOTP entry via stdin or interactive prompt (secrets never accepted as CLI arguments).",
    )
    p_totp_add.add_argument("--domain", required=True, help="Service domain (e.g. github.com).")
    p_totp_add.add_argument("--account", default="", help="Optional account identifier.")
    p_totp_add.add_argument("--issuer", default="", help="Optional TOTP issuer label.")
    p_totp_add.add_argument(
        "--secret-stdin",
        action="store_true",
        help="Read otpauth:// URI or Base32 secret from stdin.",
    )
    p_totp_add.add_argument("--algorithm", default="SHA1", help="HMAC algorithm (default: SHA1).")
    p_totp_add.add_argument("--digits", type=int, default=6, help="OTP digit length (default: 6).")
    p_totp_add.add_argument("--period", type=int, default=30, help="TOTP step period in seconds (default: 30).")

    p_totp_code = totp_sub.add_parser("code", help="Generate current ephemeral 6-digit TOTP code.")
    p_totp_code.add_argument("--domain", required=True, help="Service domain.")
    p_totp_code.add_argument("--account", default=None, help="Optional account filter.")
    p_totp_code.add_argument("--json", action="store_true", help="Emit JSON output.")

    p_totp_lookup = totp_sub.add_parser("lookup", help="Look up an opaque otp:// handle for a domain.")
    p_totp_lookup.add_argument("--domain", required=True, help="Service domain.")
    p_totp_lookup.add_argument("--account", default=None, help="Optional account filter.")

    p_totp_remove = totp_sub.add_parser("remove", help="Remove an enrolled TOTP entry.")
    p_totp_remove.add_argument("--domain", required=True, help="Service domain.")
    p_totp_remove.add_argument("--account", default=None, help="Optional account filter.")

    # Chrome -> pass / HarmonyOS Vault sync
    p_sync = sub.add_parser(
        "sync-pass",
        help="Sync Chrome/ksecretd credentials into fleet pass store and HarmonyOS passless-store.",
    )
    p_sync.add_argument("--limit", type=int, default=None, help="Maximum number of credentials to sync.")
    p_sync.add_argument("--git-push", action="store_true", help="Commit and push synced .gpg entries to remote.")
    p_sync.add_argument("--dry-run", action="store_true", help="Preview sync counts without writing files.")

    p_hv = sub.add_parser(
        "harmony-vault",
        help="Inspect, sync, or enroll recipients for fleet pass & HarmonyOS companion vault.",
    )
    hv_sub = p_hv.add_subparsers(dest="harmony_cmd", required=True)

    p_hv_status = hv_sub.add_parser("status", help="Show passless-store & HarmonyOS vault sync status.")
    p_hv_status.add_argument("--json", action="store_true", help="Emit JSON output.")

    p_hv_sync = hv_sub.add_parser("sync", help="Sync Chrome logins into pass / passless-store.")
    p_hv_sync.add_argument("--limit", type=int, default=None, help="Maximum number of credentials to sync.")
    p_hv_sync.add_argument("--git-push", action="store_true", help="Commit and push synced .gpg entries to remote.")
    p_hv_sync.add_argument("--dry-run", action="store_true", help="Preview sync counts without writing files.")

    p_hv_enroll = hv_sub.add_parser(
        "enroll-recipient",
        help="Enroll a HarmonyOS companion PGP public key (.asc) into passless-store.",
    )
    p_hv_enroll.add_argument("--name", required=True, help="Recipient label (e.g. pura-harmony).")
    p_hv_enroll.add_argument("--pubkey-file", required=True, help="Path to ASCII-armored PGP public key (.asc).")
    p_hv_enroll.add_argument(
        "--no-reencrypt",
        action="store_true",
        help="Skip re-encrypting existing .gpg entries after adding recipient.",
    )
    p_hv_enroll.add_argument("--git-push", action="store_true", help="Push updated .gpg-id and entries to remote.")

    # Idiomatic Nix OS + KDE Wallet password sync rotation
    p_rot_status = sub.add_parser(
        "rotate-status",
        help="Inspect OS yescrypt + KDE Wallet agenix + TPM 2.0 password sync status.",
    )
    p_rot_status.add_argument("--user", default="jonathan", help="Target Unix user (default: jonathan).")
    p_rot_status.add_argument("--json", action="store_true", help="Emit JSON output.")

    p_rot = sub.add_parser(
        "rotate-password",
        help="Atomically rotate and sync OS password hash (.age), KDE Wallet (.age), and TPM 2.0 Owner seal.",
    )
    p_rot.add_argument("--user", default="jonathan", help="Target Unix user (default: jonathan).")
    p_rot.add_argument("--no-agenix", action="store_true", help="Skip updating agenix .age secret files.")
    p_rot.add_argument("--no-tpm", action="store_true", help="Skip re-sealing KDE Wallet hash in TPM 2.0.")
    p_rot.add_argument(
        "--no-verify-current",
        action="store_true",
        help="Skip verifying current password against existing seal/hash.",
    )
    p_rot.add_argument(
        "--passwords-stdin",
        action="store_true",
        help="Read line 1 = current password and line 2 = new password from stdin.",
    )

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
            totp_info = payload.get("totp") or {}
            totp_state = "READY" if totp_info.get("available") else "UNAVAILABLE"
            hv_info = payload.get("harmonyVault") or {}
            hv_phone = "ENROLLED" if hv_info.get("harmonyPhoneEnrolled") else "NOT_ENROLLED"
            pr_info = payload.get("passwordRotate") or {}
            pr_age = (
                "READY"
                if pr_info.get("osHashSecretExists") and pr_info.get("walletSecretExists")
                else "INCOMPLETE"
            )
            lines = [
                f"HP-OS Auth Status: {esc}",
                f"  Allowlist Rules: {payload['allowlist']['enabledCount']}/{payload['allowlist']['ruleCount']} enabled ({payload['allowlistPath']})",
                f"  Passless UHID:   service={pl_svc}, uhid={pl_key}, localKeys={pl['totalCredentials']} ({pl['rpCount']} RPs; microsoft.com={ms_rdy}, pingone.com={pg_rdy})",
                f"  VaultChain:      primary={payload['vault']['primary']} ({payload['vault']['chromeLoginCount']} logins, ksecretd={unlocked}), fallback={payload['vault']['fallback']} ({payload['vault']['passEntryCount']} entries)",
                f"  TPM 2.0 Wallet:  {tpm} (hierarchy={payload['tpmWallet']['hierarchy']}, bindPcr7={payload['tpmWallet']['bindPcr7']}, device={payload['tpmWallet']['tpmDevice']})",
                f"  TOTP (RFC 6238): {totp_state} (entries={totp_info.get('entryCount', 0)})",
                f"  HarmonyOS Sync:  recipients={hv_info.get('fingerprintCount', 0)} (phone={hv_phone}), vault={hv_info.get('vaultEntryCount', 0)}, totp={hv_info.get('totpEntryCount', 0)}, fido2={hv_info.get('fido2EntryCount', 0)}",
                f"  Password Rotate: agenix={pr_age}, tpmEnrolled={bool(pr_info.get('tpmEnrolled'))} (stack={', '.join(pr_info.get('ossStack') or ['userborn', 'agenix', 'mkpasswd', 'TPM 2.0 Owner'])})",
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
        try:
            res = TpmWalletManager().seal_wallet(password, bind_pcr7=False)
        finally:
            password = ""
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

    if args.command == "totp":
        mgr = _require_totp_manager()
        tcmd = args.totp_cmd
        if tcmd == "list":
            entries = mgr.list_entries()
            st = mgr.status()
            if args.json:
                _emit_json({"ok": True, "status": st, "count": len(entries), "entries": entries})
            else:
                if not entries:
                    sys.stdout.write("No TOTP entries enrolled.\n")
                else:
                    for item in entries:
                        acct = f" ({item['account']})" if item.get("account") else ""
                        sys.stdout.write(
                            f"{item.get('domain', '')}{acct}\t{item.get('handle', '')}\t[{item.get('source', 'pass-otp')}]\n"
                        )
            return 0

        if tcmd == "add":
            if args.secret_stdin:
                secret_or_uri = sys.stdin.readline().strip()
            else:
                secret_or_uri = getpass.getpass("TOTP secret or otpauth:// URI: ").strip()
            if not secret_or_uri:
                sys.stderr.write("Error: empty TOTP secret or otpauth:// URI provided.\n")
                return 1
            try:
                res = mgr.add_entry(
                    args.domain,
                    secret_or_uri,
                    account=args.account or "",
                    issuer=args.issuer or "",
                    algorithm=args.algorithm,
                    digits=int(args.digits),
                    period=int(args.period),
                )
            except (ValueError, FileNotFoundError, RuntimeError) as exc:
                sys.stderr.write(f"Error: {exc}\n")
                return 1
            finally:
                secret_or_uri = ""
            _emit_json(res)
            return 0

        if tcmd == "code":
            try:
                res = mgr.generate_code(args.domain, account=args.account)
            except (ValueError, FileNotFoundError, RuntimeError) as exc:
                sys.stderr.write(f"Error: {exc}\n")
                return 1
            found = bool(res.get("found", True)) and bool(res.get("totpCode"))
            if args.json:
                _emit_json(res)
            else:
                if found:
                    rem = res.get("remainingSeconds", 30)
                    acct = f" ({res['account']})" if res.get("account") else ""
                    sys.stdout.write(f"{res['totpCode']}  # {res.get('domain', args.domain)}{acct} · {rem}s remaining\n")
                else:
                    sys.stderr.write(f"Error: no TOTP entry found for {args.domain}.\n")
            return 0 if found else 1

        if tcmd == "lookup":
            res = mgr.lookup_handle(args.domain, account=args.account)
            _emit_json(res)
            return 0 if res.get("found", True) else 1

        if tcmd == "remove":
            res = mgr.remove_entry(args.domain, account=args.account)
            _emit_json(res)
            return 0

    if args.command == "sync-pass":
        hv = _require_harmony_sync()
        try:
            res = hv.sync_chrome_to_pass(
                limit=args.limit,
                git_push=bool(args.git_push),
                dry_run=bool(args.dry_run),
            )
        except (ValueError, FileNotFoundError, PermissionError, RuntimeError) as exc:
            sys.stderr.write(f"Error: {exc}\n")
            return 1
        _emit_json(res)
        return 0 if res.get("ok", True) else 1

    if args.command == "harmony-vault":
        hv = _require_harmony_sync()
        hcmd = args.harmony_cmd
        if hcmd == "status":
            _emit_json(hv.status())
            return 0
        if hcmd == "sync":
            try:
                res = hv.sync_chrome_to_pass(
                    limit=args.limit,
                    git_push=bool(args.git_push),
                    dry_run=bool(args.dry_run),
                )
            except (ValueError, FileNotFoundError, PermissionError, RuntimeError) as exc:
                sys.stderr.write(f"Error: {exc}\n")
                return 1
            _emit_json(res)
            return 0 if res.get("ok", True) else 1
        if hcmd == "enroll-recipient":
            pubkey_path = Path(args.pubkey_file).expanduser()
            if not pubkey_path.is_file():
                sys.stderr.write(f"Error: public key file not found: {pubkey_path}\n")
                return 1
            armored = pubkey_path.read_text(encoding="utf-8")
            try:
                res = hv.enroll_harmony_recipient(
                    args.name,
                    armored,
                    reencrypt_existing=not bool(args.no_reencrypt),
                    git_push=bool(args.git_push),
                )
            except (ValueError, FileNotFoundError, PermissionError, RuntimeError) as exc:
                sys.stderr.write(f"Error: {exc}\n")
                return 1
            _emit_json(res)
            return 0 if res.get("ok", True) else 1

    if args.command == "rotate-status":
        rot = _require_password_rotator(user=args.user)
        _emit_json(rot.status())
        return 0

    if args.command == "rotate-password":
        rot = _require_password_rotator(user=args.user)
        current_pw = ""
        new_pw = ""
        confirm_pw = ""
        try:
            if args.passwords_stdin:
                current_pw = sys.stdin.readline().rstrip("\r\n")
                new_pw = sys.stdin.readline().rstrip("\r\n")
                confirm_pw = new_pw
            else:
                if not args.no_verify_current:
                    current_pw = getpass.getpass("Current password: ")
                new_pw = getpass.getpass("New password (min 8 chars): ")
                confirm_pw = getpass.getpass("Confirm new password: ")

            if (not args.no_verify_current and not current_pw) or not new_pw:
                sys.stderr.write("Error: required passwords must be non-empty.\n")
                return 1

            res = rot.rotate(
                current_pw,
                new_pw,
                confirm_password=confirm_pw,
                update_tpm=not bool(args.no_tpm),
                update_agenix=not bool(args.no_agenix),
                verify_current=not bool(args.no_verify_current),
            )
            _emit_json(res)
            return 0 if res.get("ok", True) else 1
        except (ValueError, FileNotFoundError, PermissionError, RuntimeError) as exc:
            sys.stderr.write(f"Error: {exc}\n")
            return 1
        finally:
            current_pw = ""
            new_pw = ""
            confirm_pw = ""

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
