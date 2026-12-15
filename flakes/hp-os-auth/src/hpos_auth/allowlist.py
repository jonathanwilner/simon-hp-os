"""Shared live relying-party allowlist store and scrubbed JSONL audit logger for HP-OS Auth."""

from __future__ import annotations

import copy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import tempfile
from typing import Any


SENSITIVE_AUDIT_KEYS = frozenset(
    {
        "password",
        "secret",
        "otp",
        "blob",
        "key",
        "raw_secret",
        "private_key",
        "signing_key",
        "safe_storage_secret",
        "wallet_hash",
        "pin",
    }
)

_SCHEME_PREFIX_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*://")
_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def default_config_dir() -> Path:
    """Return the active HP-OS Auth configuration directory."""
    override = os.environ.get("HPOS_AUTH_CONFIG_DIR")
    if override:
        return Path(override).expanduser()
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg).expanduser() if xdg else (Path.home() / ".config")
    return base / "hpos-auth"


def default_state_dir() -> Path:
    """Return the active HP-OS Auth mutable state directory."""
    override = os.environ.get("HPOS_AUTH_STATE_DIR")
    if override:
        return Path(override).expanduser()
    xdg = os.environ.get("XDG_STATE_HOME")
    base = Path(xdg).expanduser() if xdg else (Path.home() / ".local" / "state")
    return base / "hpos-auth"


def default_allowlist_path() -> Path:
    """Return the default allowlist JSON path."""
    return default_config_dir() / "allowlist.json"


def default_audit_path() -> Path:
    """Return the default JSONL audit log path."""
    return default_state_dir() / "audit.jsonl"


DEFAULT_RULES: list[dict[str, Any]] = [
    # HP (4)
    {
        "domain": "hp.com",
        "group": "HP",
        "includeSubdomains": True,
        "enabled": True,
        "allowRegistration": False,
    },
    {
        "domain": "hpe.com",
        "group": "HP",
        "includeSubdomains": True,
        "enabled": True,
        "allowRegistration": False,
    },
    {
        "domain": "hpconsumertests.com",
        "group": "HP",
        "includeSubdomains": True,
        "enabled": True,
        "allowRegistration": False,
    },
    {
        "domain": "pingone.com",
        "group": "HP",
        "includeSubdomains": True,
        "enabled": True,
        "allowRegistration": False,
    },
    # Microsoft (6)
    {
        "domain": "microsoft.com",
        "group": "Microsoft",
        "includeSubdomains": True,
        "enabled": True,
        "allowRegistration": False,
    },
    {
        "domain": "microsoftonline.com",
        "group": "Microsoft",
        "includeSubdomains": True,
        "enabled": True,
        "allowRegistration": False,
    },
    {
        "domain": "live.com",
        "group": "Microsoft",
        "includeSubdomains": True,
        "enabled": True,
        "allowRegistration": False,
    },
    {
        "domain": "office.com",
        "group": "Microsoft",
        "includeSubdomains": True,
        "enabled": True,
        "allowRegistration": False,
    },
    {
        "domain": "microsoft365.com",
        "group": "Microsoft",
        "includeSubdomains": True,
        "enabled": True,
        "allowRegistration": False,
    },
    {
        "domain": "sharepoint.com",
        "group": "Microsoft",
        "includeSubdomains": True,
        "enabled": True,
        "allowRegistration": False,
    },
    # Google (3)
    {
        "domain": "google.com",
        "group": "Google",
        "includeSubdomains": True,
        "enabled": True,
        "allowRegistration": False,
    },
    {
        "domain": "gmail.com",
        "group": "Google",
        "includeSubdomains": True,
        "enabled": True,
        "allowRegistration": False,
    },
    {
        "domain": "youtube.com",
        "group": "Google",
        "includeSubdomains": True,
        "enabled": True,
        "allowRegistration": False,
    },
]


def normalize_domain(raw: str) -> tuple[str, bool]:
    """Normalize a domain or wildcard pattern into (canonical_domain, had_wildcard).

    Strips leading URL scheme, surrounding whitespace, and trailing dot.
    If the value starts with '*.', strips '*.' and returns (domain, True).
    Rejects domains containing '/', ':', spaces, invalid DNS labels, or no dot
    (unless the domain is 'localhost').
    """
    if not isinstance(raw, str):
        raise ValueError("Domain must be a string")

    cleaned = raw.strip().lower()
    if not cleaned:
        raise ValueError("Domain cannot be empty")

    cleaned = _SCHEME_PREFIX_RE.sub("", cleaned)
    if cleaned.endswith("."):
        cleaned = cleaned[:-1]

    had_wildcard = False
    if cleaned.startswith("*."):
        had_wildcard = True
        cleaned = cleaned[2:]

    if not cleaned:
        raise ValueError(f"Invalid empty domain in {raw!r}")

    if any(ch in cleaned for ch in ("/", ":", " ", "\t", "\n", "\r", "@", "?", "#")):
        raise ValueError(f"Invalid characters in domain {raw!r}")

    if cleaned != "localhost" and "." not in cleaned:
        raise ValueError(f"Domain {raw!r} must contain at least one dot (or be 'localhost')")

    labels = cleaned.split(".")
    if any(not lbl or not _LABEL_RE.match(lbl) for lbl in labels):
        raise ValueError(f"Invalid DNS label in domain {raw!r}")

    return cleaned, had_wildcard


def _normalize_rule(rule: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(rule, dict) or "domain" not in rule:
        raise ValueError(f"Invalid allowlist rule: {rule!r}")
    domain, had_wildcard = normalize_domain(str(rule["domain"]))
    include_subdomains = True if had_wildcard else bool(rule.get("includeSubdomains", True))
    group = str(rule.get("group") or "Custom").strip() or "Custom"
    enabled = bool(rule.get("enabled", True))
    allow_registration = bool(rule.get("allowRegistration", False))
    return {
        "domain": domain,
        "group": group,
        "includeSubdomains": include_subdomains,
        "enabled": enabled,
        "allowRegistration": allow_registration,
    }


def _atomic_write_json_0600(target: Path, payload: dict[str, Any]) -> None:
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{target.name}.",
        suffix=".tmp",
        dir=str(target.parent),
    )
    tmp_path = Path(tmp_name)
    try:
        os.chmod(tmp_path, 0o600)
        encoded = (json.dumps(payload, indent=2, sort_keys=False) + "\n").encode("utf-8")
        with os.fdopen(fd, "wb") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, target)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def load_allowlist(path: Path | None = None) -> dict[str, Any]:
    """Load and validate the allowlist JSON, initializing defaults if missing."""
    target = Path(path) if path is not None else default_allowlist_path()
    if not target.exists():
        return ensure_default_allowlist(target)

    raw_data = json.loads(target.read_text(encoding="utf-8"))
    if not isinstance(raw_data, dict):
        raise ValueError(f"Allowlist file {target} must contain a JSON object")

    raw_rules = raw_data.get("rules", [])
    if not isinstance(raw_rules, list):
        raise ValueError(f"Allowlist 'rules' in {target} must be a list")

    deduped: dict[str, dict[str, Any]] = {}
    for item in raw_rules:
        norm = _normalize_rule(item)
        deduped[norm["domain"]] = norm

    unattended_enabled = bool(
        raw_data.get("unattendedEnabled", raw_data.get("unattended_enabled", True))
    )
    return {
        "version": int(raw_data.get("version", 1)),
        "unattendedEnabled": unattended_enabled,
        "updatedAt": str(raw_data.get("updatedAt") or _utc_now_iso()),
        "rules": list(deduped.values()),
    }


def ensure_default_allowlist(path: Path | None = None) -> dict[str, Any]:
    """Atomically create allowlist.json (0600) with DEFAULT_RULES only when missing."""
    target = Path(path) if path is not None else default_allowlist_path()
    if target.exists():
        return load_allowlist(target)

    payload: dict[str, Any] = {
        "version": 1,
        "unattendedEnabled": True,
        "updatedAt": _utc_now_iso(),
        "rules": copy.deepcopy(DEFAULT_RULES),
    }
    _atomic_write_json_0600(target, payload)
    return payload


def save_allowlist(data: dict[str, Any], path: Path | None = None) -> dict[str, Any]:
    """Validate, normalize, and atomically persist allowlist rules with mode 0600."""
    target = Path(path) if path is not None else default_allowlist_path()
    if not isinstance(data, dict):
        raise ValueError("Allowlist payload must be a dict")
    raw_rules = data.get("rules", [])
    if not isinstance(raw_rules, list):
        raise ValueError("Allowlist 'rules' must be a list")

    deduped: dict[str, dict[str, Any]] = {}
    for item in raw_rules:
        norm = _normalize_rule(item)
        deduped[norm["domain"]] = norm

    unattended_enabled = bool(
        data.get("unattendedEnabled", data.get("unattended_enabled", True))
    )
    payload: dict[str, Any] = {
        "version": int(data.get("version", 1)),
        "unattendedEnabled": unattended_enabled,
        "updatedAt": _utc_now_iso(),
        "rules": list(deduped.values()),
    }
    _atomic_write_json_0600(target, payload)
    return payload


def set_unattended_enabled(enabled: bool, *, path: Path | None = None) -> dict[str, Any]:
    """Toggle global unattended passkey approval flag in allowlist.json."""
    current = ensure_default_allowlist(path)
    current["unattendedEnabled"] = bool(enabled)
    saved = save_allowlist(current, path=path)
    append_audit_event(
        "allowlist_global_toggle",
        {"unattendedEnabled": bool(enabled)},
    )
    return saved


def reset_defaults(*, keep_custom: bool = False, path: Path | None = None) -> dict[str, Any]:
    """Reset allowlist.json to the 13 default HP/Microsoft/Google rules (optionally preserving custom rules)."""
    default_domains = {r["domain"] for r in DEFAULT_RULES}
    rules = copy.deepcopy(DEFAULT_RULES)
    if keep_custom:
        current = ensure_default_allowlist(path)
        for existing in current.get("rules", []):
            if existing["domain"] not in default_domains:
                rules.append(existing)
    saved = save_allowlist(
        {"version": 1, "unattendedEnabled": True, "rules": rules},
        path=path,
    )
    append_audit_event("allowlist_reset_defaults", {"keepCustom": bool(keep_custom)})
    return saved


def upsert_rule(
    domain: str,
    *,
    group: str = "Custom",
    include_subdomains: bool = True,
    enabled: bool = True,
    allow_registration: bool = False,
    path: Path | None = None,
) -> dict[str, Any]:
    """Insert or update an allowlist rule and persist atomically."""
    norm_domain, had_wildcard = normalize_domain(domain)
    effective_subdomains = True if had_wildcard else bool(include_subdomains)
    current = ensure_default_allowlist(path)
    new_rule = {
        "domain": norm_domain,
        "group": str(group or "Custom").strip() or "Custom",
        "includeSubdomains": effective_subdomains,
        "enabled": bool(enabled),
        "allowRegistration": bool(allow_registration),
    }

    updated_rules: list[dict[str, Any]] = []
    replaced = False
    for existing in current["rules"]:
        if existing["domain"] == norm_domain:
            updated_rules.append(new_rule)
            replaced = True
        else:
            updated_rules.append(existing)
    if not replaced:
        updated_rules.append(new_rule)

    saved = save_allowlist({"version": current.get("version", 1), "rules": updated_rules}, path=path)
    append_audit_event(
        "allowlist_rule_upserted",
        {
            "domain": norm_domain,
            "group": new_rule["group"],
            "includeSubdomains": effective_subdomains,
            "enabled": new_rule["enabled"],
            "allowRegistration": new_rule["allowRegistration"],
        },
    )
    return {**saved, "rule": new_rule}


def remove_rule(domain: str, *, path: Path | None = None) -> dict[str, Any]:
    """Remove a domain rule from the allowlist and persist atomically."""
    norm_domain, _ = normalize_domain(domain)
    current = ensure_default_allowlist(path)
    remaining = [r for r in current["rules"] if r["domain"] != norm_domain]
    was_removed = len(remaining) != len(current["rules"])
    saved = save_allowlist({"version": current.get("version", 1), "rules": remaining}, path=path)
    if was_removed:
        append_audit_event("allowlist_rule_removed", {"domain": norm_domain})
    return {**saved, "removed": was_removed, "domain": norm_domain}


def evaluate_rp_allowlist(
    rp_id: str,
    *,
    is_registration: bool = False,
    path: Path | None = None,
    check_escape: bool = True,
) -> dict[str, Any]:
    """Evaluate whether a WebAuthn relying-party ID is permitted for assertion or registration."""
    if check_escape:
        from .escape import is_escaped

        cfg_dir = default_config_dir()
        escape_state = is_escaped(config_dir=cfg_dir)
        local_escape = path is not None and (Path(path).parent / "DISABLED").exists()
        if escape_state["escaped"] or local_escape:
            return {
                "allowed": False,
                "reason": "escape_valve_active",
                "matchedDomain": None,
                "group": None,
                "escaped": True,
            }

    try:
        candidate, had_wildcard = normalize_domain(rp_id)
    except ValueError:
        return {
            "allowed": False,
            "reason": "invalid_rp_id",
            "matchedDomain": None,
            "group": None,
            "escaped": False,
        }

    if had_wildcard:
        return {
            "allowed": False,
            "reason": "wildcard_rp_id_rejected",
            "matchedDomain": None,
            "group": None,
            "escaped": False,
        }

    data = load_allowlist(path)
    if not data.get("unattendedEnabled", True):
        return {
            "allowed": False,
            "reason": "unattended_disabled",
            "matchedDomain": None,
            "group": None,
            "escaped": False,
        }

    # Sort descending by domain length so specific subdomain rules override broader parent rules.
    sorted_rules = sorted(data.get("rules", []), key=lambda r: len(r["domain"]), reverse=True)

    for rule in sorted_rules:
        rule_domain = rule["domain"]
        exact_match = candidate == rule_domain
        subdomain_match = bool(rule.get("includeSubdomains", True)) and candidate.endswith(
            "." + rule_domain
        )
        if not (exact_match or subdomain_match):
            continue

        if not rule.get("enabled", True):
            return {
                "allowed": False,
                "reason": "rule_disabled",
                "matchedDomain": rule_domain,
                "group": rule.get("group"),
                "escaped": False,
            }

        if is_registration and not rule.get("allowRegistration", False):
            return {
                "allowed": False,
                "reason": "registration_not_allowed",
                "matchedDomain": rule_domain,
                "group": rule.get("group"),
                "escaped": False,
            }

        return {
            "allowed": True,
            "reason": "allowed",
            "matchedDomain": rule_domain,
            "group": rule.get("group"),
            "escaped": False,
        }

    return {
        "allowed": False,
        "reason": "domain_not_allowlisted",
        "matchedDomain": None,
        "group": None,
        "escaped": False,
    }


def scrub_audit_details(value: Any) -> Any:
    """Recursively strip sensitive secret keys from audit event payloads."""
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for k, v in value.items():
            key_str = str(k)
            if key_str.lower() in SENSITIVE_AUDIT_KEYS:
                continue
            cleaned[key_str] = scrub_audit_details(v)
        return cleaned
    if isinstance(value, list):
        return [scrub_audit_details(item) for item in value]
    if isinstance(value, tuple):
        return [scrub_audit_details(item) for item in value]
    if isinstance(value, (bytes, bytearray)):
        return f"<{len(value)} bytes redacted>"
    return value


def append_audit_event(
    event: str,
    details: dict[str, Any] | None = None,
    audit_path: Path | None = None,
) -> None:
    """Append a scrubbed JSONL audit event with 0600 file permissions."""
    target = Path(audit_path) if audit_path is not None else default_audit_path()
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    clean_details = scrub_audit_details(details or {})
    record: dict[str, Any] = {
        "ts": _utc_now_iso(),
        "event": str(event),
        "details": clean_details,
    }
    if isinstance(clean_details, dict):
        for summary_key in ("domain", "rpId", "target", "source", "group", "hierarchy", "verdict", "reason", "origin"):
            if summary_key in clean_details and summary_key not in record:
                record[summary_key] = clean_details[summary_key]
    line = (json.dumps(record, sort_keys=False) + "\n").encode("utf-8")
    fd = os.open(str(target), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        os.chmod(target, 0o600)
        os.write(fd, line)
    finally:
        os.close(fd)


def read_audit_events(
    limit: int = 50,
    audit_path: Path | None = None,
) -> list[dict[str, Any]]:
    """Read up to `limit` most recent audit events from the JSONL audit log."""
    if limit <= 0:
        return []
    target = Path(audit_path) if audit_path is not None else default_audit_path()
    if not target.exists():
        return []

    events: list[dict[str, Any]] = []
    for raw_line in target.read_text(encoding="utf-8", errors="replace").splitlines():
        stripped = raw_line.strip()
        if not stripped:
            continue
        try:
            parsed = json.loads(stripped)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            events.append(scrub_audit_details(parsed))
    return events[-limit:]
