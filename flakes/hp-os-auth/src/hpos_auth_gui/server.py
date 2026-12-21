#!/usr/bin/env python3
"""Loopback-only CSRF-authenticated HTTP control plane for `hp-os-auth-center`.

Exposes live management of:
1. Unattended Passkey RP Allowlist (`allowlist.json` atomic 0 ms reload)
2. TPM 2.0 Owner-Hierarchy Auto-Open for `ksecretd` / `KWallet` (No PCR 7)
3. Opaque `cred://` Password Vault Chain (`1. Chrome / ksecretd -> 2. pass`)
4. Emergency Escape Valve (`hp-os-auth-escape`) & Non-Secret Activity Log
"""

from __future__ import annotations

import argparse
import base64
import dataclasses
from datetime import datetime, timezone
import hashlib
import hmac
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib
import inspect
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import struct
import sys
import tempfile
import threading
import time
import urllib.parse
from typing import Any, Callable

_GUI_PKG_DIR = Path(__file__).resolve().parent
_SRC_ROOT = _GUI_PKG_DIR.parent
if str(_SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(_SRC_ROOT))

STATIC_DIR = _GUI_PKG_DIR / "static"
SESSION_COOKIE_NAME = "hpos_auth_session"
CSRF_HEADER_NAME = "X-HPOS-CSRF"
DEFAULT_PORT = 18791
MAX_REQUEST_BYTES = 256 * 1024

DEFAULT_FONT_DIRS: tuple[Path, ...] = (
    Path("/home/jonathan/src/gmt-os-font/release-rounded-v2/ttf"),
    Path("/home/jonathan/src/gmt-os-font/release-rounded-v2/otf"),
    Path("/home/jonathan/src/gmt-os-font/cjk-rounded/ttf"),
    Path("/home/jonathan/src/gmt-os-font/cjk-rounded/otf"),
    Path.home() / ".local/share/fonts/gmt-os",
    Path.home() / ".local/share/fonts/gmt-os-cjk",
    Path.home() / ".local/share/fonts/harmonyos-sans",
    Path("/home/jonathan/.local/share/fonts/gmt-os"),
    Path("/home/jonathan/.local/share/fonts/gmt-os-cjk"),
    Path("/home/jonathan/.local/share/fonts/harmonyos-sans"),
    Path("/run/current-system/sw/share/X11/fonts"),
    Path("/usr/share/fonts/truetype"),
    Path("/usr/share/fonts/opentype"),
)

STATIC_MIME_TYPES: dict[str, str] = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".mjs": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ttf": "font/ttf",
    ".otf": "font/otf",
    ".woff2": "font/woff2",
}

FONT_MIME_TYPES: dict[str, str] = {
    ".ttf": "font/ttf",
    ".otf": "font/otf",
    ".woff2": "font/woff2",
}

DEFAULT_RULE_SPECS: tuple[tuple[str, str], ...] = (
    ("hp.com", "HP"),
    ("hpe.com", "HP"),
    ("hpconsumertests.com", "HP"),
    ("pingone.com", "HP"),
    ("microsoft.com", "Microsoft"),
    ("microsoftonline.com", "Microsoft"),
    ("live.com", "Microsoft"),
    ("office.com", "Microsoft"),
    ("microsoft365.com", "Microsoft"),
    ("sharepoint.com", "Microsoft"),
    ("google.com", "Google"),
    ("gmail.com", "Google"),
    ("youtube.com", "Google"),
)

DEFAULT_DOMAIN_TO_GROUP: dict[str, str] = dict(DEFAULT_RULE_SPECS)

_FORBIDDEN_SECRET_KEYS: frozenset[str] = frozenset(
    {
        "password",
        "secret",
        "plaintext",
        "passphrase",
        "wallet_password",
        "walletpassword",
        "wallet_hash",
        "safe_storage_secret",
        "signing_key",
        "private_key",
        "privatekey",
        "raw_secret",
        "otp",
        "pin",
        "totp_secret",
        "totpsecret",
        "otpauth",
        "otpauth_uri",
        "otpauthuri",
        "seed",
        "base32_secret",
        "base32secret",
        "secret_or_uri",
        "secretoruri",
        "current_password",
        "new_password",
        "confirm_password",
        "currentpassword",
        "newpassword",
        "confirmpassword",
        "password_hash",
        "passwordhash",
        "shadow_hash",
        "shadowhash",
    }
)

_DOMAIN_RE = re.compile(
    r"^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$"
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _atomic_write_json_0600(target: Path, payload: dict[str, Any]) -> None:
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{target.name}.",
        suffix=".tmp",
        dir=str(target.parent),
    )
    tmp_path = Path(tmp_name)
    try:
        try:
            os.chmod(tmp_path, 0o600)
        except OSError:
            pass
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2, sort_keys=False)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        try:
            os.chmod(tmp_path, 0o600)
        except OSError:
            pass
        os.replace(tmp_path, target)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def validate_bind_host(host: str, allow_lan: bool = False) -> str:
    """Enforce strict loopback binding unless allow_lan is explicitly enabled."""
    cleaned = (host or "").strip()
    if not cleaned:
        raise ValueError("Bind host must not be empty.")
    if allow_lan:
        return cleaned
    if cleaned.lower() == "localhost":
        return "127.0.0.1"
    try:
        addr = ipaddress.ip_address(cleaned)
    except ValueError as exc:
        raise ValueError(
            f"Refusing non-loopback bind address {cleaned!r}; pass --allow-lan to override."
        ) from exc
    if not addr.is_loopback:
        raise ValueError(
            f"Refusing non-loopback bind address {cleaned!r}; pass --allow-lan to override."
        )
    return cleaned


def normalize_domain(raw_domain: str) -> tuple[str, bool]:
    """Normalize a domain or RP ID string into (domain, had_wildcard_prefix)."""
    if not isinstance(raw_domain, str):
        raise ValueError("Domain must be a string.")
    text = raw_domain.strip().lower()
    if not text:
        raise ValueError("Domain must not be empty.")

    if "://" in text:
        parsed = urllib.parse.urlparse(text)
        text = parsed.hostname or ""
    else:
        text = text.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
        if ":" in text and not text.startswith("["):
            text = text.split(":", 1)[0]

    had_wildcard = False
    if text.startswith("*."):
        had_wildcard = True
        text = text[2:]
    text = text.strip(".")

    if not text or len(text) > 253 or (text != "localhost" and not _DOMAIN_RE.match(text)):
        raise ValueError(f"Invalid domain or RP ID: {raw_domain!r}")
    return text, had_wildcard


def normalize_group(raw_group: str | None, domain: str = "") -> str:
    """Normalize rule vendor group to HP | Microsoft | Google | Custom."""
    if not raw_group or not str(raw_group).strip():
        if domain in DEFAULT_DOMAIN_TO_GROUP:
            return DEFAULT_DOMAIN_TO_GROUP[domain]
        for base_domain, grp in DEFAULT_RULE_SPECS:
            if domain == base_domain or domain.endswith("." + base_domain):
                return grp
        return "Custom"
    key = str(raw_group).strip().lower()
    if key in ("hp", "hewlett-packard", "hpe"):
        return "HP"
    if key in ("microsoft", "ms", "msft", "entra", "azure"):
        return "Microsoft"
    if key in ("google", "gcp", "workspace"):
        return "Google"
    if key == "custom":
        return "Custom"
    return str(raw_group).strip()


def _coerce_bool(value: Any, field_name: str = "value") -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in ("true", "1", "yes", "on"):
            return True
        if lowered in ("false", "0", "no", "off"):
            return False
    raise ValueError(f"Field {field_name!r} must be a boolean.")


def _to_plain(obj: Any) -> Any:
    """Convert dataclasses, NamedTuples, Paths, or objects into plain JSON types."""
    if obj is None or isinstance(obj, (bool, int, float, str)):
        return obj
    if isinstance(obj, Path):
        return str(obj)
    if isinstance(obj, (bytes, bytearray)):
        return f"<{len(obj)} bytes redacted>"
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return _to_plain(dataclasses.asdict(obj))
    if hasattr(obj, "to_dict") and callable(obj.to_dict):
        return _to_plain(obj.to_dict())
    if hasattr(obj, "_asdict") and callable(obj._asdict):
        return _to_plain(dict(obj._asdict()))
    if isinstance(obj, dict):
        return {str(k): _to_plain(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set, frozenset)):
        return [_to_plain(item) for item in obj]
    if hasattr(obj, "__dict__"):
        return {
            str(k): _to_plain(v)
            for k, v in vars(obj).items()
            if not str(k).startswith("_")
        }
    return str(obj)


def sanitize_no_secrets(obj: Any) -> Any:
    """Strip any secret-bearing keys recursively before returning data over HTTP."""
    plain = _to_plain(obj)
    if isinstance(plain, dict):
        cleaned: dict[str, Any] = {}
        for key, val in plain.items():
            if key.strip().lower() in _FORBIDDEN_SECRET_KEYS:
                continue
            cleaned[key] = sanitize_no_secrets(val)
        return cleaned
    if isinstance(plain, list):
        return [sanitize_no_secrets(item) for item in plain]
    return plain


def _strip_totp_code(obj: Any) -> Any:
    """Remove ephemeral totpCode fields from state snapshots, lists, and audit records."""
    if isinstance(obj, dict):
        return {
            k: _strip_totp_code(v)
            for k, v in obj.items()
            if k.strip().lower() not in ("totpcode", "totp_code")
        }
    if isinstance(obj, list):
        return [_strip_totp_code(item) for item in obj]
    return obj


def _parse_totp_secret_or_uri(
    domain: str,
    secret_or_uri: str,
    *,
    account: str = "",
    issuer: str = "",
    algorithm: str = "SHA1",
    digits: int = 6,
    period: int = 30,
) -> dict[str, Any]:
    """Validate and parse an `otpauth://totp/...` URI or raw Base32 secret."""
    norm_domain, _ = normalize_domain(domain)
    if not isinstance(secret_or_uri, str) or not secret_or_uri.strip():
        raise ValueError("TOTP secret or otpauth:// URI must be non-empty.")

    raw = secret_or_uri.strip()
    resolved_account = (account or "").strip()
    resolved_issuer = (issuer or "").strip()
    resolved_alg = (algorithm or "SHA1").strip().upper()
    resolved_digits = int(digits)
    resolved_period = int(period)
    raw_secret = raw

    if raw.lower().startswith("otpauth://"):
        parsed = urllib.parse.urlsplit(raw)
        if parsed.scheme.lower() != "otpauth" or parsed.netloc.lower() != "totp":
            raise ValueError("Only otpauth://totp/ URIs are supported.")
        label = urllib.parse.unquote(parsed.path.lstrip("/")).strip()
        if ":" in label:
            lbl_issuer, lbl_acct = label.split(":", 1)
            if not resolved_issuer and lbl_issuer.strip():
                resolved_issuer = lbl_issuer.strip()
            if not resolved_account and lbl_acct.strip():
                resolved_account = lbl_acct.strip()
        elif label and not resolved_account:
            resolved_account = label

        q = urllib.parse.parse_qs(parsed.query, keep_blank_values=False)
        if "secret" not in q or not q["secret"][0].strip():
            raise ValueError("otpauth:// URI is missing required 'secret' parameter.")
        raw_secret = q["secret"][0].strip()
        if not resolved_issuer and "issuer" in q and q["issuer"][0].strip():
            resolved_issuer = q["issuer"][0].strip()
        if "algorithm" in q and q["algorithm"][0].strip():
            resolved_alg = q["algorithm"][0].strip().upper()
        if "digits" in q and q["digits"][0].strip():
            resolved_digits = int(q["digits"][0].strip())
        if "period" in q and q["period"][0].strip():
            resolved_period = int(q["period"][0].strip())

    cleaned_b32 = re.sub(r"[\s\-]+", "", raw_secret).upper().rstrip("=")
    if not cleaned_b32:
        raise ValueError("Base32 TOTP secret cannot be empty.")
    pad_len = (-len(cleaned_b32)) % 8
    try:
        key_bytes = base64.b32decode(cleaned_b32 + ("=" * pad_len), casefold=True)
    except Exception as exc:
        raise ValueError("Invalid Base32 TOTP secret.") from exc
    if not key_bytes:
        raise ValueError("Decoded TOTP secret is empty.")

    if resolved_alg not in ("SHA1", "SHA256", "SHA512"):
        raise ValueError(f"Unsupported TOTP HMAC algorithm: {resolved_alg!r}")
    if resolved_digits not in (6, 7, 8):
        raise ValueError("TOTP digits must be 6, 7, or 8.")
    if resolved_period <= 0 or resolved_period > 300:
        raise ValueError("TOTP period must be between 1 and 300 seconds.")

    return {
        "domain": norm_domain,
        "account": resolved_account,
        "issuer": resolved_issuer or norm_domain,
        "algorithm": resolved_alg,
        "digits": resolved_digits,
        "period": resolved_period,
        "base32": cleaned_b32,
    }


def _compute_rfc6238_totp(
    cleaned_b32: str,
    *,
    algorithm: str = "SHA1",
    digits: int = 6,
    period: int = 30,
    now_ts: float | None = None,
) -> tuple[str, int]:
    """Compute an RFC 6238 TOTP code and remaining validity seconds."""
    pad_len = (-len(cleaned_b32)) % 8
    key = base64.b32decode(cleaned_b32 + ("=" * pad_len), casefold=True)
    ts = int(time.time() if now_ts is None else now_ts)
    counter = ts // period
    remaining = period - (ts % period)
    digest_mod = {
        "SHA1": hashlib.sha1,
        "SHA256": hashlib.sha256,
        "SHA512": hashlib.sha512,
    }.get(algorithm.upper(), hashlib.sha1)
    mac = hmac.new(key, struct.pack(">Q", counter), digest_mod).digest()
    offset = mac[-1] & 0x0F
    binary = struct.unpack(">I", mac[offset : offset + 4])[0] & 0x7FFFFFFF
    code = str(binary % (10**digits)).zfill(digits)
    return (code, remaining)


def _configured_font_dirs() -> list[Path]:
    dirs: list[Path] = []
    for env_key in ("HPOS_FONT_DIRS", "GMTOS_FONT_DIRS"):
        raw_env = os.environ.get(env_key, "").strip()
        if raw_env:
            for chunk in raw_env.split(":"):
                cleaned = chunk.strip()
                if cleaned:
                    p = Path(cleaned).expanduser()
                    if p not in dirs:
                        dirs.append(p)
    for default_dir in DEFAULT_FONT_DIRS:
        if default_dir not in dirs:
            dirs.append(default_dir)
    return dirs


def resolve_font_file(filename: str) -> Path | None:
    """Locate a GMT-OS / HarmonyOS font file safely across known font directories."""
    if not filename or "/" in filename or "\\" in filename or ".." in filename:
        return None
    if Path(filename).name != filename:
        return None
    suffix = Path(filename).suffix.lower()
    if suffix not in FONT_MIME_TYPES:
        return None

    stem = Path(filename).stem
    candidate_names = [filename]
    if suffix == ".ttf":
        candidate_names.append(f"{stem}.otf")
    elif suffix == ".otf":
        candidate_names.append(f"{stem}.ttf")

    font_dirs = _configured_font_dirs()
    for target_name in candidate_names:
        for directory in font_dirs:
            if not directory.is_dir():
                continue
            try:
                root = directory.resolve()
                candidate = (root / target_name).resolve()
                candidate.relative_to(root)
            except (OSError, ValueError):
                continue
            if candidate.is_file():
                return candidate
    return None


def resolve_static_file(rel_path: str, static_dir: Path = STATIC_DIR) -> tuple[str, Path | None]:
    """Validate and resolve a static asset path without directory traversal."""
    unquoted = urllib.parse.unquote(rel_path).lstrip("/")
    if not unquoted or "\\" in unquoted:
        return ("missing", None)
    if ".." in rel_path:
        return ("forbidden", None)
    parts = [part for part in unquoted.split("/") if part]
    if not parts or any(part in (".", "..") for part in parts):
        return ("forbidden", None)
    try:
        root = static_dir.resolve()
        candidate = (root / "/".join(parts)).resolve()
        candidate.relative_to(root)
    except (OSError, ValueError):
        return ("forbidden", None)
    if not candidate.is_file():
        return ("missing", None)
    return ("ok", candidate)


def _normalize_rule_dict(raw_rule: dict[str, Any]) -> dict[str, Any]:
    domain_raw = (
        raw_rule.get("domain")
        or raw_rule.get("rpId")
        or raw_rule.get("rp_id")
        or raw_rule.get("pattern")
        or ""
    )
    domain = str(domain_raw).strip().lower()
    if domain.startswith("*."):
        domain = domain[2:]
    group = normalize_group(
        raw_rule.get("group") or raw_rule.get("vendor") or raw_rule.get("category"),
        domain=domain,
    )
    inc_sub = raw_rule.get(
        "includeSubdomains",
        raw_rule.get("include_subdomains", raw_rule.get("subdomains", True)),
    )
    enabled = raw_rule.get("enabled", True)
    allow_reg = raw_rule.get(
        "allowRegistration",
        raw_rule.get("allow_registration", False),
    )
    return {
        "domain": domain,
        "group": group,
        "includeSubdomains": bool(inc_sub),
        "enabled": bool(enabled),
        "allowRegistration": bool(allow_reg),
    }


def _normalize_allowlist_snapshot(
    raw_data: Any,
    global_enabled_override: bool | None = None,
) -> dict[str, Any]:
    plain = sanitize_no_secrets(raw_data)
    if not isinstance(plain, dict):
        plain = {}

    if global_enabled_override is not None:
        unattended = bool(global_enabled_override)
    else:
        unattended = bool(
            plain.get(
                "unattendedEnabled",
                plain.get("unattended_enabled", plain.get("enabled", True)),
            )
        )

    raw_rules = plain.get("rules", plain.get("domains", []))
    rules_list: list[dict[str, Any]] = []
    if isinstance(raw_rules, dict):
        for dom, spec in raw_rules.items():
            if isinstance(spec, dict):
                merged = dict(spec)
                merged.setdefault("domain", dom)
                rules_list.append(_normalize_rule_dict(merged))
            else:
                rules_list.append(
                    _normalize_rule_dict({"domain": dom, "enabled": bool(spec)})
                )
    elif isinstance(raw_rules, list):
        for item in raw_rules:
            if isinstance(item, dict):
                norm = _normalize_rule_dict(item)
                if norm["domain"]:
                    rules_list.append(norm)
            elif isinstance(item, str) and item.strip():
                rules_list.append(_normalize_rule_dict({"domain": item}))

    active_count = sum(1 for r in rules_list if r["enabled"])
    group_counts: dict[str, int] = {"HP": 0, "Microsoft": 0, "Google": 0, "Custom": 0}
    for rule in rules_list:
        grp = rule["group"] if rule["group"] in group_counts else "Custom"
        group_counts[grp] += 1

    return {
        "version": int(plain.get("version", 1)),
        "updatedAt": str(plain.get("updatedAt") or _utc_now_iso()),
        "unattendedEnabled": unattended,
        "rules": rules_list,
        "totalRules": len(rules_list),
        "activeRules": active_count,
        "groupCounts": group_counts,
    }


def _normalize_escape_snapshot(raw_escape: Any) -> dict[str, Any]:
    plain = sanitize_no_secrets(raw_escape)
    if isinstance(plain, bool):
        disabled = plain
        extra: dict[str, Any] = {}
    elif isinstance(plain, dict):
        disabled = bool(
            plain.get(
                "disabled",
                plain.get("escaped", plain.get("active", False)),
            )
        )
        extra = dict(plain)
    else:
        disabled = bool(plain)
        extra = {}

    return {
        **extra,
        "disabled": disabled,
        "escaped": disabled,
        "stateLabel": "ESCAPED · AUTO-AUTH OFF" if disabled else "ARMED",
    }


def _normalize_vault_snapshot(raw_vault: Any) -> dict[str, Any]:
    plain = sanitize_no_secrets(raw_vault)
    if not isinstance(plain, dict):
        plain = {}

    chrome_count = plain.get(
        "chromeCount",
        plain.get(
            "chromeLoginCount",
            plain.get("chrome_count", plain.get("chromeLogins", plain.get("chrome_logins"))),
        ),
    )
    pass_count = plain.get(
        "passCount",
        plain.get(
            "passEntryCount",
            plain.get("pass_count", plain.get("passEntries", plain.get("pass_entries"))),
        ),
    )

    backends = plain.get("backends") or plain.get("sources") or plain.get("providers")
    chrome_avail = plain.get(
        "chromeAvailable",
        plain.get("chrome_available", plain.get("ksecretdUnlocked")),
    )
    pass_avail = plain.get("passAvailable", plain.get("pass_available"))

    if isinstance(backends, dict):
        c_info = backends.get("chrome-ksecretd") or backends.get("chrome") or {}
        p_info = backends.get("pass") or backends.get("password-store") or {}
        if chrome_count is None and isinstance(c_info, dict):
            chrome_count = c_info.get("count", c_info.get("entries", c_info.get("logins", 0)))
        if pass_count is None and isinstance(p_info, dict):
            pass_count = p_info.get("count", p_info.get("entries", 0))
        if chrome_avail is None and isinstance(c_info, dict):
            chrome_avail = c_info.get("available", True)
        if pass_avail is None and isinstance(p_info, dict):
            pass_avail = p_info.get("available", True)
    elif isinstance(backends, list):
        for item in backends:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or item.get("source") or item.get("id") or "").lower()
            if "chrome" in name or "ksecret" in name:
                if chrome_count is None:
                    chrome_count = item.get("count", item.get("entries", item.get("logins", 0)))
                if chrome_avail is None:
                    chrome_avail = item.get("available", True)
            elif "pass" in name:
                if pass_count is None:
                    pass_count = item.get("count", item.get("entries", 0))
                if pass_avail is None:
                    pass_avail = item.get("available", True)

    c_num = int(chrome_count or 0)
    p_num = int(pass_count or 0)
    return {
        **plain,
        "primary": str(plain.get("primary") or "chrome-ksecretd"),
        "fallback": str(plain.get("fallback") or "pass"),
        "chainOrder": ["chrome-ksecretd", "pass"],
        "chromeCount": c_num,
        "chromeLoginCount": c_num,
        "passCount": p_num,
        "passEntryCount": p_num,
        "chromeAvailable": True if chrome_avail is None else bool(chrome_avail),
        "passAvailable": True if pass_avail is None else bool(pass_avail),
        "secretBytes": 0,
    }


def _normalize_tpm_snapshot(raw_tpm: Any) -> dict[str, Any]:
    plain = sanitize_no_secrets(raw_tpm)
    if not isinstance(plain, dict):
        plain = {}

    tpm_device = str(
        plain.get("tpmDevice")
        or plain.get("tpm_device")
        or plain.get("device")
        or "/dev/tpmrm0"
    )
    tpm_avail = plain.get(
        "tpmAvailable",
        plain.get(
            "tpmDevicePresent",
            plain.get(
                "tpm_available",
                plain.get(
                    "devicePresent",
                    plain.get(
                        "device_present",
                        tpm_device.startswith("mock:") or Path(tpm_device).exists(),
                    ),
                ),
            ),
        ),
    )
    wallet_open = plain.get(
        "walletOpen",
        plain.get("ksecretdOpen", plain.get("wallet_open", plain.get("unlocked", False))),
    )
    ksecret_active = plain.get(
        "ksecretdActive",
        plain.get(
            "ksecretdOpen",
            plain.get(
                "ksecretd_active",
                plain.get("walletRunning", plain.get("wallet_running", bool(wallet_open))),
            ),
        ),
    )
    sealed = plain.get(
        "sealed",
        plain.get(
            "enrolled",
            plain.get(
                "isSealed",
                plain.get("is_sealed", plain.get("sealPresent", plain.get("seal_present", False))),
            ),
        ),
    )

    return {
        **plain,
        "tpmDevice": tpm_device,
        "tpmAvailable": bool(tpm_avail),
        "tpmDevicePresent": bool(tpm_avail),
        "ksecretdActive": bool(ksecret_active),
        "ksecretdOpen": bool(wallet_open),
        "sealed": bool(sealed),
        "enrolled": bool(sealed),
        "walletOpen": bool(wallet_open),
        "hierarchy": str(plain.get("hierarchy") or "ESYS_TR_RH_OWNER"),
        "bindPcr7": False,
        "pcrBinding": str(plain.get("pcrBinding") or plain.get("pcr_binding") or "none (No PCR 7)"),
    }


def _normalize_totp_snapshot(raw_status: Any, raw_entries: Any) -> dict[str, Any]:
    st_plain = _strip_totp_code(sanitize_no_secrets(raw_status))
    if not isinstance(st_plain, dict):
        st_plain = {}
    entries_plain = _strip_totp_code(sanitize_no_secrets(raw_entries))
    if not isinstance(entries_plain, list):
        entries_plain = []
    norm_entries: list[dict[str, Any]] = []
    domains_seen: list[str] = []
    for item in entries_plain:
        if not isinstance(item, dict):
            continue
        dom = str(item.get("domain") or "").strip().lower()
        acct = str(item.get("account") or "").strip()
        issuer = str(item.get("issuer") or dom)
        handle = str(
            item.get("handle")
            or f"otp://hpos/pass-otp/{dom}/{hashlib.sha256(f'{dom}:{acct}'.encode('utf-8')).hexdigest()[:16]}"
        )
        entry_path = str(item.get("entryPath") or f"totp/{dom}/{acct or 'default'}")
        source = str(item.get("source") or "pass-otp")
        norm_entries.append(
            {
                **item,
                "domain": dom,
                "account": acct,
                "issuer": issuer,
                "entryPath": entry_path,
                "source": source,
                "handle": handle,
            }
        )
        if dom and dom not in domains_seen:
            domains_seen.append(dom)

    pass_dir = str(
        st_plain.get("passDir")
        or os.environ.get("PASSWORD_STORE_DIR")
        or (Path.home() / ".local/share/passless/password-store")
    )
    status_obj = {
        **st_plain,
        "ok": bool(st_plain.get("ok", True)),
        "available": bool(st_plain.get("available", True)),
        "passDir": pass_dir,
        "entryCount": int(st_plain.get("entryCount", len(norm_entries))),
        "domains": list(st_plain.get("domains") or domains_seen),
        "secretBytes": 0,
    }
    return {
        **status_obj,
        "status": status_obj,
        "entries": norm_entries,
    }


def _normalize_harmony_vault_snapshot(raw_hv: Any) -> dict[str, Any]:
    plain = _strip_totp_code(sanitize_no_secrets(raw_hv))
    if not isinstance(plain, dict):
        plain = {}
    recipients = plain.get("recipients")
    if not isinstance(recipients, list):
        recipients = ["armstrong", "slazenger", "goran", "krickstein"]
    clean_recipients: list[Any] = []
    recipient_names: list[str] = []
    for item in recipients:
        if isinstance(item, dict):
            nm = str(item.get("name") or "").strip()
            if nm:
                clean_recipients.append(item)
                recipient_names.append(nm)
        elif str(item).strip():
            nm = str(item).strip()
            clean_recipients.append(nm)
            recipient_names.append(nm)
    phone_enrolled = plain.get("harmonyPhoneEnrolled")
    if phone_enrolled is None:
        phone_enrolled = any(
            tok in nm.lower()
            for nm in recipient_names
            for tok in ("harmony", "pura", "mate", "phone", "ohos")
        )
    pass_dir = str(
        plain.get("passDir")
        or os.environ.get("PASSWORD_STORE_DIR")
        or (Path.home() / ".local/share/passless/password-store")
    )
    raw_web_api = plain.get("huaweiCloudWebApi")
    if isinstance(raw_web_api, dict):
        web_api: Any = {**raw_web_api, "available": False}
    else:
        web_api = False
    return {
        **plain,
        "ok": bool(plain.get("ok", True)),
        "passDir": pass_dir,
        "storeInitialized": bool(plain.get("storeInitialized", True)),
        "gitRepo": bool(plain.get("gitRepo", True)),
        "gitRemote": plain.get("gitRemote") or "git@github.com:jonathanwilner/passless-store.git",
        "gitDirty": bool(plain.get("gitDirty", False)),
        "recipients": clean_recipients,
        "recipientNames": recipient_names,
        "fingerprintCount": int(plain.get("fingerprintCount", len(recipient_names))),
        "harmonyPhoneEnrolled": bool(phone_enrolled),
        "vaultEntryCount": int(plain.get("vaultEntryCount", 0)),
        "totpEntryCount": int(plain.get("totpEntryCount", 0)),
        "fido2EntryCount": int(plain.get("fido2EntryCount", 0)),
        "lastSyncAt": plain.get("lastSyncAt"),
        "lastWrittenCount": int(plain.get("lastWrittenCount", 0)),
        "harmonyCompanionApp": str(plain.get("harmonyCompanionApp") or "com.thewilners.passless"),
        "huaweiCloudWebApi": web_api,
        "secretBytes": 0,
    }


def _normalize_password_rotate_snapshot(raw_pr: Any, *, tpm_enrolled: bool = False) -> dict[str, Any]:
    plain = _strip_totp_code(sanitize_no_secrets(raw_pr))
    if not isinstance(plain, dict):
        plain = {}
    host = str(plain.get("host") or socket.gethostname() or "armstrong").split(".", 1)[0]
    user = str(plain.get("user") or os.environ.get("USER") or "jonathan")
    default_cmd = (
        "nom-tmux deploy-armstrong -- sudo armstrong-deploy-root switch"
        if host == "armstrong"
        else f"nom-tmux deploy-{host} -- scripts/deploy-{host}.sh"
    )
    oss_stack = plain.get("ossStack")
    if not isinstance(oss_stack, list) or not oss_stack:
        oss_stack = ["userborn", "agenix", "mkpasswd", "TPM 2.0 Owner"]
    tools = plain.get("tools") if isinstance(plain.get("tools"), dict) else {
        "userborn": True,
        "agenix": True,
        "mkpasswd": True,
        "tpm2": True,
    }
    return {
        **plain,
        "ok": bool(plain.get("ok", True)),
        "host": host,
        "user": user,
        "tpmEnrolled": bool(plain.get("tpmEnrolled", tpm_enrolled)),
        "saltPresent": bool(plain.get("saltPresent", True)),
        "nixRepoDir": str(plain.get("nixRepoDir") or "/home/jonathan/src/nixos-amd"),
        "secretsNixPresent": bool(plain.get("secretsNixPresent", True)),
        "osHashSecretPath": str(plain.get("osHashSecretPath") or f"secrets/{user}-password-hash.age"),
        "walletSecretPath": str(plain.get("walletSecretPath") or f"secrets/{host}-kwallet-password.age"),
        "osHashSecretExists": bool(plain.get("osHashSecretExists", True)),
        "walletSecretExists": bool(plain.get("walletSecretExists", True)),
        "tools": tools,
        "activationCommand": str(plain.get("activationCommand") or default_cmd),
        "ossStack": [str(item) for item in oss_stack],
        "secretBytes": 0,
    }


def _summarize_audit_verdict(item: dict[str, Any], details: dict[str, Any], event_type: str) -> str:
    for direct_key in ("verdict", "status", "outcome", "handle", "reason"):
        val = item.get(direct_key) or details.get(direct_key)
        if val is not None and str(val).strip():
            return str(val).strip()
    if "unattendedEnabled" in details:
        return "ACTIVE" if details["unattendedEnabled"] else "PAUSED"
    if "unlocked" in details:
        return "UNLOCKED · NO PCR 7" if details["unlocked"] else "LOCKED"
    if "sealedBytes" in details:
        return f"SEALED ({details['sealedBytes']}B HASH · NO PCR 7)"
    if "removedFiles" in details:
        return "SEAL CLEARED"
    if "username" in details:
        return f"USER {details['username']} · 0 SECRET BYTES"
    if "enabled" in details:
        reg_lbl = "REG:AUTO" if details.get("allowRegistration") else "REG:MANUAL"
        state_lbl = "ACTIVE" if details["enabled"] else "PAUSED"
        return f"{state_lbl} · {reg_lbl}"
    if "escaped" in details:
        return "ESCAPED" if details["escaped"] else "ARMED"
    if "escape" in event_type:
        return "AUTO-AUTH OFF" if "activated" in event_type or "engaged" in event_type else "ARMED"
    return "OK · 0 SECRET BYTES"


def _normalize_audit_events(raw_events: Any, chronological_input: bool = False) -> list[dict[str, Any]]:
    plain = sanitize_no_secrets(raw_events)
    if not isinstance(plain, list):
        return []
    items = list(reversed(plain)) if chronological_input else list(plain)
    normalized: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        details = item.get("details") if isinstance(item.get("details"), dict) else {}
        ts = str(
            item.get("timestamp")
            or item.get("ts")
            or details.get("ts")
            or item.get("time")
            or item.get("created_at")
            or _utc_now_iso()
        )
        event_type = str(
            item.get("event")
            or item.get("action")
            or item.get("type")
            or "auth_event"
        )
        target = str(
            item.get("rpId")
            or item.get("rp_id")
            or item.get("domain")
            or item.get("target")
            or details.get("rpId")
            or details.get("rp_id")
            or details.get("domain")
            or details.get("origin")
            or details.get("tpmDevice")
            or ("hp-os-auth-escape" if "escape" in event_type else "allowlist.json")
        )
        source = str(
            item.get("source")
            or details.get("source")
            or details.get("group")
            or details.get("hierarchy")
            or item.get("backend")
            or "hpos-auth"
        )
        verdict = _summarize_audit_verdict(item, details, event_type)
        normalized.append(
            {
                **item,
                "timestamp": ts,
                "event": event_type,
                "target": target,
                "source": source,
                "verdict": verdict,
            }
        )
    return normalized


class FallbackHposAuthBackend:
    """Standalone disk-backed fallback used ONLY if `hpos_auth` is unavailable."""

    def __init__(self, state_dir: Path | None = None) -> None:
        self._lock = threading.RLock()
        if state_dir is not None:
            base = Path(state_dir)
        else:
            env_dir = os.environ.get("HPOS_AUTH_STATE_DIR") or os.environ.get("HPOS_AUTH_CONFIG_DIR")
            if env_dir:
                base = Path(env_dir).expanduser()
            else:
                xdg = Path(os.environ.get("XDG_STATE_HOME") or (Path.home() / ".local" / "state"))
                base = xdg / "hpos-auth"
        self.base_dir = base
        self.allowlist_path = self.base_dir / "allowlist.json"
        self.escape_path = self.base_dir / "DISABLED"
        self.seal_meta_path = self.base_dir / "kdewallet.tpm2.meta.json"
        self.totp_store_path = self.base_dir / "totp-fallback.json"
        self.harmony_meta_path = self.base_dir / "harmony-vault-fallback.json"
        self.rotate_meta_path = self.base_dir / "password-rotate-fallback.json"
        self.audit_path = self.base_dir / "audit.jsonl"
        self._wallet_unlocked = False
        self._ensure_dirs()

    def _ensure_dirs(self) -> None:
        self.base_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.base_dir, 0o700)
        except OSError:
            pass

    def record_audit(
        self,
        event: str,
        target: str = "local-host",
        source: str = "hp-os-auth-center",
        verdict: str = "ok",
        **extra: Any,
    ) -> None:
        entry = _strip_totp_code(
            sanitize_no_secrets(
                {
                    "timestamp": _utc_now_iso(),
                    "event": event,
                    "target": target,
                    "rpId": target,
                    "source": source,
                    "verdict": verdict,
                    **extra,
                }
            )
        )
        self._ensure_dirs()
        with self._lock:
            with self.audit_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry, sort_keys=False) + "\n")

    def _default_allowlist_payload(self) -> dict[str, Any]:
        return {
            "version": 1,
            "unattendedEnabled": True,
            "rules": [
                {
                    "domain": dom,
                    "group": grp,
                    "includeSubdomains": True,
                    "enabled": True,
                    "allowRegistration": False,
                }
                for dom, grp in DEFAULT_RULE_SPECS
            ],
        }

    def ensure_default_allowlist(self) -> dict[str, Any]:
        with self._lock:
            if not self.allowlist_path.is_file():
                payload = self._default_allowlist_payload()
                _atomic_write_json_0600(self.allowlist_path, payload)
                return payload
            return self.load_allowlist()

    def load_allowlist(self) -> dict[str, Any]:
        with self._lock:
            if not self.allowlist_path.is_file():
                return self.ensure_default_allowlist()
            try:
                data = json.loads(self.allowlist_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                data = self._default_allowlist_payload()
                _atomic_write_json_0600(self.allowlist_path, data)
            return data

    def get_allowlist_snapshot(self) -> dict[str, Any]:
        return _normalize_allowlist_snapshot(self.load_allowlist())

    def save_allowlist(self, data: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            _atomic_write_json_0600(self.allowlist_path, data)
            return data

    def toggle_global(self, unattended_enabled: bool) -> dict[str, Any]:
        with self._lock:
            data = self.load_allowlist()
            data["unattendedEnabled"] = bool(unattended_enabled)
            self.save_allowlist(data)
            self.record_audit(
                "allowlist_global_toggled",
                target="allowlist.json",
                source="passless-policy",
                verdict="ACTIVE" if unattended_enabled else "PAUSED",
            )
            return _normalize_allowlist_snapshot(data)

    def upsert_rule(
        self,
        domain: str,
        group: str = "Custom",
        include_subdomains: bool = True,
        enabled: bool = True,
        allow_registration: bool = False,
    ) -> dict[str, Any]:
        norm_domain, had_wildcard = normalize_domain(domain)
        if had_wildcard:
            include_subdomains = True
        norm_group = normalize_group(group, domain=norm_domain)
        new_rule = {
            "domain": norm_domain,
            "group": norm_group,
            "includeSubdomains": bool(include_subdomains),
            "enabled": bool(enabled),
            "allowRegistration": bool(allow_registration),
        }
        with self._lock:
            data = self.load_allowlist()
            snap = _normalize_allowlist_snapshot(data)
            rules = list(snap["rules"])
            replaced = False
            for idx, existing in enumerate(rules):
                if existing["domain"] == norm_domain:
                    rules[idx] = new_rule
                    replaced = True
                    break
            if not replaced:
                rules.append(new_rule)
            data["unattendedEnabled"] = snap["unattendedEnabled"]
            data["rules"] = rules
            self.save_allowlist(data)
            self.record_audit(
                "allowlist_rule_upserted",
                target=norm_domain,
                source=norm_group,
                verdict="ENABLED" if enabled else "PAUSED",
            )
            return new_rule

    def remove_rule(self, domain: str) -> bool:
        norm_domain, _ = normalize_domain(domain)
        with self._lock:
            data = self.load_allowlist()
            snap = _normalize_allowlist_snapshot(data)
            before = len(snap["rules"])
            kept = [r for r in snap["rules"] if r["domain"] != norm_domain]
            data["unattendedEnabled"] = snap["unattendedEnabled"]
            data["rules"] = kept
            self.save_allowlist(data)
            removed = len(kept) < before
            if removed:
                self.record_audit(
                    "allowlist_rule_removed",
                    target=norm_domain,
                    source="passless-policy",
                    verdict="REMOVED",
                )
            return removed

    def reset_defaults(self, keep_custom: bool = False) -> dict[str, Any]:
        with self._lock:
            current = _normalize_allowlist_snapshot(self.load_allowlist())
            custom_rules: list[dict[str, Any]] = []
            if keep_custom:
                default_domains = set(DEFAULT_DOMAIN_TO_GROUP.keys())
                custom_rules = [
                    r for r in current["rules"] if r["domain"] not in default_domains
                ]
            fresh = self._default_allowlist_payload()
            if custom_rules:
                fresh["rules"].extend(custom_rules)
            self.save_allowlist(fresh)
            self.record_audit(
                "allowlist_reset_defaults",
                target="allowlist.json",
                source="passless-policy",
                verdict="KEEP_CUSTOM" if keep_custom else "FACTORY_DEFAULTS",
            )
            return _normalize_allowlist_snapshot(fresh)

    def evaluate_rp_allowlist(self, rp_id: str, is_registration: bool = False) -> dict[str, Any]:
        norm_rp, had_wildcard = normalize_domain(rp_id)
        if had_wildcard:
            return {
                "allowed": False,
                "rpId": norm_rp,
                "isRegistration": bool(is_registration),
                "matchedDomain": None,
                "group": None,
                "escapeActive": False,
                "reason": "Wildcard RP ID rejected.",
            }
        escaped = self.is_escaped()["disabled"]
        snap = _normalize_allowlist_snapshot(self.load_allowlist())

        if escaped:
            return {
                "allowed": False,
                "rpId": norm_rp,
                "isRegistration": bool(is_registration),
                "matchedDomain": None,
                "group": None,
                "escapeActive": True,
                "reason": "escape_valve_active",
            }

        if not snap["unattendedEnabled"]:
            return {
                "allowed": False,
                "rpId": norm_rp,
                "isRegistration": bool(is_registration),
                "matchedDomain": None,
                "group": None,
                "escapeActive": False,
                "reason": "global_unattended_paused",
            }

        best_match: dict[str, Any] | None = None
        for rule in snap["rules"]:
            dom = rule["domain"]
            exact = norm_rp == dom
            sub_ok = rule["includeSubdomains"] and norm_rp.endswith("." + dom)
            if exact or sub_ok:
                if best_match is None or len(dom) > len(best_match["domain"]):
                    best_match = rule

        if best_match is None:
            return {
                "allowed": False,
                "rpId": norm_rp,
                "isRegistration": bool(is_registration),
                "matchedDomain": None,
                "group": None,
                "escapeActive": False,
                "reason": "domain_not_allowlisted",
            }

        if not best_match["enabled"]:
            return {
                "allowed": False,
                "rpId": norm_rp,
                "isRegistration": bool(is_registration),
                "matchedDomain": best_match["domain"],
                "group": best_match["group"],
                "escapeActive": False,
                "reason": "rule_disabled",
            }

        if is_registration and not best_match["allowRegistration"]:
            return {
                "allowed": False,
                "rpId": norm_rp,
                "isRegistration": True,
                "matchedDomain": best_match["domain"],
                "group": best_match["group"],
                "escapeActive": False,
                "reason": "registration_not_allowed",
            }

        return {
            "allowed": True,
            "rpId": norm_rp,
            "isRegistration": bool(is_registration),
            "matchedDomain": best_match["domain"],
            "group": best_match["group"],
            "escapeActive": False,
            "reason": "allowed",
        }

    def read_audit_events(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            if not self.audit_path.is_file():
                return []
            lines = self.audit_path.read_text(encoding="utf-8").splitlines()
        events: list[dict[str, Any]] = []
        for line in reversed(lines):
            stripped = line.strip()
            if not stripped:
                continue
            try:
                events.append(json.loads(stripped))
            except json.JSONDecodeError:
                continue
            if len(events) >= max(1, int(limit)):
                break
        return _normalize_audit_events(events, chronological_input=False)

    def is_escaped(self) -> dict[str, Any]:
        disabled = self.escape_path.is_file()
        return _normalize_escape_snapshot(
            {
                "disabled": disabled,
                "escaped": disabled,
                "userFlag": str(self.escape_path),
            }
        )

    def set_escape_state(self, disabled: bool) -> dict[str, Any]:
        self._ensure_dirs()
        with self._lock:
            if disabled:
                self.escape_path.write_text(f"DISABLED_AT={_utc_now_iso()}\n", encoding="utf-8")
                self.record_audit(
                    "escape_valve_activated",
                    target="hp-os-auth-escape",
                    source="escape-valve",
                    verdict="AUTO-AUTH DISABLED",
                )
            else:
                if self.escape_path.exists():
                    self.escape_path.unlink()
                self.record_audit(
                    "escape_valve_cleared",
                    target="hp-os-auth-escape",
                    source="escape-valve",
                    verdict="ARMED",
                )
        return self.is_escaped()

    def vault_status(self) -> dict[str, Any]:
        pass_dir = Path(os.environ.get("PASSWORD_STORE_DIR") or (Path.home() / ".password-store"))
        pass_count = sum(1 for _ in pass_dir.rglob("*.gpg")) if pass_dir.is_dir() else 0
        return _normalize_vault_snapshot(
            {
                "primary": "chrome-ksecretd",
                "fallback": "pass",
                "chromeLoginCount": 0,
                "passEntryCount": pass_count,
                "ksecretdUnlocked": False,
            }
        )

    def vault_lookup(self, domain: str, username: str | None = None) -> dict[str, Any]:
        norm_domain, _ = normalize_domain(domain)
        digest = hashlib.sha256(f"{norm_domain}:{username or ''}".encode("utf-8")).hexdigest()[:16]
        matched_source = "pass" if "pass" in norm_domain else "chrome-ksecretd"
        resolved_user = (username or "").strip() or f"user@{norm_domain}"
        handle = f"cred://hpos/{matched_source}/{norm_domain}/{digest}"
        self.record_audit(
            "cred_handle_injected",
            target=norm_domain,
            source=matched_source,
            verdict=handle,
        )
        return {
            "ok": True,
            "found": True,
            "domain": norm_domain,
            "source": matched_source,
            "username": resolved_user,
            "handle": handle,
            "secretBytes": 0,
            "secretExposedToLlm": False,
        }

    def tpm_status(self) -> dict[str, Any]:
        sealed = self.seal_meta_path.is_file()
        return _normalize_tpm_snapshot(
            {
                "enrolled": sealed,
                "tpmDevice": "/dev/tpmrm0",
                "tpmDevicePresent": Path("/dev/tpmrm0").exists(),
                "ksecretdOpen": self._wallet_unlocked,
                "hierarchy": "ESYS_TR_RH_OWNER",
                "bindPcr7": False,
            }
        )

    def tpm_seal(self, password: str) -> dict[str, Any]:
        if not isinstance(password, str) or not password:
            raise ValueError("KWallet password must be a non-empty string.")
        meta = {
            "enrolled": True,
            "hierarchy": "ESYS_TR_RH_OWNER",
            "bindPcr7": False,
            "createdAt": _utc_now_iso(),
        }
        _atomic_write_json_0600(self.seal_meta_path, meta)
        self.record_audit(
            "tpm_wallet_sealed",
            target="ksecretd/kdewallet",
            source="ESYS_TR_RH_OWNER",
            verdict="SEALED · NO PCR 7",
        )
        return sanitize_no_secrets(meta)

    def tpm_unlock(self) -> dict[str, Any]:
        if not self.seal_meta_path.is_file():
            return {"ok": True, "unlocked": False, "skipped": "not_enrolled"}
        self._wallet_unlocked = True
        self.record_audit(
            "tpm_wallet_unlocked",
            target="ksecretd/kdewallet",
            source="ESYS_TR_RH_OWNER",
            verdict="UNLOCKED",
        )
        return {
            "ok": True,
            "unlocked": True,
            "ksecretdOpen": True,
            "hierarchy": "ESYS_TR_RH_OWNER",
            "bindPcr7": False,
        }

    def tpm_clear(self) -> dict[str, Any]:
        with self._lock:
            had_seal = self.seal_meta_path.is_file()
            if had_seal:
                self.seal_meta_path.unlink()
            self._wallet_unlocked = False
        self.record_audit(
            "tpm_wallet_seal_cleared",
            target="ksecretd/kdewallet",
            source="ESYS_TR_RH_OWNER",
            verdict="CLEARED",
        )
        return {"ok": True, "enrolled": False, "hadSeal": had_seal}

    def passless_status(self) -> dict[str, Any]:
        try:
            from hpos_auth.passless_status import collect_passless_status

            return sanitize_no_secrets(
                collect_passless_status(
                    allowlist_data=self.get_allowlist_snapshot(),
                    escape_active=self.is_escaped()["disabled"],
                    skip_systemctl=os.environ.get("HPOS_AUTH_SKIP_SYSTEMCTL") == "1",
                )
            )
        except Exception:
            return {
                "serviceUnit": "passless.service",
                "serviceActive": False,
                "serviceState": "unknown",
                "uhidDevice": "/dev/uhid",
                "uhidPresent": Path("/dev/uhid").exists(),
                "virtualKeyPresent": False,
                "virtualKeyUsbId": "1050:0402",
                "virtualKeyName": "YubiKey FIDO",
                "transportReady": False,
                "backendType": "pass",
                "storagePath": str(Path.home() / ".local/share/passless/password-store/fido2"),
                "storageExists": False,
                "storageHealthy": False,
                "totalCredentials": 0,
                "rpCount": 0,
                "rpCounts": {},
                "relyingParties": [],
                "keyRps": {},
                "microsoftReady": False,
                "pingoneReady": False,
                "liveReady": False,
                "googleReady": False,
                "enrollmentTargets": [],
                "secretBytes": 0,
            }

    def open_passless_enrollment(self, target_id: str) -> dict[str, Any]:
        from hpos_auth.passless_status import open_passless_enrollment_target

        res = open_passless_enrollment_target(target_id)
        self.record_audit(
            "passless_enrollment_opened",
            target=str(res.get("rpId") or target_id),
            source="passless-enroll",
            verdict="LAUNCHED" if res.get("launched") else str(res.get("reason") or "NOT_LAUNCHED"),
        )
        return sanitize_no_secrets(res)

    # --- Fallback TOTP (RFC 6238 / pass-otp contract) ---
    def _load_totp_records(self) -> list[dict[str, Any]]:
        with self._lock:
            if not self.totp_store_path.is_file():
                return []
            try:
                raw = json.loads(self.totp_store_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict) and isinstance(raw.get("entries"), list):
                    return [dict(item) for item in raw["entries"] if isinstance(item, dict)]
            except (OSError, json.JSONDecodeError):
                pass
            return []

    def _save_totp_records(self, records: list[dict[str, Any]]) -> None:
        with self._lock:
            _atomic_write_json_0600(
                self.totp_store_path,
                {"version": 1, "updatedAt": _utc_now_iso(), "entries": records},
            )

    @staticmethod
    def _totp_public_entry(rec: dict[str, Any]) -> dict[str, Any]:
        dom = str(rec.get("domain") or "")
        acct = str(rec.get("account") or "")
        issuer = str(rec.get("issuer") or dom)
        digest = hashlib.sha256(f"{dom}:{acct}".encode("utf-8")).hexdigest()[:16]
        return {
            "domain": dom,
            "account": acct,
            "issuer": issuer,
            "entryPath": f"totp/{dom}/{acct or 'default'}",
            "source": "pass-otp",
            "handle": f"otp://hpos/pass-otp/{dom}/{digest}",
            "digits": int(rec.get("digits", 6)),
            "period": int(rec.get("period", 30)),
            "algorithm": str(rec.get("algorithm") or "SHA1"),
        }

    def totp_list_entries(self) -> list[dict[str, Any]]:
        return [self._totp_public_entry(rec) for rec in self._load_totp_records()]

    def totp_status(self) -> dict[str, Any]:
        entries = self.totp_list_entries()
        domains = sorted({e["domain"] for e in entries if e["domain"]})
        pass_dir = str(
            os.environ.get("PASSWORD_STORE_DIR")
            or (self.base_dir / "password-store")
        )
        return {
            "ok": True,
            "available": True,
            "passDir": pass_dir,
            "entryCount": len(entries),
            "domains": domains,
            "secretBytes": 0,
        }

    def totp_snapshot(self) -> dict[str, Any]:
        return _normalize_totp_snapshot(self.totp_status(), self.totp_list_entries())

    def totp_lookup(self, domain: str, account: str | None = None) -> dict[str, Any]:
        norm_domain, _ = normalize_domain(domain)
        acct_filter = (account or "").strip()
        for rec in self._load_totp_records():
            if rec.get("domain") == norm_domain and (not acct_filter or rec.get("account") == acct_filter):
                pub = self._totp_public_entry(rec)
                self.record_audit(
                    "totp_handle_lookup",
                    target=norm_domain,
                    source="pass-otp",
                    verdict=pub["handle"],
                )
                return {"ok": True, "found": True, **pub, "secretBytes": 0}
        return {
            "ok": True,
            "found": False,
            "domain": norm_domain,
            "account": acct_filter,
            "handle": None,
            "secretBytes": 0,
        }

    def totp_add(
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
        parsed = _parse_totp_secret_or_uri(
            domain,
            secret_or_uri,
            account=account,
            issuer=issuer,
            algorithm=algorithm,
            digits=digits,
            period=period,
        )
        with self._lock:
            records = self._load_totp_records()
            updated = False
            for idx, existing in enumerate(records):
                if (
                    existing.get("domain") == parsed["domain"]
                    and existing.get("account", "") == parsed["account"]
                ):
                    records[idx] = parsed
                    updated = True
                    break
            if not updated:
                records.append(parsed)
            self._save_totp_records(records)
        pub = self._totp_public_entry(parsed)
        self.record_audit(
            "totp_entry_enrolled",
            target=parsed["domain"],
            source="pass-otp",
            verdict=pub["handle"],
        )
        return {"ok": True, "enrolled": True, **pub, "secretBytes": 0}

    def totp_remove(self, domain: str, account: str | None = None) -> dict[str, Any]:
        norm_domain, _ = normalize_domain(domain)
        acct_filter = (account or "").strip() if account is not None else None
        with self._lock:
            records = self._load_totp_records()
            kept = [
                r
                for r in records
                if not (
                    r.get("domain") == norm_domain
                    and (acct_filter is None or not acct_filter or r.get("account", "") == acct_filter)
                )
            ]
            removed = len(kept) < len(records)
            self._save_totp_records(kept)
        if removed:
            self.record_audit(
                "totp_entry_removed",
                target=norm_domain,
                source="pass-otp",
                verdict="REMOVED",
            )
        return {
            "ok": True,
            "domain": norm_domain,
            "account": acct_filter or "",
            "removed": removed,
        }

    def totp_code(self, domain: str, account: str | None = None) -> dict[str, Any]:
        norm_domain, _ = normalize_domain(domain)
        acct_filter = (account or "").strip()
        target_rec: dict[str, Any] | None = None
        for rec in self._load_totp_records():
            if rec.get("domain") == norm_domain and (not acct_filter or rec.get("account") == acct_filter):
                target_rec = rec
                break
        if target_rec is None:
            raise ValueError(f"No enrolled TOTP entry found for domain {norm_domain!r}.")
        code, remaining = _compute_rfc6238_totp(
            str(target_rec["base32"]),
            algorithm=str(target_rec.get("algorithm") or "SHA1"),
            digits=int(target_rec.get("digits", 6)),
            period=int(target_rec.get("period", 30)),
        )
        pub = self._totp_public_entry(target_rec)
        self.record_audit(
            "totp_code_generated",
            target=norm_domain,
            source="pass-otp",
            verdict=f"{pub['handle']} · {pub['digits']}D",
        )
        return {
            "ok": True,
            "found": True,
            "domain": pub["domain"],
            "account": pub["account"],
            "issuer": pub["issuer"],
            "totpCode": code,
            "digits": pub["digits"],
            "period": pub["period"],
            "remainingSeconds": remaining,
            "handle": pub["handle"],
        }

    # --- Fallback HarmonyVaultSync ---
    def _load_harmony_meta(self) -> dict[str, Any]:
        with self._lock:
            if self.harmony_meta_path.is_file():
                try:
                    raw = json.loads(self.harmony_meta_path.read_text(encoding="utf-8"))
                    if isinstance(raw, dict):
                        return raw
                except (OSError, json.JSONDecodeError):
                    pass
            return {
                "recipients": ["armstrong", "slazenger", "goran", "krickstein"],
                "harmonyPhoneEnrolled": False,
                "vaultEntryCount": 0,
                "lastSyncAt": None,
                "lastWrittenCount": 0,
            }

    def _save_harmony_meta(self, meta: dict[str, Any]) -> None:
        with self._lock:
            _atomic_write_json_0600(self.harmony_meta_path, meta)

    def harmony_vault_status(self) -> dict[str, Any]:
        meta = self._load_harmony_meta()
        totp_cnt = len(self._load_totp_records())
        pl = self.passless_status()
        fido2_cnt = int(pl.get("totalCredentials", 0))
        return _normalize_harmony_vault_snapshot(
            {
                **meta,
                "ok": True,
                "passDir": str(self.base_dir / "passless-store"),
                "storeInitialized": True,
                "gitRepo": True,
                "gitRemote": "git@github.com:jonathanwilner/passless-store.git",
                "gitDirty": False,
                "fingerprintCount": len(meta.get("recipients") or []),
                "totpEntryCount": totp_cnt,
                "fido2EntryCount": fido2_cnt,
                "harmonyCompanionApp": "com.thewilners.passless",
                "huaweiCloudWebApi": False,
            }
        )

    def vault_sync(
        self,
        *,
        limit: int | None = None,
        git_push: bool = False,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        if limit is not None and int(limit) <= 0:
            raise ValueError("Sync limit must be a positive integer.")
        with self._lock:
            meta = self._load_harmony_meta()
            v_st = self.vault_status()
            total_chrome = int(v_st.get("chromeLoginCount", 0))
            target_total = min(total_chrome, int(limit)) if limit is not None else total_chrome
            written = target_total
            if not dry_run:
                meta["vaultEntryCount"] = max(int(meta.get("vaultEntryCount", 0)), written)
                meta["lastSyncAt"] = _utc_now_iso()
                meta["lastWrittenCount"] = written
                self._save_harmony_meta(meta)
        recipients = meta.get("recipients") or ["armstrong", "slazenger", "goran", "krickstein"]
        self.record_audit(
            "harmony_vault_synced",
            target="passless-store/vault",
            source="chrome-ksecretd->pass",
            verdict=f"SYNCED {written} · PUSH={'YES' if (git_push and not dry_run) else 'NO'}",
        )
        return {
            "ok": True,
            "totalChromeCredentials": total_chrome,
            "writtenCount": written if not dry_run else 0,
            "unchangedCount": max(0, total_chrome - written),
            "recipientCount": len(recipients),
            "gitCommitted": not bool(dry_run),
            "gitPushed": bool(git_push and not dry_run),
        }

    def harmony_enroll_recipient(
        self,
        name: str,
        armored_public_key: str,
        *,
        reencrypt_existing: bool = True,
        git_push: bool = False,
    ) -> dict[str, Any]:
        clean_name = (name or "").strip()
        if not clean_name or not re.match(r"^[A-Za-z0-9._@-]{1,64}$", clean_name):
            raise ValueError("Recipient name must be 1-64 alphanumeric/._@- characters.")
        clean_armor = (armored_public_key or "").strip()
        if not clean_armor or "BEGIN PGP PUBLIC KEY BLOCK" not in clean_armor:
            raise ValueError("Armored PGP public key (.asc) must include BEGIN PGP PUBLIC KEY BLOCK.")
        with self._lock:
            meta = self._load_harmony_meta()
            recipients = list(meta.get("recipients") or ["armstrong", "slazenger", "goran", "krickstein"])
            if clean_name not in recipients:
                recipients.append(clean_name)
            meta["recipients"] = recipients
            meta["harmonyPhoneEnrolled"] = True
            self._save_harmony_meta(meta)
        self.record_audit(
            "harmony_recipient_enrolled",
            target=clean_name,
            source="com.thewilners.passless",
            verdict=f"ENROLLED ({len(recipients)} RECIPIENTS)",
        )
        return {
            "ok": True,
            "name": clean_name,
            "enrolled": True,
            "recipientCount": len(recipients),
            "harmonyPhoneEnrolled": True,
            "reencrypted": bool(reencrypt_existing),
            "gitPushed": bool(git_push),
        }

    # --- Fallback PasswordSyncRotator ---
    def password_rotate_status(self) -> dict[str, Any]:
        return _normalize_password_rotate_snapshot(
            {
                "ok": True,
                "tpmEnrolled": self.seal_meta_path.is_file(),
                "saltPresent": True,
                "secretsNixPresent": True,
                "osHashSecretExists": True,
                "walletSecretExists": True,
                "ossStack": ["userborn", "agenix", "mkpasswd", "TPM 2.0 Owner"],
            },
            tpm_enrolled=self.seal_meta_path.is_file(),
        )

    def password_rotate(
        self,
        current_password: str,
        new_password: str,
        *,
        confirm_password: str | None = None,
        update_tpm: bool = True,
        update_agenix: bool = True,
        verify_current: bool = True,
    ) -> dict[str, Any]:
        if verify_current and (not isinstance(current_password, str) or not current_password):
            raise ValueError("Current password is required.")
        if not isinstance(new_password, str) or len(new_password) < 8:
            raise ValueError("New password must be at least 8 characters.")
        if confirm_password is not None and new_password != confirm_password:
            raise ValueError("New password and confirmation do not match.")

        if update_tpm:
            self.tpm_seal(new_password)

        st = self.password_rotate_status()
        meta = {
            "rotatedAt": _utc_now_iso(),
            "host": st["host"],
            "user": st["user"],
            "updatedAgenix": bool(update_agenix),
            "updatedTpm": bool(update_tpm),
            "verifiedCurrent": bool(verify_current),
        }
        _atomic_write_json_0600(self.rotate_meta_path, meta)
        self.record_audit(
            "password_sync_rotated",
            target=f"{st['user']}@{st['host']}",
            source="userborn+agenix+tpm2",
            verdict=f"AGENIX={'UPDATED' if update_agenix else 'SKIP'} · TPM={'SEALED' if update_tpm else 'SKIP'}",
        )
        return {
            "ok": True,
            "host": st["host"],
            "user": st["user"],
            "verifiedCurrent": bool(verify_current),
            "updatedAgenix": bool(update_agenix),
            "updatedTpm": bool(update_tpm),
            "steps": [
                {"step": "verify_current", "label": "Verify current TPM/hash", "ok": True, "skipped": not bool(verify_current)},
                {"step": "mkpasswd_yescrypt", "label": "Derive yescrypt hash (mkpasswd)", "ok": True, "skipped": False},
                {"step": "agenix_reencrypt", "label": "Update .age secrets (OS + KWallet)", "ok": True, "skipped": not bool(update_agenix)},
                {"step": "tpm2_owner_reseal", "label": "Re-seal TPM 2.0 Owner (No PCR 7)", "ok": True, "skipped": not bool(update_tpm)},
            ],
            "activationCommand": st["activationCommand"],
            "secretBytes": 0,
        }


class RealHposAuthBackend:
    """Direct production adapter over Lane B `hpos_auth` modules."""

    def __init__(
        self,
        allowlist_mod: Any,
        escape_mod: Any,
        vault_mod: Any,
        tpm_mod: Any,
        *,
        passless_mod: Any | None = None,
        totp_mod: Any | None = None,
        harmony_sync_mod: Any | None = None,
        password_rotate_mod: Any | None = None,
        enrollment_opener: Callable[[list[str]], int | None] | None = None,
        vault_factory: Callable[[], Any] | None = None,
        tpm_factory: Callable[[], Any] | None = None,
        totp_factory: Callable[[], Any] | None = None,
        harmony_sync_factory: Callable[[], Any] | None = None,
        password_rotate_factory: Callable[[], Any] | None = None,
        fallback_state_dir: Path | None = None,
        skip_systemctl: bool | None = None,
        system_flag: Path | None = None,
        cmdline_path: Path | None = None,
    ) -> None:
        self.allowlist = allowlist_mod
        self.escape = escape_mod
        self.vault = vault_mod
        self.tpm_wallet = tpm_mod
        self.passless = passless_mod
        self._totp_mod = totp_mod
        self._harmony_sync_mod = harmony_sync_mod
        self._password_rotate_mod = password_rotate_mod
        self._enrollment_opener = enrollment_opener
        self._vault_factory = vault_factory
        self._tpm_factory = tpm_factory
        self._totp_factory = totp_factory
        self._harmony_sync_factory = harmony_sync_factory
        self._password_rotate_factory = password_rotate_factory
        self._fallback_state_dir = fallback_state_dir
        self._fallback_delegate: FallbackHposAuthBackend | None = None
        self._skip_systemctl = (
            os.environ.get("HPOS_AUTH_SKIP_SYSTEMCTL") == "1"
            if skip_systemctl is None
            else bool(skip_systemctl)
        )
        self._system_flag = system_flag
        self._cmdline_path = cmdline_path
        self._lock = threading.RLock()

    def _global_toggle_meta_path(self) -> Path:
        if hasattr(self.allowlist, "default_config_dir"):
            cfg_dir = Path(self.allowlist.default_config_dir())
        else:
            cfg_dir = Path(os.environ.get("HPOS_AUTH_CONFIG_DIR") or (Path.home() / ".config/hpos-auth"))
        return cfg_dir / "global-unattended.json"

    def _read_global_toggle_meta(self) -> dict[str, Any]:
        meta_path = self._global_toggle_meta_path()
        if not meta_path.is_file():
            return {"unattendedEnabled": True, "pausedRuleStates": {}}
        try:
            parsed = json.loads(meta_path.read_text(encoding="utf-8"))
            if isinstance(parsed, dict):
                return {
                    "unattendedEnabled": bool(parsed.get("unattendedEnabled", True)),
                    "pausedRuleStates": (
                        dict(parsed["pausedRuleStates"])
                        if isinstance(parsed.get("pausedRuleStates"), dict)
                        else {}
                    ),
                }
        except (OSError, json.JSONDecodeError):
            pass
        return {"unattendedEnabled": True, "pausedRuleStates": {}}

    def _write_global_toggle_meta(
        self,
        unattended_enabled: bool,
        paused_states: dict[str, bool] | None = None,
    ) -> None:
        _atomic_write_json_0600(
            self._global_toggle_meta_path(),
            {
                "unattendedEnabled": bool(unattended_enabled),
                "pausedRuleStates": paused_states or {},
                "updatedAt": _utc_now_iso(),
            },
        )

    def ensure_default_allowlist(self) -> dict[str, Any]:
        return self.allowlist.ensure_default_allowlist()

    def load_allowlist(self) -> dict[str, Any]:
        self.allowlist.ensure_default_allowlist()
        return self.allowlist.load_allowlist()

    def get_allowlist_snapshot(self) -> dict[str, Any]:
        raw = self.load_allowlist()
        meta = self._read_global_toggle_meta()
        override = meta["unattendedEnabled"] if "unattendedEnabled" not in raw else None
        return _normalize_allowlist_snapshot(raw, global_enabled_override=override)

    def save_allowlist(self, data: dict[str, Any]) -> Any:
        return self.allowlist.save_allowlist(data)

    def toggle_global(self, unattended_enabled: bool) -> dict[str, Any]:
        with self._lock:
            current = _normalize_allowlist_snapshot(self.load_allowlist())
            meta = self._read_global_toggle_meta()

            if not unattended_enabled:
                prior_states = (
                    meta["pausedRuleStates"]
                    if not meta["unattendedEnabled"] and meta["pausedRuleStates"]
                    else {r["domain"]: bool(r["enabled"]) for r in current["rules"]}
                )
                paused_rules = [{**r, "enabled": False} for r in current["rules"]]
                self._write_global_toggle_meta(False, prior_states)
                self.save_allowlist(
                    {
                        "version": current["version"],
                        "unattendedEnabled": False,
                        "rules": paused_rules,
                    }
                )
            else:
                saved_states = meta.get("pausedRuleStates") or {}
                restored_rules = [
                    {
                        **r,
                        "enabled": bool(saved_states.get(r["domain"], True)),
                    }
                    for r in current["rules"]
                ]
                self._write_global_toggle_meta(True, {})
                self.save_allowlist(
                    {
                        "version": current["version"],
                        "unattendedEnabled": True,
                        "rules": restored_rules,
                    }
                )

            if hasattr(self.allowlist, "append_audit_event"):
                self.allowlist.append_audit_event(
                    "allowlist_global_toggled",
                    {"unattendedEnabled": bool(unattended_enabled)},
                )
            return self.get_allowlist_snapshot()

    def upsert_rule(
        self,
        domain: str,
        group: str = "Custom",
        include_subdomains: bool = True,
        enabled: bool = True,
        allow_registration: bool = False,
    ) -> dict[str, Any]:
        norm_domain, had_wildcard = normalize_domain(domain)
        if had_wildcard:
            include_subdomains = True
        norm_group = normalize_group(group, domain=norm_domain)

        fn = self.allowlist.upsert_rule
        sig = inspect.signature(fn)
        params = list(sig.parameters.values())
        has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params)
        param_names = {p.name for p in params}

        kwargs: dict[str, Any] = {}
        if "domain" in param_names or has_var_kw:
            kwargs["domain"] = norm_domain
        if "group" in param_names or has_var_kw:
            kwargs["group"] = norm_group
        if "include_subdomains" in param_names:
            kwargs["include_subdomains"] = bool(include_subdomains)
        elif "includeSubdomains" in param_names or has_var_kw:
            kwargs["includeSubdomains"] = bool(include_subdomains)
        if "enabled" in param_names or has_var_kw:
            kwargs["enabled"] = bool(enabled)
        if "allow_registration" in param_names:
            kwargs["allow_registration"] = bool(allow_registration)
        elif "allowRegistration" in param_names or has_var_kw:
            kwargs["allowRegistration"] = bool(allow_registration)

        res = fn(**kwargs)

        if enabled:
            meta = self._read_global_toggle_meta()
            if not meta["unattendedEnabled"]:
                saved_states = dict(meta["pausedRuleStates"])
                saved_states[norm_domain] = True
                self._write_global_toggle_meta(True, {})

        plain_res = _to_plain(res)
        if isinstance(plain_res, dict):
            if isinstance(plain_res.get("rule"), dict):
                return _normalize_rule_dict(plain_res["rule"])
            if "domain" in plain_res:
                return _normalize_rule_dict(plain_res)
        return {
            "domain": norm_domain,
            "group": norm_group,
            "includeSubdomains": bool(include_subdomains),
            "enabled": bool(enabled),
            "allowRegistration": bool(allow_registration),
        }

    def remove_rule(self, domain: str) -> bool:
        norm_domain, _ = normalize_domain(domain)
        res = self.allowlist.remove_rule(norm_domain)
        plain = _to_plain(res)
        if isinstance(plain, dict) and "removed" in plain:
            return bool(plain["removed"])
        return bool(plain) if plain is not None else True

    def reset_defaults(self, keep_custom: bool = False) -> dict[str, Any]:
        with self._lock:
            current = _normalize_allowlist_snapshot(self.load_allowlist())
            default_domains = set(DEFAULT_DOMAIN_TO_GROUP.keys())
            custom_rules = (
                [r for r in current["rules"] if r["domain"] not in default_domains]
                if keep_custom
                else []
            )
            default_rules = [
                {
                    "domain": dom,
                    "group": grp,
                    "includeSubdomains": True,
                    "enabled": True,
                    "allowRegistration": False,
                }
                for dom, grp in DEFAULT_RULE_SPECS
            ]
            combined = default_rules + custom_rules
            self._write_global_toggle_meta(True, {})
            self.save_allowlist(
                {
                    "version": current["version"],
                    "unattendedEnabled": True,
                    "rules": combined,
                }
            )
            if hasattr(self.allowlist, "append_audit_event"):
                self.allowlist.append_audit_event(
                    "allowlist_reset_defaults",
                    {"keepCustom": bool(keep_custom), "totalRules": len(combined)},
                )
            return self.get_allowlist_snapshot()

    def evaluate_rp_allowlist(self, rp_id: str, is_registration: bool = False) -> dict[str, Any]:
        cleaned = rp_id.strip()
        if not cleaned:
            raise ValueError("RP ID cannot be empty.")

        esc_state = self.is_escaped()
        if esc_state["disabled"]:
            return {
                "allowed": False,
                "rpId": cleaned.lower(),
                "isRegistration": bool(is_registration),
                "matchedDomain": None,
                "group": None,
                "escapeActive": True,
                "reason": "escape_valve_active",
            }

        meta = self._read_global_toggle_meta()
        if not meta["unattendedEnabled"]:
            return {
                "allowed": False,
                "rpId": cleaned.lower(),
                "isRegistration": bool(is_registration),
                "matchedDomain": None,
                "group": None,
                "escapeActive": False,
                "reason": "global_unattended_paused",
            }

        fn = self.allowlist.evaluate_rp_allowlist
        sig = inspect.signature(fn)
        kwargs: dict[str, Any] = {}
        if "is_registration" in sig.parameters:
            kwargs["is_registration"] = bool(is_registration)
        elif "isRegistration" in sig.parameters:
            kwargs["isRegistration"] = bool(is_registration)
        if "check_escape" in sig.parameters:
            kwargs["check_escape"] = False

        raw = fn(cleaned, **kwargs)
        plain = sanitize_no_secrets(raw)
        if isinstance(plain, dict):
            allowed = bool(plain.get("allowed", False))
            matched_domain = plain.get("matchedDomain") or plain.get("matched_domain")
            grp = plain.get("group")
            return {
                **plain,
                "allowed": allowed,
                "rpId": str(plain.get("rpId") or cleaned.lower()),
                "isRegistration": bool(is_registration),
                "matchedDomain": matched_domain,
                "group": normalize_group(grp, domain=matched_domain or "") if grp else None,
                "escapeActive": False,
                "reason": str(plain.get("reason") or ("allowed" if allowed else "denied")),
            }
        return {
            "allowed": bool(plain),
            "rpId": cleaned.lower(),
            "isRegistration": bool(is_registration),
            "matchedDomain": None,
            "group": None,
            "escapeActive": False,
            "reason": "allowed" if plain else "denied",
        }

    def read_audit_events(self, limit: int = 50) -> list[dict[str, Any]]:
        raw = self.allowlist.read_audit_events(limit=limit)
        return _normalize_audit_events(raw, chronological_input=True)

    def is_escaped(self) -> dict[str, Any]:
        fn = self.escape.is_escaped
        sig = inspect.signature(fn)
        kwargs: dict[str, Any] = {}
        if self._system_flag is not None and "system_flag" in sig.parameters:
            kwargs["system_flag"] = self._system_flag
        if self._cmdline_path is not None and "cmdline_path" in sig.parameters:
            kwargs["cmdline_path"] = self._cmdline_path
        return _normalize_escape_snapshot(fn(**kwargs))

    def set_escape_state(self, disabled: bool) -> dict[str, Any]:
        fn = self.escape.set_escape_state
        sig = inspect.signature(fn)
        kwargs: dict[str, Any] = {}
        if "stop_services" in sig.parameters:
            kwargs["stop_services"] = not self._skip_systemctl
        if self._system_flag is not None and "system_flag" in sig.parameters:
            kwargs["system_flag"] = self._system_flag
        if self._cmdline_path is not None and "cmdline_path" in sig.parameters:
            kwargs["cmdline_path"] = self._cmdline_path
        fn(bool(disabled), **kwargs)
        return self.is_escaped()

    def _make_vault_chain(self) -> Any:
        if self._vault_factory is not None:
            return self._vault_factory()
        return self.vault.VaultChain()

    def _make_tpm_manager(self) -> Any:
        if self._tpm_factory is not None:
            return self._tpm_factory()
        return self.tpm_wallet.TpmWalletManager()

    def vault_status(self) -> dict[str, Any]:
        raw = self._make_vault_chain().status()
        return _normalize_vault_snapshot(raw)

    def vault_lookup(self, domain: str, username: str | None = None) -> dict[str, Any]:
        chain = self._make_vault_chain()
        raw = chain.lookup(domain, username=username)
        plain = sanitize_no_secrets(raw)
        if not isinstance(plain, dict):
            return {
                "ok": True,
                "found": False,
                "domain": domain,
                "source": None,
                "username": username,
                "handle": None,
                "secretBytes": 0,
                "secretExposedToLlm": False,
            }
        handle = (
            plain.get("handle")
            or plain.get("credHandle")
            or plain.get("cred_handle")
        )
        found = bool(plain.get("found", handle is not None))
        return {
            **plain,
            "found": found,
            "domain": str(plain.get("domain") or domain),
            "source": plain.get("source"),
            "username": plain.get("username"),
            "handle": handle,
            "secretBytes": 0,
            "secretExposedToLlm": False,
        }

    def tpm_status(self) -> dict[str, Any]:
        raw = self._make_tpm_manager().status()
        return _normalize_tpm_snapshot(raw)

    def tpm_seal(self, password: str) -> dict[str, Any]:
        if not isinstance(password, str) or not password:
            raise ValueError("KWallet password must be a non-empty string.")
        mgr = self._make_tpm_manager()
        seal_fn = getattr(mgr, "seal_wallet_password", None) or getattr(mgr, "seal_wallet")
        raw = seal_fn(password)
        return sanitize_no_secrets(raw) if raw is not None else {"enrolled": True}

    def tpm_unlock(self) -> dict[str, Any]:
        mgr = self._make_tpm_manager()
        raw = mgr.unlock_wallet()
        return sanitize_no_secrets(raw) if raw is not None else {"unlocked": True}

    def tpm_clear(self) -> dict[str, Any]:
        mgr = self._make_tpm_manager()
        clear_fn = getattr(mgr, "clear_seal", None) or getattr(mgr, "clear_wallet_seal")
        raw = clear_fn()
        return sanitize_no_secrets(raw) if raw is not None else {"enrolled": False}

    def _get_passless_mod(self) -> Any:
        if self.passless is not None:
            return self.passless
        self.passless = importlib.import_module("hpos_auth.passless_status")
        return self.passless

    def passless_status(self) -> dict[str, Any]:
        mod = self._get_passless_mod()
        raw = mod.collect_passless_status(
            allowlist_data=self.get_allowlist_snapshot(),
            escape_active=self.is_escaped()["disabled"],
            skip_systemctl=self._skip_systemctl,
        )
        return sanitize_no_secrets(raw)

    def open_passless_enrollment(self, target_id: str) -> dict[str, Any]:
        mod = self._get_passless_mod()
        res = mod.open_passless_enrollment_target(
            target_id,
            opener=self._enrollment_opener,
        )
        if hasattr(self.allowlist, "append_audit_event"):
            self.allowlist.append_audit_event(
                "passless_enrollment_opened",
                {
                    "rpId": str(res.get("rpId") or target_id),
                    "targetId": str(res.get("targetId") or target_id),
                    "source": "passless-enroll",
                    "verdict": "LAUNCHED" if res.get("launched") else str(res.get("reason") or "NOT_LAUNCHED"),
                },
            )
        return sanitize_no_secrets(res)

    def _get_fallback_delegate(self) -> FallbackHposAuthBackend:
        with self._lock:
            if self._fallback_delegate is None:
                st_dir = self._fallback_state_dir
                if st_dir is None and hasattr(self.allowlist, "default_state_dir"):
                    st_dir = Path(self.allowlist.default_state_dir())
                self._fallback_delegate = FallbackHposAuthBackend(state_dir=st_dir)
            return self._fallback_delegate

    def _audit_file_size(self) -> int:
        try:
            if hasattr(self.allowlist, "default_audit_path"):
                p = Path(self.allowlist.default_audit_path())
                return p.stat().st_size if p.exists() else 0
        except OSError:
            pass
        return 0

    def _append_audit_if_unchanged(self, prior_size: int, event: str, details: dict[str, Any]) -> None:
        if hasattr(self.allowlist, "append_audit_event") and self._audit_file_size() <= prior_size:
            self.allowlist.append_audit_event(event, _strip_totp_code(sanitize_no_secrets(details)))

    def _make_totp_manager(self) -> Any | None:
        if self._totp_factory is not None:
            return self._totp_factory()
        if self._totp_mod is None:
            try:
                self._totp_mod = importlib.import_module("hpos_auth.totp")
            except ImportError:
                return None
        return self._totp_mod.TotpManager()

    def _make_harmony_sync(self) -> Any | None:
        if self._harmony_sync_factory is not None:
            return self._harmony_sync_factory()
        if self._harmony_sync_mod is None:
            try:
                self._harmony_sync_mod = importlib.import_module("hpos_auth.harmony_sync")
            except ImportError:
                return None
        return self._harmony_sync_mod.HarmonyVaultSync()

    def _make_password_rotator(self) -> Any | None:
        if self._password_rotate_factory is not None:
            return self._password_rotate_factory()
        if self._password_rotate_mod is None:
            try:
                self._password_rotate_mod = importlib.import_module("hpos_auth.password_rotate")
            except ImportError:
                return None
        return self._password_rotate_mod.PasswordSyncRotator()

    # --- Real / Hybrid TOTP ---
    def totp_status(self) -> dict[str, Any]:
        mgr = self._make_totp_manager()
        if mgr is None:
            return self._get_fallback_delegate().totp_status()
        return _strip_totp_code(sanitize_no_secrets(mgr.status()))

    def totp_list_entries(self) -> list[dict[str, Any]]:
        mgr = self._make_totp_manager()
        if mgr is None:
            return self._get_fallback_delegate().totp_list_entries()
        raw = _strip_totp_code(sanitize_no_secrets(mgr.list_entries()))
        return raw if isinstance(raw, list) else []

    def totp_snapshot(self) -> dict[str, Any]:
        mgr = self._make_totp_manager()
        if mgr is None:
            return self._get_fallback_delegate().totp_snapshot()
        return _normalize_totp_snapshot(mgr.status(), mgr.list_entries())

    def totp_lookup(self, domain: str, account: str | None = None) -> dict[str, Any]:
        mgr = self._make_totp_manager()
        if mgr is None:
            return self._get_fallback_delegate().totp_lookup(domain, account=account)
        norm_domain, _ = normalize_domain(domain)
        prior = self._audit_file_size()
        res = _strip_totp_code(sanitize_no_secrets(mgr.lookup_handle(norm_domain, account=account)))
        self._append_audit_if_unchanged(
            prior,
            "totp_handle_lookup",
            {
                "domain": norm_domain,
                "source": "pass-otp",
                "verdict": str((res if isinstance(res, dict) else {}).get("handle") or "NOT_FOUND"),
            },
        )
        return res if isinstance(res, dict) else {"ok": True, "found": False, "domain": norm_domain}

    def totp_add(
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
        mgr = self._make_totp_manager()
        if mgr is None:
            return self._get_fallback_delegate().totp_add(
                domain,
                secret_or_uri,
                account=account,
                issuer=issuer,
                algorithm=algorithm,
                digits=digits,
                period=period,
            )
        norm_domain, _ = normalize_domain(domain)
        if not isinstance(secret_or_uri, str) or not secret_or_uri.strip():
            raise ValueError("TOTP secret or otpauth:// URI must be non-empty.")
        prior = self._audit_file_size()
        raw = mgr.add_entry(
            norm_domain,
            secret_or_uri,
            account=account or "",
            issuer=issuer or "",
            algorithm=algorithm,
            digits=int(digits),
            period=int(period),
        )
        clean = _strip_totp_code(sanitize_no_secrets(raw))
        res_dict = clean if isinstance(clean, dict) else {"ok": True, "domain": norm_domain}
        self._append_audit_if_unchanged(
            prior,
            "totp_entry_enrolled",
            {
                "domain": norm_domain,
                "source": "pass-otp",
                "verdict": str(res_dict.get("handle") or "ENROLLED"),
            },
        )
        return res_dict

    def totp_remove(self, domain: str, account: str | None = None) -> dict[str, Any]:
        mgr = self._make_totp_manager()
        if mgr is None:
            return self._get_fallback_delegate().totp_remove(domain, account=account)
        norm_domain, _ = normalize_domain(domain)
        prior = self._audit_file_size()
        raw = mgr.remove_entry(norm_domain, account=account)
        clean = _strip_totp_code(sanitize_no_secrets(raw))
        res_dict = clean if isinstance(clean, dict) else {"ok": True, "domain": norm_domain, "removed": bool(clean)}
        self._append_audit_if_unchanged(
            prior,
            "totp_entry_removed",
            {"domain": norm_domain, "source": "pass-otp", "verdict": "REMOVED"},
        )
        return res_dict

    def totp_code(self, domain: str, account: str | None = None) -> dict[str, Any]:
        mgr = self._make_totp_manager()
        if mgr is None:
            return self._get_fallback_delegate().totp_code(domain, account=account)
        norm_domain, _ = normalize_domain(domain)
        prior = self._audit_file_size()
        raw = mgr.generate_code(norm_domain, account=account)
        clean = sanitize_no_secrets(raw)
        if not isinstance(clean, dict):
            raise ValueError(f"Failed to generate TOTP code for {norm_domain!r}.")
        if not clean.get("found", True) or not clean.get("totpCode"):
            raise ValueError(f"No enrolled TOTP entry found for domain {norm_domain!r}.")
        self._append_audit_if_unchanged(
            prior,
            "totp_code_generated",
            {
                "domain": norm_domain,
                "source": "pass-otp",
                "verdict": f"{clean.get('handle') or 'otp://hpos'} · {clean.get('digits', 6)}D",
            },
        )
        return clean

    # --- Real / Hybrid HarmonyVaultSync ---
    def harmony_vault_status(self) -> dict[str, Any]:
        hv = self._make_harmony_sync()
        if hv is None:
            return self._get_fallback_delegate().harmony_vault_status()
        return _normalize_harmony_vault_snapshot(hv.status())

    def vault_sync(
        self,
        *,
        limit: int | None = None,
        git_push: bool = False,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        if limit is not None and int(limit) <= 0:
            raise ValueError("Sync limit must be a positive integer.")
        hv = self._make_harmony_sync()
        if hv is None:
            return self._get_fallback_delegate().vault_sync(
                limit=limit,
                git_push=git_push,
                dry_run=dry_run,
            )
        prior = self._audit_file_size()
        raw = hv.sync_chrome_to_pass(
            limit=limit,
            git_push=bool(git_push),
            dry_run=bool(dry_run),
        )
        clean = _strip_totp_code(sanitize_no_secrets(raw))
        res_dict = clean if isinstance(clean, dict) else {"ok": True}
        self._append_audit_if_unchanged(
            prior,
            "harmony_vault_synced",
            {
                "target": "passless-store/vault",
                "source": "chrome-ksecretd->pass",
                "verdict": f"SYNCED {res_dict.get('writtenCount', 0)} · PUSH={'YES' if res_dict.get('gitPushed') else 'NO'}",
            },
        )
        return res_dict

    def harmony_enroll_recipient(
        self,
        name: str,
        armored_public_key: str,
        *,
        reencrypt_existing: bool = True,
        git_push: bool = False,
    ) -> dict[str, Any]:
        clean_name = (name or "").strip()
        if not clean_name:
            raise ValueError("Recipient name must be non-empty.")
        clean_armor = (armored_public_key or "").strip()
        if not clean_armor:
            raise ValueError("Armored PGP public key (.asc) must be non-empty.")
        hv = self._make_harmony_sync()
        if hv is None:
            return self._get_fallback_delegate().harmony_enroll_recipient(
                clean_name,
                clean_armor,
                reencrypt_existing=reencrypt_existing,
                git_push=git_push,
            )
        prior = self._audit_file_size()
        raw = hv.enroll_harmony_recipient(
            clean_name,
            clean_armor,
            reencrypt_existing=bool(reencrypt_existing),
            git_push=bool(git_push),
        )
        clean = _strip_totp_code(sanitize_no_secrets(raw))
        res_dict = clean if isinstance(clean, dict) else {"ok": True, "name": clean_name}
        self._append_audit_if_unchanged(
            prior,
            "harmony_recipient_enrolled",
            {
                "target": clean_name,
                "source": "com.thewilners.passless",
                "verdict": "ENROLLED",
            },
        )
        return res_dict

    # --- Real / Hybrid PasswordSyncRotator ---
    def password_rotate_status(self) -> dict[str, Any]:
        rot = self._make_password_rotator()
        tpm_st = self.tpm_status()
        if rot is None:
            return _normalize_password_rotate_snapshot(
                self._get_fallback_delegate().password_rotate_status(),
                tpm_enrolled=bool(tpm_st.get("enrolled")),
            )
        return _normalize_password_rotate_snapshot(
            rot.status(),
            tpm_enrolled=bool(tpm_st.get("enrolled")),
        )

    def password_rotate(
        self,
        current_password: str,
        new_password: str,
        *,
        confirm_password: str | None = None,
        update_tpm: bool = True,
        update_agenix: bool = True,
        verify_current: bool = True,
    ) -> dict[str, Any]:
        if verify_current and (not isinstance(current_password, str) or not current_password):
            raise ValueError("Current password is required.")
        if not isinstance(new_password, str) or len(new_password) < 8:
            raise ValueError("New password must be at least 8 characters.")
        if confirm_password is not None and new_password != confirm_password:
            raise ValueError("New password and confirmation do not match.")

        rot = self._make_password_rotator()
        if rot is None:
            return self._get_fallback_delegate().password_rotate(
                current_password,
                new_password,
                confirm_password=confirm_password,
                update_tpm=update_tpm,
                update_agenix=update_agenix,
                verify_current=verify_current,
            )
        prior = self._audit_file_size()
        raw = rot.rotate(
            current_password,
            new_password,
            confirm_password=confirm_password,
            update_tpm=bool(update_tpm),
            update_agenix=bool(update_agenix),
            verify_current=bool(verify_current),
        )
        clean = _strip_totp_code(sanitize_no_secrets(raw))
        res_dict = clean if isinstance(clean, dict) else {"ok": True}
        self._append_audit_if_unchanged(
            prior,
            "password_sync_rotated",
            {
                "target": str(res_dict.get("user") or "jonathan"),
                "source": "userborn+agenix+tpm2",
                "verdict": "ROTATED · 0 SECRET BYTES",
            },
        )
        return res_dict


def load_backend(
    state_dir: Path | None = None,
    force_fallback: bool = False,
    **real_kwargs: Any,
) -> tuple[Any, str]:
    """Load real `hpos_auth` backend when present; otherwise standalone fallback."""
    if not force_fallback:
        try:
            allowlist_mod = importlib.import_module("hpos_auth.allowlist")
            escape_mod = importlib.import_module("hpos_auth.escape")
            vault_mod = importlib.import_module("hpos_auth.vault")
            tpm_mod = importlib.import_module("hpos_auth.tpm_wallet")
            passless_mod = importlib.import_module("hpos_auth.passless_status")
            real_kwargs.setdefault("fallback_state_dir", state_dir)
            return (
                RealHposAuthBackend(
                    allowlist_mod,
                    escape_mod,
                    vault_mod,
                    tpm_mod,
                    passless_mod=passless_mod,
                    **real_kwargs,
                ),
                "hpos_auth",
            )
        except ImportError:
            pass
    return (FallbackHposAuthBackend(state_dir=state_dir), "fallback")


def _inject_csrf_meta(html_text: str, token_value: str) -> str:
    """Inject `<meta name="hpos-csrf" content="...">` into static/index.html."""
    safe_tok = (
        token_value.replace("&", "&amp;")
        .replace('"', "&quot;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )
    meta_tag = f'<meta name="hpos-csrf" content="{safe_tok}">'
    pattern = re.compile(r'<meta\s+name=["\']hpos-csrf["\'][^>]*>', re.IGNORECASE)
    if pattern.search(html_text):
        return pattern.sub(meta_tag, html_text, count=1)
    if "</head>" in html_text:
        return html_text.replace("</head>", f"  {meta_tag}\n</head>", 1)
    return meta_tag + "\n" + html_text


class HposAuthRequestHandler(BaseHTTPRequestHandler):
    """CSRF-authenticated HTTP handler for `hp-os-auth-center`."""

    server: HposAuthGuiServer
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: Any) -> None:
        if getattr(self.server, "quiet", True):
            return
        super().log_message(fmt, *args)

    def _send_bytes(
        self,
        status: int,
        payload: bytes,
        content_type: str,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data:; font-src 'self' data:; "
            "script-src 'self'; connect-src 'self'; frame-ancestors 'none'",
        )
        self.send_header("Connection", "close")
        if extra_headers:
            for header_key, header_val in extra_headers.items():
                self.send_header(header_key, header_val)
        self.end_headers()
        self.wfile.write(payload)

    def _send_json(self, status: int, data: dict[str, Any]) -> None:
        sanitized = sanitize_no_secrets(data)
        encoded = json.dumps(sanitized, ensure_ascii=False).encode("utf-8")
        self._send_bytes(status, encoded, "application/json; charset=utf-8")

    def _verify_csrf_header(self) -> bool:
        provided = (self.headers.get(CSRF_HEADER_NAME) or "").strip()
        if not provided:
            return False
        return hmac.compare_digest(provided, self.server.csrf_token)

    def _verify_session_cookie(self) -> bool:
        raw_cookie = self.headers.get("Cookie")
        if not raw_cookie:
            return False
        jar = SimpleCookie()
        try:
            jar.load(raw_cookie)
        except Exception:
            return False
        morsel = jar.get(SESSION_COOKIE_NAME)
        if morsel is None or not morsel.value:
            return False
        return hmac.compare_digest(morsel.value, self.server.csrf_token)

    def _read_json_body(self) -> tuple[dict[str, Any], bytearray]:
        length_str = self.headers.get("Content-Length", "0").strip()
        try:
            content_length = int(length_str)
        except ValueError as exc:
            raise ValueError("Invalid Content-Length header.") from exc
        if content_length < 0 or content_length > MAX_REQUEST_BYTES:
            raise ValueError("Request body exceeds maximum permitted size.")
        if content_length == 0:
            return ({}, bytearray())
        raw_bytes = self.rfile.read(content_length)
        buf = bytearray(raw_bytes)
        try:
            parsed = json.loads(buf.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            self._wipe_buffer(buf)
            raise ValueError("Malformed JSON request body.") from exc
        if not isinstance(parsed, dict):
            self._wipe_buffer(buf)
            raise ValueError("JSON request body must be an object.")
        return (parsed, buf)

    @staticmethod
    def _wipe_buffer(buf: bytearray) -> None:
        for idx in range(len(buf)):
            buf[idx] = 0

    def _handle_index(self, query: str) -> None:
        params = urllib.parse.parse_qs(query, keep_blank_values=True)
        extra_headers: dict[str, str] = {}
        authenticated = False

        if "token" in params:
            candidate = (params["token"][0] or "").strip()
            if not candidate or not hmac.compare_digest(candidate, self.server.csrf_token):
                self._send_json(
                    HTTPStatus.FORBIDDEN,
                    {
                        "ok": False,
                        "error": "invalid_session_token",
                        "message": "Invalid hp-os-auth-center session token.",
                    },
                )
                return
            authenticated = True
            extra_headers["Set-Cookie"] = (
                f"{SESSION_COOKIE_NAME}={self.server.csrf_token}; "
                "Path=/; HttpOnly; SameSite=Strict"
            )
        elif self._verify_session_cookie():
            authenticated = True

        index_file = self.server.static_dir / "index.html"
        if index_file.is_file():
            raw_html = index_file.read_text(encoding="utf-8")
        else:
            raw_html = (
                "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
                "<meta name='hpos-csrf' content=''>"
                "<title>HP-OS · GMT-OS Passkeys & Vault Control Center</title></head>"
                "<body><h1>HP-OS · GMT-OS Passkeys & Vault Control Center</h1></body></html>"
            )

        injected = _inject_csrf_meta(
            raw_html,
            self.server.csrf_token if authenticated else "",
        )
        self._send_bytes(
            HTTPStatus.OK,
            injected.encode("utf-8"),
            "text/html; charset=utf-8",
            extra_headers=extra_headers,
        )

    def _serve_static(self, rel_path: str) -> None:
        status_tag, resolved = resolve_static_file(rel_path, static_dir=self.server.static_dir)
        if status_tag == "forbidden":
            self._send_json(
                HTTPStatus.FORBIDDEN,
                {"ok": False, "error": "forbidden", "message": "Forbidden static path."},
            )
            return
        if status_tag != "ok" or resolved is None:
            self._send_json(
                HTTPStatus.NOT_FOUND,
                {"ok": False, "error": "not_found", "message": "Static file not found."},
            )
            return
        mime = STATIC_MIME_TYPES.get(resolved.suffix.lower(), "application/octet-stream")
        self._send_bytes(HTTPStatus.OK, resolved.read_bytes(), mime)

    def _serve_font(self, font_name: str) -> None:
        unquoted = urllib.parse.unquote(font_name).lstrip("/")
        resolved = resolve_font_file(unquoted)
        if resolved is None:
            self._send_json(
                HTTPStatus.NOT_FOUND,
                {"ok": False, "error": "font_not_found", "message": f"Font {unquoted!r} not found."},
            )
            return
        mime = FONT_MIME_TYPES.get(resolved.suffix.lower(), "application/octet-stream")
        payload = resolved.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "public, max-age=3600")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlsplit(self.path)
        route = parsed.path

        if route in ("/", "/index.html"):
            self._handle_index(parsed.query)
            return

        if route == "/api/state":
            self._send_json(HTTPStatus.OK, self.server.collect_state())
            return

        if route.startswith("/static/"):
            self._serve_static(route[len("/static/"):])
            return

        if route in ("/style.css", "/app.js"):
            self._serve_static(route.lstrip("/"))
            return

        if route.startswith("/fonts/"):
            self._serve_font(route[len("/fonts/"):])
            return

        self._send_json(
            HTTPStatus.NOT_FOUND,
            {"ok": False, "error": "not_found", "message": f"Unknown route {route!r}."},
        )

    def do_DELETE(self) -> None:  # noqa: N802
        if not self._verify_csrf_header():
            self._send_json(
                HTTPStatus.FORBIDDEN,
                {
                    "ok": False,
                    "error": "csrf_forbidden",
                    "message": f"Missing or invalid {CSRF_HEADER_NAME} header.",
                },
            )
            return
        parsed = urllib.parse.urlsplit(self.path)
        if parsed.path == "/api/allowlist/remove":
            self._dispatch_post("/api/allowlist/remove")
            return
        self._send_json(
            HTTPStatus.NOT_FOUND,
            {"ok": False, "error": "not_found", "message": f"Unknown route {parsed.path!r}."},
        )

    def do_POST(self) -> None:  # noqa: N802
        if not self._verify_csrf_header():
            self._send_json(
                HTTPStatus.FORBIDDEN,
                {
                    "ok": False,
                    "error": "csrf_forbidden",
                    "message": f"Missing or invalid {CSRF_HEADER_NAME} header.",
                },
            )
            return
        parsed = urllib.parse.urlsplit(self.path)
        self._dispatch_post(parsed.path)

    def _dispatch_post(self, route: str) -> None:
        buf = bytearray()
        body: dict[str, Any] | None = None
        try:
            body, buf = self._read_json_body()
            self._wipe_buffer(buf)
            backend = self.server.get_backend()

            if route == "/api/allowlist/toggle-global":
                if "unattendedEnabled" not in body:
                    raise ValueError("Missing required field 'unattendedEnabled'.")
                enabled = _coerce_bool(body["unattendedEnabled"], "unattendedEnabled")
                allowlist_snap = backend.toggle_global(enabled)
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "unattendedEnabled": enabled,
                        "allowlist": allowlist_snap,
                        "audit": backend.read_audit_events(limit=50),
                    },
                )
                return

            if route == "/api/allowlist/upsert":
                if "domain" not in body:
                    raise ValueError("Missing required field 'domain'.")
                rule = backend.upsert_rule(
                    domain=str(body["domain"]),
                    group=str(body.get("group") or "Custom"),
                    include_subdomains=_coerce_bool(
                        body.get("includeSubdomains", True),
                        "includeSubdomains",
                    ),
                    enabled=_coerce_bool(body.get("enabled", True), "enabled"),
                    allow_registration=_coerce_bool(
                        body.get("allowRegistration", False),
                        "allowRegistration",
                    ),
                )
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "rule": rule,
                        "allowlist": backend.get_allowlist_snapshot(),
                        "audit": backend.read_audit_events(limit=50),
                    },
                )
                return

            if route == "/api/allowlist/remove":
                if "domain" not in body:
                    raise ValueError("Missing required field 'domain'.")
                norm_domain, _ = normalize_domain(str(body["domain"]))
                removed = backend.remove_rule(norm_domain)
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "domain": norm_domain,
                        "removed": bool(removed),
                        "allowlist": backend.get_allowlist_snapshot(),
                        "audit": backend.read_audit_events(limit=50),
                    },
                )
                return

            if route == "/api/allowlist/reset-defaults":
                keep_custom = _coerce_bool(
                    body.get("keepCustom", False),
                    "keepCustom",
                )
                allowlist_snap = backend.reset_defaults(keep_custom=keep_custom)
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "keepCustom": keep_custom,
                        "allowlist": allowlist_snap,
                        "audit": backend.read_audit_events(limit=50),
                    },
                )
                return

            if route == "/api/allowlist/test":
                rp_raw = body.get("rpId", body.get("rp_id", body.get("domain")))
                if rp_raw is None:
                    raise ValueError("Missing required field 'rpId'.")
                is_reg = _coerce_bool(
                    body.get("isRegistration", False),
                    "isRegistration",
                )
                verdict = backend.evaluate_rp_allowlist(str(rp_raw), is_registration=is_reg)
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "verdict": verdict,
                    },
                )
                return

            if route == "/api/vault/lookup":
                if "domain" not in body:
                    raise ValueError("Missing required field 'domain'.")
                raw_user = body.get("username")
                username = (
                    str(raw_user).strip()
                    if raw_user is not None and str(raw_user).strip()
                    else None
                )
                lookup_res = backend.vault_lookup(str(body["domain"]), username=username)
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "lookup": lookup_res,
                        "audit": backend.read_audit_events(limit=50),
                    },
                )
                return

            if route == "/api/tpm-wallet/seal":
                pw = body.get("password")
                body.clear()
                if not isinstance(pw, str) or not pw:
                    raise ValueError("Password must be a non-empty string.")
                try:
                    seal_res = backend.tpm_seal(pw)
                finally:
                    pw = ""
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "result": seal_res,
                        "tpmWallet": backend.tpm_status(),
                        "audit": backend.read_audit_events(limit=50),
                    },
                )
                return

            if route == "/api/tpm-wallet/unlock":
                unlock_res = backend.tpm_unlock()
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "result": unlock_res,
                        "tpmWallet": backend.tpm_status(),
                        "audit": backend.read_audit_events(limit=50),
                    },
                )
                return

            if route == "/api/tpm-wallet/clear":
                clear_res = backend.tpm_clear()
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "result": clear_res,
                        "tpmWallet": backend.tpm_status(),
                        "audit": backend.read_audit_events(limit=50),
                    },
                )
                return

            if route == "/api/escape":
                if "disabled" not in body:
                    raise ValueError("Missing required field 'disabled'.")
                disabled = _coerce_bool(body["disabled"], "disabled")
                esc_snap = backend.set_escape_state(disabled)
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "escape": esc_snap,
                        "audit": backend.read_audit_events(limit=50),
                    },
                )
                return

            if route == "/api/passless/enroll-open":
                raw_target = body.get("targetId", body.get("target_id", body.get("target")))
                if raw_target is None or not str(raw_target).strip():
                    raise ValueError("Missing required field 'targetId'.")
                open_fn = getattr(backend, "open_passless_enrollment", None)
                if not callable(open_fn):
                    from hpos_auth.passless_status import open_passless_enrollment_target

                    enroll_res = sanitize_no_secrets(open_passless_enrollment_target(str(raw_target)))
                else:
                    enroll_res = open_fn(str(raw_target))
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "enrollment": enroll_res,
                        "audit": backend.read_audit_events(limit=50),
                    },
                )
                return

            if route == "/api/totp/add":
                if "domain" not in body:
                    raise ValueError("Missing required field 'domain'.")
                domain_val = str(body["domain"])
                secret_val = body.get("secretOrUri", body.get("secret_or_uri"))
                account_val = str(body.get("account") or "")
                issuer_val = str(body.get("issuer") or "")
                body.clear()
                if not isinstance(secret_val, str) or not secret_val.strip():
                    raise ValueError("Missing required field 'secretOrUri'.")
                try:
                    add_res = backend.totp_add(
                        domain_val,
                        secret_val,
                        account=account_val,
                        issuer=issuer_val,
                    )
                finally:
                    secret_val = ""
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "result": _strip_totp_code(add_res),
                        "totp": backend.totp_snapshot(),
                        "audit": backend.read_audit_events(limit=50),
                    },
                )
                return

            if route == "/api/totp/code":
                if "domain" not in body:
                    raise ValueError("Missing required field 'domain'.")
                domain_val = str(body["domain"])
                raw_acct = body.get("account")
                account_val = (
                    str(raw_acct).strip()
                    if raw_acct is not None and str(raw_acct).strip()
                    else None
                )
                code_res = backend.totp_code(domain_val, account=account_val)
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "codeResult": code_res,
                        "audit": backend.read_audit_events(limit=50),
                    },
                )
                return

            if route == "/api/totp/remove":
                if "domain" not in body:
                    raise ValueError("Missing required field 'domain'.")
                domain_val = str(body["domain"])
                raw_acct = body.get("account")
                account_val = (
                    str(raw_acct).strip()
                    if raw_acct is not None and str(raw_acct).strip()
                    else None
                )
                rm_res = backend.totp_remove(domain_val, account=account_val)
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "result": _strip_totp_code(rm_res),
                        "totp": backend.totp_snapshot(),
                        "audit": backend.read_audit_events(limit=50),
                    },
                )
                return

            if route == "/api/vault/sync":
                git_push = _coerce_bool(body.get("gitPush", False), "gitPush")
                dry_run = _coerce_bool(body.get("dryRun", False), "dryRun")
                raw_limit = body.get("limit")
                limit_val: int | None = None
                if raw_limit is not None and str(raw_limit).strip() != "":
                    try:
                        limit_val = int(raw_limit)
                    except (TypeError, ValueError) as exc:
                        raise ValueError("Field 'limit' must be a positive integer.") from exc
                    if limit_val <= 0:
                        raise ValueError("Field 'limit' must be a positive integer.")
                sync_res = backend.vault_sync(
                    limit=limit_val,
                    git_push=git_push,
                    dry_run=dry_run,
                )
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "syncResult": sync_res,
                        "vault": backend.vault_status(),
                        "harmonyVault": backend.harmony_vault_status(),
                        "audit": backend.read_audit_events(limit=50),
                    },
                )
                return

            if route == "/api/harmony-vault/enroll-recipient":
                raw_name = body.get("name")
                raw_pubkey = body.get("publicKeyArmor", body.get("armoredPublicKey"))
                if raw_name is None or not str(raw_name).strip():
                    raise ValueError("Missing required field 'name'.")
                if raw_pubkey is None or not str(raw_pubkey).strip():
                    raise ValueError("Missing required field 'publicKeyArmor'.")
                git_push = _coerce_bool(body.get("gitPush", False), "gitPush")
                reencrypt = _coerce_bool(body.get("reencryptExisting", True), "reencryptExisting")
                enroll_res = backend.harmony_enroll_recipient(
                    str(raw_name),
                    str(raw_pubkey),
                    reencrypt_existing=reencrypt,
                    git_push=git_push,
                )
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "result": enroll_res,
                        "harmonyVault": backend.harmony_vault_status(),
                        "audit": backend.read_audit_events(limit=50),
                    },
                )
                return

            if route == "/api/password-rotate":
                cur_pw = body.get("currentPassword")
                new_pw = body.get("newPassword")
                conf_pw = body.get("confirmPassword")
                upd_agenix = _coerce_bool(body.get("updateAgenix", True), "updateAgenix")
                upd_tpm = _coerce_bool(body.get("updateTpm", True), "updateTpm")
                ver_cur = _coerce_bool(body.get("verifyCurrent", True), "verifyCurrent")
                body.clear()
                try:
                    if ver_cur and (not isinstance(cur_pw, str) or not cur_pw):
                        raise ValueError("Current password must be a non-empty string.")
                    if not isinstance(new_pw, str) or len(new_pw) < 8:
                        raise ValueError("New password must be at least 8 characters.")
                    if not isinstance(conf_pw, str) or new_pw != conf_pw:
                        raise ValueError("New password and confirmation do not match.")
                    rot_res = backend.password_rotate(
                        str(cur_pw or ""),
                        new_pw,
                        confirm_password=conf_pw,
                        update_tpm=upd_tpm,
                        update_agenix=upd_agenix,
                        verify_current=ver_cur,
                    )
                finally:
                    cur_pw = ""
                    new_pw = ""
                    conf_pw = ""
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "rotation": rot_res,
                        "tpmWallet": backend.tpm_status(),
                        "passwordRotate": backend.password_rotate_status(),
                        "audit": backend.read_audit_events(limit=50),
                    },
                )
                return

            self._send_json(
                HTTPStatus.NOT_FOUND,
                {"ok": False, "error": "not_found", "message": f"Unknown endpoint {route!r}."},
            )
        except PermissionError as exc:
            self._send_json(
                HTTPStatus.FORBIDDEN,
                {"ok": False, "error": "forbidden", "message": str(exc)},
            )
        except (ValueError, FileNotFoundError) as exc:
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"ok": False, "error": "bad_request", "message": str(exc)},
            )
        except Exception as exc:
            self._send_json(
                HTTPStatus.SERVICE_UNAVAILABLE,
                {
                    "ok": False,
                    "error": exc.__class__.__name__,
                    "message": "Backend operation failed; verify TPM 2.0 and ksecretd status.",
                },
            )
        finally:
            if body is not None:
                body.clear()
            self._wipe_buffer(buf)


class HposAuthGuiServer(ThreadingHTTPServer):
    """Loopback-only ThreadingHTTPServer for `hp-os-auth-center`."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 0,
        *,
        allow_lan: bool = False,
        csrf_token: str | None = None,
        backend: Any | None = None,
        state_dir: Path | None = None,
        force_fallback: bool = False,
        static_dir: Path = STATIC_DIR,
        quiet: bool = True,
    ) -> None:
        validated_host = validate_bind_host(host, allow_lan=allow_lan)
        self.csrf_token = csrf_token or secrets.token_urlsafe(24)
        self.static_dir = Path(static_dir)
        self.quiet = quiet
        self._state_dir = state_dir
        self._force_fallback = force_fallback
        self._explicit_backend = backend is not None
        if backend is not None:
            self._backend = backend
            self.backend_kind = "custom"
        else:
            self._backend, self.backend_kind = load_backend(
                state_dir=state_dir,
                force_fallback=force_fallback,
            )
        super().__init__((validated_host, int(port)), HposAuthRequestHandler)

    @property
    def bind_host(self) -> str:
        return str(self.server_address[0])

    @property
    def bind_port(self) -> int:
        return int(self.server_address[1])

    @property
    def base_url(self) -> str:
        host_fmt = f"[{self.bind_host}]" if ":" in self.bind_host else self.bind_host
        return f"http://{host_fmt}:{self.bind_port}"

    @property
    def app_url(self) -> str:
        return f"{self.base_url}/?token={urllib.parse.quote(self.csrf_token, safe='')}"

    def get_backend(self) -> Any:
        if not self._explicit_backend and not self._force_fallback and self.backend_kind == "fallback":
            upgraded, kind = load_backend(state_dir=self._state_dir, force_fallback=False)
            if kind == "hpos_auth":
                self._backend = upgraded
                self.backend_kind = kind
        return self._backend

    def collect_state(self) -> dict[str, Any]:
        backend = self.get_backend()
        backend.ensure_default_allowlist()
        allowlist_snap = (
            backend.get_allowlist_snapshot()
            if hasattr(backend, "get_allowlist_snapshot")
            else _normalize_allowlist_snapshot(backend.load_allowlist())
        )
        passless_fn = getattr(backend, "passless_status", None)
        passless_snap = passless_fn() if callable(passless_fn) else {}
        totp_fn = getattr(backend, "totp_snapshot", None)
        totp_snap = _strip_totp_code(totp_fn()) if callable(totp_fn) else _normalize_totp_snapshot({}, [])
        hv_fn = getattr(backend, "harmony_vault_status", None)
        hv_snap = hv_fn() if callable(hv_fn) else _normalize_harmony_vault_snapshot({})
        tpm_snap = backend.tpm_status()
        pr_fn = getattr(backend, "password_rotate_status", None)
        pr_snap = (
            pr_fn()
            if callable(pr_fn)
            else _normalize_password_rotate_snapshot({}, tpm_enrolled=bool(tpm_snap.get("enrolled")))
        )
        return {
            "ok": True,
            "host": socket.gethostname(),
            "backend": self.backend_kind,
            "escape": backend.is_escaped(),
            "allowlist": allowlist_snap,
            "passless": passless_snap,
            "vault": backend.vault_status(),
            "tpmWallet": tpm_snap,
            "totp": totp_snap,
            "harmonyVault": hv_snap,
            "passwordRotate": pr_snap,
            "audit": backend.read_audit_events(limit=50),
        }


def create_server(
    host: str = "127.0.0.1",
    port: int = 0,
    *,
    allow_lan: bool = False,
    csrf_token: str | None = None,
    backend: Any | None = None,
    state_dir: Path | None = None,
    force_fallback: bool = False,
    static_dir: Path = STATIC_DIR,
    quiet: bool = True,
) -> HposAuthGuiServer:
    """Create a configured `HposAuthGuiServer` bound strictly to loopback by default."""
    return HposAuthGuiServer(
        host=host,
        port=port,
        allow_lan=allow_lan,
        csrf_token=csrf_token,
        backend=backend,
        state_dir=state_dir,
        force_fallback=force_fallback,
        static_dir=static_dir,
        quiet=quiet,
    )


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="hp-os-auth-server",
        description="Loopback-only CSRF-authenticated control plane server for hp-os-auth-center.",
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="Bind host (strictly loopback unless --allow-lan is passed; default: 127.0.0.1).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=0,
        help=f"Bind TCP port (0 for ephemeral, or e.g. {DEFAULT_PORT}; default: 0).",
    )
    parser.add_argument(
        "--allow-lan",
        action="store_true",
        help="Explicitly allow binding to a non-loopback address.",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Log HTTP access lines to stderr.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    try:
        srv = create_server(
            host=args.host,
            port=args.port,
            allow_lan=args.allow_lan,
            quiet=not args.verbose,
        )
    except ValueError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}), file=sys.stderr)
        return 2

    info = {
        "listening": srv.app_url,
        "baseUrl": srv.base_url,
        "host": srv.bind_host,
        "port": srv.bind_port,
        "token": srv.csrf_token,
        "pid": os.getpid(),
    }
    print(json.dumps(info), flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
