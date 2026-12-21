"""Idempotent, guarded TPM 2.0 Owner-Hierarchy wallet enrollment from a secret file (e.g. agenix LoadCredential)."""

from __future__ import annotations

import argparse
import hmac
import json
import os
from pathlib import Path
import sys
from typing import Any

from .allowlist import append_audit_event
from .escape import is_escaped
from .tpm_wallet import (
    DEFAULT_TPM_DEVICE,
    KDEWALLET_HASH_LEN,
    MAX_GNOME_SECRET_LEN,
    TPM_HIERARCHY,
    TpmWalletManager,
    derive_kdewallet_hash,
    ensure_kdewallet_salt,
)


def _read_secret_password(password_file: Path) -> str:
    raw = password_file.read_bytes()
    # Strip a single trailing line ending added by editors/age without altering spaces or inner newlines.
    if raw.endswith(b"\r\n"):
        raw = raw[:-2]
    elif raw.endswith(b"\n"):
        raw = raw[:-1]
    password = raw.decode("utf-8")
    if not password:
        raise ValueError(f"Wallet password secret file is empty: {password_file}")
    return password


def enroll_wallet_from_password_file(
    password_file: Path,
    manager: TpmWalletManager,
    *,
    verify_unseal: bool = True,
    rollback_on_failure: bool = True,
    force: bool = False,
) -> dict[str, Any]:
    """Seal the KDE Wallet hash derived from ``password_file`` and roll back on any failure.

    Returns a non-secret JSON-serializable summary. Password bytes and derived
    hashes never leave memory and are never written to logs or return values.
    """
    escape_state = is_escaped(
        config_dir=manager.config_dir,
        system_flag=manager.system_flag,
        cmdline_path=manager.cmdline_path,
    )
    if escape_state["escaped"]:
        return {
            "ok": True,
            "enrolled": manager.is_enrolled(),
            "action": "skipped_escape_valve",
            "hierarchy": TPM_HIERARCHY,
            "bindPcr7": False,
        }

    secret_path = Path(password_file).expanduser()
    if not secret_path.is_file():
        raise FileNotFoundError(f"Wallet password secret file not found: {secret_path}")

    password = _read_secret_password(secret_path)
    pw_bytes = password.encode("utf-8")
    salt = ensure_kdewallet_salt(manager.salt_path)
    expected_56b = derive_kdewallet_hash(password, salt)
    expect_gnome = hasattr(manager.backend, "seal_secret") and (1 <= len(pw_bytes) <= MAX_GNOME_SECRET_LEN)

    if not force and manager.is_enrolled() and (not expect_gnome or manager.is_gnome_keyring_enrolled()):
        try:
            existing_56b = manager.backend.unseal(manager.state_dir)
            gnome_ok = True
            if expect_gnome and hasattr(manager.backend, "unseal_secret"):
                existing_gnome = manager.backend.unseal_secret(manager.state_dir)
                gnome_ok = hmac.compare_digest(pw_bytes, existing_gnome)
            if gnome_ok and len(existing_56b) == KDEWALLET_HASH_LEN and hmac.compare_digest(expected_56b, existing_56b):
                return {
                    "ok": True,
                    "enrolled": True,
                    "verified": True,
                    "action": "unchanged",
                    "hierarchy": TPM_HIERARCHY,
                    "bindPcr7": False,
                }
        except Exception:
            # Existing seal cannot be unsealed (stale/corrupt); re-seal below under the guard.
            pass

    try:
        seal_result = manager.seal_wallet(password, bind_pcr7=False)
        if verify_unseal:
            actual_56b = manager.backend.unseal(manager.state_dir)
            if len(actual_56b) != KDEWALLET_HASH_LEN or not hmac.compare_digest(expected_56b, actual_56b):
                raise RuntimeError("TPM unseal verification failed: 56-byte hash mismatch")
            if expect_gnome and hasattr(manager.backend, "unseal_secret"):
                actual_gnome = manager.backend.unseal_secret(manager.state_dir)
                if not hmac.compare_digest(pw_bytes, actual_gnome):
                    raise RuntimeError("TPM unseal verification failed: gnome-keyring secret mismatch")
        append_audit_event(
            "tpm_wallet_enroll_guarded_ok",
            {
                "hierarchy": TPM_HIERARCHY,
                "bindPcr7": False,
                "verified": bool(verify_unseal),
                "tpmDevice": seal_result.get("tpmDevice", manager.backend.tpm_device),
            },
            audit_path=manager.audit_path,
        )
        return {
            "ok": True,
            "enrolled": True,
            "verified": bool(verify_unseal),
            "action": "sealed",
            "hierarchy": TPM_HIERARCHY,
            "bindPcr7": False,
            "tpmDevice": seal_result.get("tpmDevice", manager.backend.tpm_device),
            "sealedBytes": KDEWALLET_HASH_LEN,
        }
    except Exception as exc:
        rolled_back = False
        if rollback_on_failure:
            try:
                manager.clear_wallet_seal()
                rolled_back = True
            except Exception:
                rolled_back = False
        append_audit_event(
            "tpm_wallet_enroll_guarded_failed",
            {
                "hierarchy": TPM_HIERARCHY,
                "bindPcr7": False,
                "rolledBack": rolled_back,
                "errorType": type(exc).__name__,
            },
            audit_path=manager.audit_path,
        )
        raise


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="hp-os-auth-tpm-enroll-guard",
        description="Idempotently seal a KDE Wallet password file into TPM 2.0 Owner Hierarchy (No PCR 7) with automatic rollback.",
    )
    parser.add_argument(
        "--password-file",
        default=None,
        help="Path to plaintext password file (defaults to $CREDENTIALS_DIRECTORY/wallet-password).",
    )
    parser.add_argument(
        "--tpm-device",
        default=os.environ.get("HPOS_AUTH_TPM_DEVICE", DEFAULT_TPM_DEVICE),
        help="Linux TPM 2.0 resource manager device (default: /dev/tpmrm0).",
    )
    parser.add_argument(
        "--no-verify",
        action="store_true",
        help="Skip immediate hardware unseal hash comparison.",
    )
    parser.add_argument(
        "--no-rollback",
        action="store_true",
        help="Keep sealed blobs on failure instead of running clear-wallet-seal.",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Force re-sealing even when the existing TPM seal already matches.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    pw_path_raw = args.password_file
    if not pw_path_raw:
        creds_dir = os.environ.get("CREDENTIALS_DIRECTORY")
        if creds_dir:
            pw_path_raw = str(Path(creds_dir) / "wallet-password")
    if not pw_path_raw:
        print(
            json.dumps(
                {
                    "ok": False,
                    "error": "Provide --password-file or run under systemd LoadCredential=wallet-password:...",
                }
            ),
            file=sys.stderr,
        )
        return 2

    manager = TpmWalletManager(tpm_device=args.tpm_device)
    try:
        result = enroll_wallet_from_password_file(
            Path(pw_path_raw),
            manager,
            verify_unseal=not args.no_verify,
            rollback_on_failure=not args.no_rollback,
            force=args.force,
        )
    except Exception as exc:
        print(
            json.dumps(
                {
                    "ok": False,
                    "enrolled": manager.is_enrolled(),
                    "rolledBack": not args.no_rollback,
                    "errorType": type(exc).__name__,
                    "error": str(exc),
                }
            ),
            file=sys.stderr,
        )
        return 1

    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
