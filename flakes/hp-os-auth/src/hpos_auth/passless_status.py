"""Read-only local `passless` FIDO2 credential inventory, `/dev/uhid` health, and GFW-proof enrollment launcher.

Security invariants:
- NEVER opens, reads, or decrypts `.gpg`, `.tpm`, `.bin`, GPG private keys, or SSH sync keys.
- Discovers per-RP credential counts strictly from directory names (`{fido2_dir}/{rp_id}/`)
  and hex credential filenames (`{cred_id_hex}.{gpg|tpm|bin}`), matching `passless`'s own
  zero-decryption `load_credential_paths` index builder.
- Enrollment launcher accepts only fixed allowlisted target IDs (zero arbitrary URLs).
"""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import tomllib
from typing import Any, Callable

from .allowlist import load_allowlist

PASSLESS_USB_IDENTITIES: dict[str, str] = {
    "1050:0402": "YubiKey FIDO",
    "15d9:0a37": "Virtual FIDO2 Authenticator",
}

PASSLESS_BACKEND_EXTENSIONS: dict[str, str] = {
    "pass": "gpg",
    "tpm": "tpm",
    "local": "bin",
}

PASSLESS_ENROLLMENT_TARGETS: dict[str, dict[str, str]] = {
    "microsoft-work": {
        "id": "microsoft-work",
        "label": "Microsoft Work / HP Entra",
        "url": "https://mysignins.microsoft.com/security-info",
        "rpId": "microsoft.com",
    },
    "microsoft-personal": {
        "id": "microsoft-personal",
        "label": "Microsoft Personal",
        "url": "https://account.live.com/proofs/manage",
        "rpId": "live.com",
    },
    "google": {
        "id": "google",
        "label": "Google Account Security Keys",
        "url": "https://myaccount.google.com/signinoptions/passkeys",
        "rpId": "google.com",
    },
}

BROWSER_CANDIDATES: tuple[str, ...] = (
    "google-chrome-stable",
    "google-chrome",
    "chromium",
    "chromium-browser",
    "brave",
)

KEY_RP_SPECS: tuple[tuple[str, str], ...] = (
    ("microsoft.com", "Microsoft / Entra"),
    ("pingone.com", "HP PingOne SSO"),
    ("live.com", "Microsoft Personal"),
    ("google.com", "Google Account"),
)


def _default_cmd_runner(
    cmd: list[str],
    *,
    env: dict[str, str] | None = None,
    timeout: float = 1.2,
) -> subprocess.CompletedProcess[bytes]:
    try:
        return subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            check=False,
            timeout=timeout,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError) as exc:
        return subprocess.CompletedProcess(
            args=cmd,
            returncode=127,
            stdout=b"",
            stderr=str(exc).encode("utf-8", errors="replace"),
        )


def default_passless_config_path() -> Path:
    """Return `~/.config/passless/config.toml` (honoring PASSLESS_CONFIG_FILE / XDG_CONFIG_HOME)."""
    explicit = os.environ.get("PASSLESS_CONFIG_FILE", "").strip()
    if explicit:
        return Path(explicit).expanduser()
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    base = Path(xdg).expanduser() if xdg else (Path.home() / ".config")
    return base / "passless" / "config.toml"


def default_passless_data_dir() -> Path:
    """Return `~/.local/share/passless` (honoring PASSLESS_DATA_DIR / XDG_DATA_HOME)."""
    explicit = os.environ.get("PASSLESS_DATA_DIR", "").strip()
    if explicit:
        return Path(explicit).expanduser()
    xdg = os.environ.get("XDG_DATA_HOME", "").strip()
    base = Path(xdg).expanduser() if xdg else (Path.home() / ".local" / "share")
    return base / "passless"


def _is_valid_rp_dir_name(name: str) -> bool:
    """Match `passless` `ValidatedRpId::try_from` rules without touching file contents."""
    trimmed = name.strip()
    if not trimmed or len(trimmed.encode("utf-8")) > 255:
        return False
    if "\0" in trimmed or "/" in trimmed or "\\" in trimmed:
        return False
    if trimmed.startswith(".") or trimmed in (".", ".."):
        return False
    return True


def _is_valid_cred_filename(filename: str, extension: str) -> bool:
    """Match `passless` `parse_cred_id_from_filename` (`<even-hex>.<ext>`)."""
    suffix = f".{extension}"
    if not filename.endswith(suffix):
        return False
    stem = filename[: -len(suffix)]
    if len(stem) < 2 or len(stem) % 2 != 0:
        return False
    return all(ch in "0123456789abcdefABCDEF" for ch in stem)


def scan_passless_credential_dir(fido2_dir: Path, extension: str) -> dict[str, int]:
    """Count credentials per RP ID from directory and filename metadata only (0 bytes read)."""
    counts: dict[str, int] = {}
    if not fido2_dir.is_dir():
        return counts
    try:
        entries = sorted(fido2_dir.iterdir(), key=lambda p: p.name)
    except OSError:
        return counts

    for entry in entries:
        if not entry.is_dir() or not _is_valid_rp_dir_name(entry.name):
            continue
        rp_id = entry.name.strip().lower()
        try:
            files = list(entry.iterdir())
        except OSError:
            continue
        cred_count = 0
        for child in files:
            try:
                is_file = child.is_file()
            except OSError:
                is_file = False
            if is_file and _is_valid_cred_filename(child.name, extension):
                cred_count += 1
        if cred_count > 0:
            counts[rp_id] = counts.get(rp_id, 0) + cred_count
    return counts


def _has_gpg_id_policy(start_dir: Path, stop_dir: Path) -> bool:
    """Check whether `.gpg-id` exists anywhere from `start_dir` up to `stop_dir`."""
    cur = start_dir
    while True:
        try:
            if (cur / ".gpg-id").is_file():
                return True
        except OSError:
            pass
        if cur == stop_dir or cur.parent == cur:
            break
        cur = cur.parent
    try:
        return (stop_dir / ".gpg-id").is_file()
    except OSError:
        return False


def _resolve_passless_storage(
    *,
    config_path: Path,
    data_dir: Path,
    home_dir: Path | None = None,
) -> dict[str, Any]:
    """Resolve `passless` backend type and FIDO2 credential directory from config/env/defaults."""
    resolved_home = home_dir if home_dir is not None else Path.home()
    cfg: dict[str, Any] = {}
    config_exists = config_path.is_file()
    if config_exists:
        try:
            parsed = tomllib.loads(config_path.read_text(encoding="utf-8"))
            if isinstance(parsed, dict):
                cfg = parsed
        except (OSError, tomllib.TOMLDecodeError):
            cfg = {}

    env_backend = os.environ.get("PASSLESS_BACKEND_TYPE", "").strip().lower()
    cfg_backend = str(cfg.get("backend_type") or "").strip().lower()

    if env_backend in PASSLESS_BACKEND_EXTENSIONS:
        backend_type = env_backend
    elif cfg_backend in PASSLESS_BACKEND_EXTENSIONS:
        backend_type = cfg_backend
    else:
        # Auto-detect when config.toml is absent by checking ~/.local/share/passless layout
        if (data_dir / "password-store").is_dir():
            backend_type = "pass"
        elif (data_dir / "tpm").is_dir():
            backend_type = "tpm"
        elif (data_dir / "local").is_dir():
            backend_type = "local"
        else:
            backend_type = "pass"

    extension = PASSLESS_BACKEND_EXTENSIONS[backend_type]

    if backend_type == "pass":
        pass_cfg = cfg.get("pass") if isinstance(cfg.get("pass"), dict) else {}
        raw_store = (
            os.environ.get("PASSLESS_PASS_STORE_PATH", "").strip()
            or str(pass_cfg.get("store_path") or "").strip()
        )
        if raw_store:
            store_root = Path(raw_store).expanduser()
        elif (data_dir / "password-store").exists() or data_dir.exists():
            store_root = data_dir / "password-store"
        else:
            store_root = resolved_home / ".password-store"
        rel_subpath = (
            os.environ.get("PASSLESS_PASS_PATH", "").strip()
            or str(pass_cfg.get("path") or "fido2").strip()
            or "fido2"
        )
        fido2_dir = store_root / rel_subpath
        store_exists = store_root.is_dir()
        fido2_exists = fido2_dir.is_dir()
        gpg_ready = _has_gpg_id_policy(fido2_dir if fido2_exists else store_root, store_root) if store_exists else False
        healthy = bool(store_exists and gpg_ready)
        return {
            "backendType": "pass",
            "extension": extension,
            "configPath": str(config_path),
            "configExists": config_exists,
            "storageRoot": str(store_root),
            "storagePath": str(fido2_dir),
            "storageExists": fido2_exists or store_exists,
            "fido2DirExists": fido2_exists,
            "gpgPolicyPresent": gpg_ready,
            "storageHealthy": healthy,
            "fido2Dir": fido2_dir,
        }

    if backend_type == "tpm":
        tpm_cfg = cfg.get("tpm") if isinstance(cfg.get("tpm"), dict) else {}
        raw_tpm = (
            os.environ.get("PASSLESS_TPM_PATH", "").strip()
            or str(tpm_cfg.get("path") or "").strip()
        )
        fido2_dir = Path(raw_tpm).expanduser() if raw_tpm else (data_dir / "tpm")
        exists = fido2_dir.is_dir()
        return {
            "backendType": "tpm",
            "extension": extension,
            "configPath": str(config_path),
            "configExists": config_exists,
            "storageRoot": str(fido2_dir),
            "storagePath": str(fido2_dir),
            "storageExists": exists,
            "fido2DirExists": exists,
            "gpgPolicyPresent": False,
            "storageHealthy": exists,
            "fido2Dir": fido2_dir,
        }

    local_cfg = cfg.get("local") if isinstance(cfg.get("local"), dict) else {}
    raw_local = (
        os.environ.get("PASSLESS_LOCAL_PATH", "").strip()
        or str(local_cfg.get("path") or "").strip()
    )
    fido2_dir = Path(raw_local).expanduser() if raw_local else (data_dir / "local")
    exists = fido2_dir.is_dir()
    return {
        "backendType": "local",
        "extension": extension,
        "configPath": str(config_path),
        "configExists": config_exists,
        "storageRoot": str(fido2_dir),
        "storagePath": str(fido2_dir),
        "storageExists": exists,
        "fido2DirExists": exists,
        "gpgPolicyPresent": False,
        "storageHealthy": exists,
        "fido2Dir": fido2_dir,
    }


def _probe_virtual_hidraw(sysfs_hidraw_dir: Path) -> dict[str, Any]:
    """Inspect `/sys/class/hidraw/hidraw*/device/uevent` for `passless` virtual FIDO key."""
    if not sysfs_hidraw_dir.is_dir():
        return {
            "virtualKeyPresent": False,
            "virtualKeyUsbId": None,
            "virtualKeyName": None,
            "hidrawDevice": None,
        }

    try:
        candidates = sorted(sysfs_hidraw_dir.glob("hidraw*"), key=lambda p: p.name)
    except OSError:
        candidates = []

    for hid_dir in candidates:
        uevent_path = hid_dir / "device" / "uevent"
        if not uevent_path.is_file():
            continue
        try:
            lines = uevent_path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        kv: dict[str, str] = {}
        for line in lines:
            if "=" in line:
                k, v = line.split("=", 1)
                kv[k.strip()] = v.strip()

        hid_id = kv.get("HID_ID", "")
        hid_name = kv.get("HID_NAME", "")
        hid_phys = kv.get("HID_PHYS", "")

        usb_id: str | None = None
        parts = hid_id.split(":")
        if len(parts) == 3:
            try:
                vid = int(parts[1], 16)
                pid = int(parts[2], 16)
                usb_id = f"{vid:04x}:{pid:04x}"
            except ValueError:
                usb_id = None

        if (usb_id and usb_id in PASSLESS_USB_IDENTITIES) or hid_phys == "virtual-fido":
            resolved_usb = usb_id or "1050:0402"
            resolved_name = hid_name or PASSLESS_USB_IDENTITIES.get(resolved_usb, "Virtual FIDO2 Authenticator")
            return {
                "virtualKeyPresent": True,
                "virtualKeyUsbId": resolved_usb,
                "virtualKeyName": resolved_name,
                "hidrawDevice": f"/dev/{hid_dir.name}",
            }

    return {
        "virtualKeyPresent": False,
        "virtualKeyUsbId": None,
        "virtualKeyName": None,
        "hidrawDevice": None,
    }


def _probe_passless_service(
    *,
    cmd_runner: Callable[..., subprocess.CompletedProcess[bytes]],
    skip_systemctl: bool = False,
) -> tuple[bool, str]:
    """Check `systemctl --user is-active passless.service` against the systemd user bus (< 5 ms)."""
    if skip_systemctl:
        return (False, "skipped")

    env = dict(os.environ)
    uid_runtime = Path(f"/run/user/{os.getuid()}")
    if uid_runtime.is_dir():
        # Always target `/run/user/<uid>` for systemd --user queries so isolated
        # `dbus-run-session` compositors (`hp-os session`) never stall on a private bus.
        env["XDG_RUNTIME_DIR"] = str(uid_runtime)
        user_bus = uid_runtime / "bus"
        if user_bus.exists():
            env["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path={user_bus}"

    res = cmd_runner(
        ["systemctl", "--user", "is-active", "passless.service"],
        env=env,
        timeout=0.8,
    )
    state = res.stdout.decode("utf-8", errors="replace").strip().splitlines()
    status_word = state[0].strip() if state else ("active" if res.returncode == 0 else "inactive")
    return (res.returncode == 0 and status_word == "active", status_word or "unknown")


def _domain_credential_count(rp_counts: dict[str, int], base_domain: str) -> int:
    total = 0
    for rp_id, count in rp_counts.items():
        if rp_id == base_domain or rp_id.endswith("." + base_domain):
            total += count
    return total


def _is_rp_allowlisted_in_snapshot(rp_id: str, allowlist_data: dict[str, Any]) -> bool:
    if not isinstance(allowlist_data, dict):
        return False
    if allowlist_data.get("unattendedEnabled") is False:
        return False
    rules = allowlist_data.get("rules", [])
    if not isinstance(rules, list):
        return False
    best_rule: dict[str, Any] | None = None
    for rule in rules:
        if not isinstance(rule, dict):
            continue
        dom = str(rule.get("domain") or "").strip().lower()
        if dom.startswith("*."):
            dom = dom[2:]
        if not dom:
            continue
        inc_sub = bool(rule.get("includeSubdomains", rule.get("include_subdomains", True)))
        if rp_id == dom or (inc_sub and rp_id.endswith("." + dom)):
            if best_rule is None or len(dom) > len(str(best_rule.get("domain") or "")):
                best_rule = rule
    return bool(best_rule and best_rule.get("enabled", True))


def collect_passless_status(
    *,
    config_path: Path | None = None,
    data_dir: Path | None = None,
    home_dir: Path | None = None,
    uhid_path: Path | None = None,
    sysfs_hidraw_dir: Path | None = None,
    allowlist_data: dict[str, Any] | None = None,
    escape_active: bool = False,
    skip_systemctl: bool | None = None,
    cmd_runner: Callable[..., subprocess.CompletedProcess[bytes]] | None = None,
) -> dict[str, Any]:
    """Collect read-only local `passless` FIDO2 credential inventory and `/dev/uhid` status."""
    resolved_config = Path(config_path) if config_path is not None else default_passless_config_path()
    resolved_data = Path(data_dir) if data_dir is not None else default_passless_data_dir()
    resolved_uhid = Path(uhid_path) if uhid_path is not None else Path("/dev/uhid")
    resolved_hidraw = Path(sysfs_hidraw_dir) if sysfs_hidraw_dir is not None else Path("/sys/class/hidraw")
    runner = cmd_runner if cmd_runner is not None else _default_cmd_runner
    skip_svc = (
        os.environ.get("HPOS_AUTH_SKIP_SYSTEMCTL") == "1"
        if skip_systemctl is None
        else bool(skip_systemctl)
    )

    storage = _resolve_passless_storage(
        config_path=resolved_config,
        data_dir=resolved_data,
        home_dir=home_dir,
    )
    fido2_dir: Path = storage["fido2Dir"]
    rp_counts = scan_passless_credential_dir(fido2_dir, storage["extension"])

    # Also check secondary directories under `data_dir` if primary is empty, without reading file contents
    if not rp_counts and resolved_data.is_dir():
        for alt_backend, alt_rel, alt_ext in (
            ("pass", Path("password-store") / "fido2", "gpg"),
            ("tpm", Path("tpm"), "tpm"),
            ("local", Path("local"), "bin"),
        ):
            alt_dir = resolved_data / alt_rel
            if alt_dir == fido2_dir or not alt_dir.is_dir():
                continue
            alt_counts = scan_passless_credential_dir(alt_dir, alt_ext)
            if alt_counts:
                rp_counts = alt_counts
                storage["backendType"] = alt_backend
                storage["extension"] = alt_ext
                storage["storagePath"] = str(alt_dir)
                storage["storageExists"] = True
                storage["fido2DirExists"] = True
                storage["storageHealthy"] = True
                break

    effective_allowlist = allowlist_data if allowlist_data is not None else load_allowlist()

    relying_parties: list[dict[str, Any]] = []
    for rp_id, count in sorted(rp_counts.items(), key=lambda kv: (-kv[1], kv[0])):
        allowlisted = (not escape_active) and _is_rp_allowlisted_in_snapshot(rp_id, effective_allowlist)
        relying_parties.append(
            {
                "rpId": rp_id,
                "count": count,
                "allowlisted": allowlisted,
            }
        )

    total_credentials = sum(rp_counts.values())
    uhid_present = resolved_uhid.exists()
    uhid_accessible = os.access(resolved_uhid, os.R_OK | os.W_OK) if uhid_present else False
    hid_info = _probe_virtual_hidraw(resolved_hidraw)
    svc_active, svc_state = _probe_passless_service(cmd_runner=runner, skip_systemctl=skip_svc)

    # If virtual FIDO hidraw is live on the host while systemctl was skipped (e.g. isolated D-Bus), treat daemon as active
    effective_service_active = svc_active or (skip_svc and hid_info["virtualKeyPresent"])
    transport_ready = bool(
        uhid_present
        and (hid_info["virtualKeyPresent"] or effective_service_active)
        and not escape_active
    )

    key_rps: dict[str, dict[str, Any]] = {}
    for domain, label in KEY_RP_SPECS:
        cnt = _domain_credential_count(rp_counts, domain)
        allowlisted = (not escape_active) and _is_rp_allowlisted_in_snapshot(domain, effective_allowlist)
        has_local = cnt > 0
        key_rps[domain] = {
            "rpId": domain,
            "label": label,
            "credentialCount": cnt,
            "hasLocalKey": has_local,
            "allowlisted": allowlisted,
            "ready": bool(has_local and transport_ready),
        }

    return {
        "serviceUnit": "passless.service",
        "serviceActive": effective_service_active,
        "serviceState": svc_state,
        "uhidDevice": str(resolved_uhid),
        "uhidPresent": uhid_present,
        "uhidAccessible": uhid_accessible,
        "virtualKeyPresent": hid_info["virtualKeyPresent"],
        "virtualKeyUsbId": hid_info["virtualKeyUsbId"] or "1050:0402",
        "virtualKeyDetectedUsbId": hid_info["virtualKeyUsbId"],
        "virtualKeyName": hid_info["virtualKeyName"] or "YubiKey FIDO",
        "hidrawDevice": hid_info["hidrawDevice"],
        "transportReady": transport_ready,
        "backendType": storage["backendType"],
        "credentialExtension": storage["extension"],
        "configPath": storage["configPath"],
        "configExists": storage["configExists"],
        "storageRoot": storage["storageRoot"],
        "storagePath": storage["storagePath"],
        "storageExists": storage["storageExists"],
        "storageHealthy": storage["storageHealthy"],
        "gpgPolicyPresent": storage["gpgPolicyPresent"],
        "totalCredentials": total_credentials,
        "rpCount": len(rp_counts),
        "rpCounts": rp_counts,
        "relyingParties": relying_parties,
        "keyRps": key_rps,
        "microsoftReady": key_rps["microsoft.com"]["ready"],
        "pingoneReady": key_rps["pingone.com"]["ready"],
        "liveReady": key_rps["live.com"]["ready"],
        "googleReady": key_rps["google.com"]["ready"],
        "enrollmentTargets": list(PASSLESS_ENROLLMENT_TARGETS.values()),
        "secretBytes": 0,
    }


def resolve_enrollment_browser_command(url: str) -> list[str] | None:
    """Resolve a full tabbed browser command (never `--app=`) to open a WebAuthn security-key enrollment URL."""
    override = os.environ.get("HPOS_AUTH_BROWSER", "").strip()
    candidates: list[str] = [override] if override else []
    candidates.extend(BROWSER_CANDIDATES)

    for candidate in candidates:
        if not candidate:
            continue
        binary = (
            candidate
            if os.path.isabs(candidate) and os.access(candidate, os.X_OK)
            else shutil.which(candidate)
        )
        if binary:
            cmd = [binary]
            if os.environ.get("WAYLAND_DISPLAY") and os.path.basename(binary) != "xdg-open":
                cmd.append("--ozone-platform-hint=auto")
            cmd.append(url)
            return cmd

    xdg_open = shutil.which("xdg-open")
    if xdg_open:
        return [xdg_open, url]
    return None


def open_passless_enrollment_target(
    target_id: str,
    *,
    opener: Callable[[list[str]], int | None] | None = None,
) -> dict[str, Any]:
    """Launch a fixed allowlisted WebAuthn security-key enrollment URL in the user's active browser."""
    cleaned_id = (target_id or "").strip().lower()
    if cleaned_id not in PASSLESS_ENROLLMENT_TARGETS:
        allowed = ", ".join(sorted(PASSLESS_ENROLLMENT_TARGETS))
        raise ValueError(f"Unknown enrollment target {target_id!r}; expected one of: {allowed}")

    spec = PASSLESS_ENROLLMENT_TARGETS[cleaned_id]
    url = spec["url"]

    if opener is not None:
        cmd = resolve_enrollment_browser_command(url) or ["xdg-open", url]
        pid = opener(cmd)
        return {
            "ok": True,
            "launched": True,
            "targetId": spec["id"],
            "label": spec["label"],
            "url": url,
            "rpId": spec["rpId"],
            "command": cmd[0],
            "pid": pid,
        }

    cmd = resolve_enrollment_browser_command(url)
    if cmd is None:
        return {
            "ok": True,
            "launched": False,
            "reason": "no_browser_found",
            "targetId": spec["id"],
            "label": spec["label"],
            "url": url,
            "rpId": spec["rpId"],
        }

    try:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        return {
            "ok": True,
            "launched": True,
            "targetId": spec["id"],
            "label": spec["label"],
            "url": url,
            "rpId": spec["rpId"],
            "command": cmd[0],
            "pid": proc.pid,
        }
    except OSError as exc:
        return {
            "ok": True,
            "launched": False,
            "reason": str(exc),
            "targetId": spec["id"],
            "label": spec["label"],
            "url": url,
            "rpId": spec["rpId"],
        }


__all__ = [
    "PASSLESS_BACKEND_EXTENSIONS",
    "PASSLESS_ENROLLMENT_TARGETS",
    "PASSLESS_USB_IDENTITIES",
    "collect_passless_status",
    "default_passless_config_path",
    "default_passless_data_dir",
    "open_passless_enrollment_target",
    "resolve_enrollment_browser_command",
    "scan_passless_credential_dir",
]
