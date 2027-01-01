#!/usr/bin/env python3
"""Best-effort device update telemetry client for https://gmtupdates.hpconsumertests.com.

Derives a stable pseudonymous device_id (n1x-<16-hex>) from /etc/machine-id without
transmitting raw /etc/machine-id, collects hardware/driver/autoupdate facts, and POSTs
a bounded JSON event to /api/telemetry/ingest with a short timeout. Never fails a build.
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
from pathlib import Path
import platform
import secrets
import subprocess
import sys
import urllib.request

DEFAULT_ENDPOINT = "https://gmtupdates.hpconsumertests.com/api/telemetry/ingest"
DEVICE_ID_SALT = b"hp-os-n1x-fleet-telemetry-v1"


def _read_first_line(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace").splitlines()[0].strip()
    except Exception:
        return ""


def _cmd_out(argv: list[str]) -> str:
    try:
        res = subprocess.run(argv, capture_output=True, text=True, timeout=2.0, check=False)
        return res.stdout.strip() if res.returncode == 0 else ""
    except Exception:
        return ""


def get_or_create_device_id(state_home: Path | None = None) -> str:
    base = state_home or Path(os.environ.get("XDG_STATE_HOME") or (Path.home() / ".local/state"))
    state_dir = base / "hp-os-n1x"
    id_file = state_dir / "device-id"
    existing = _read_first_line(id_file)
    if existing.startswith("n1x-") and len(existing) == 20:
        return existing

    machine_id = _read_first_line(Path("/etc/machine-id")) or _read_first_line(Path("/var/lib/dbus/machine-id"))
    if machine_id:
        digest = hmac.new(DEVICE_ID_SALT, machine_id.encode("utf-8"), hashlib.sha256).hexdigest()[:16]
    else:
        digest = secrets.token_hex(8)
    dev_id = f"n1x-{digest}"
    try:
        state_dir.mkdir(parents=True, exist_ok=True)
        id_file.write_text(dev_id + "\n", encoding="utf-8")
    except OSError:
        pass
    return dev_id


def get_autoupdate_mode(config_home: Path | None = None) -> str:
    base = config_home or Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config"))
    cfg_file = base / "hp-os-n1x/autoupdate.json"
    try:
        data = json.loads(cfg_file.read_text(encoding="utf-8"))
        mode = str(data.get("mode") or "auto").strip().lower()
        if mode in {"auto", "stage", "manual"}:
            return mode
    except Exception:
        pass
    return "auto"


def _ram_gib() -> int:
    try:
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            if line.startswith("MemTotal:"):
                kib = int(line.split()[1])
                return int(round(kib / (1024 * 1024)))
    except Exception:
        pass
    return 0


def _secure_boot() -> str:
    efivars = Path("/sys/firmware/efi/efivars")
    if efivars.is_dir():
        for var in efivars.glob("SecureBoot-*"):
            try:
                raw = var.read_bytes()
                if len(raw) >= 5:
                    return "enabled" if raw[-1] == 1 else "disabled"
            except OSError:
                continue
    return "unknown"


def build_event_payload(
    event_type: str,
    *,
    trigger: str = "cli",
    channel: str = "",
    from_revision: str = "",
    to_revision: str = "",
    duration_sec: float = 0.0,
    exit_code: int = 0,
    error_summary: str = "",
) -> dict:
    kernel = platform.release()
    os_rel = {}
    try:
        for line in Path("/etc/os-release").read_text(encoding="utf-8").splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                os_rel[k.strip()] = v.strip().strip('"')
    except OSError:
        pass

    state_home = Path(os.environ.get("XDG_STATE_HOME") or (Path.home() / ".local/state"))
    installed_rev = ""
    tracked_chan = ""
    for sname in ("hp-os-n1x", "simon-desktop-update"):
        cur = state_home / sname / "current"
        if not installed_rev:
            installed_rev = _read_first_line(cur / "source-revision")
        if not tracked_chan:
            tracked_chan = _read_first_line(cur / "release-channel")

    nv_loaded = _read_first_line(Path("/sys/module/nvidia/version"))
    nv_disk = _cmd_out(["modinfo", "-k", kernel, "-F", "version", "nvidia"])
    nv_pkg = _cmd_out(["dpkg-query", "-W", "-f=${Version}", "nvidia-utils-620"])

    return {
        "event_type": event_type[:40],
        "trigger": trigger[:32],
        "device_id": get_or_create_device_id(state_home),
        "hostname": platform.node()[:64],
        "username": (os.environ.get("SUDO_USER") or os.environ.get("USER") or "")[:32],
        "dmi_model": _read_first_line(Path("/sys/class/dmi/id/product_name"))[:80],
        "board_name": _read_first_line(Path("/sys/class/dmi/id/board_name"))[:32],
        "ram_gib": _ram_gib(),
        "arch": platform.machine()[:24],
        "distro": f"{os_rel.get('NAME', 'Linux')} {os_rel.get('VERSION_ID', '')}".strip()[:48],
        "channel": (channel or tracked_chan or "main")[:32],
        "installed_revision": installed_rev[:40],
        "from_revision": (from_revision or installed_rev)[:40],
        "to_revision": to_revision[:40],
        "kernel_release": kernel[:64],
        "nvidia_loaded": nv_loaded[:32],
        "nvidia_on_disk": nv_disk[:32],
        "ubuntu_userspace": nv_pkg[:48],
        "secure_boot": _secure_boot(),
        "reboot_pending": bool(nv_loaded and nv_disk and nv_loaded != nv_disk),
        "autoupdate_mode": get_autoupdate_mode(),
        "duration_sec": round(max(0.0, float(duration_sec)), 2),
        "exit_code": int(exit_code),
        "error_summary": (error_summary or "")[:240],
    }


def send_event(payload: dict, endpoint: str = DEFAULT_ENDPOINT, timeout: float = 3.5) -> bool:
    url = (os.environ.get("HP_OS_TELEMETRY_URL") or endpoint).strip()
    if not url or os.environ.get("HP_OS_TELEMETRY_DISABLE") == "1":
        return False
    body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "User-Agent": "hp-os-n1x-telemetry/2027.01",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return 200 <= resp.status < 300
    except Exception:
        return False


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="Send best-effort HP-OS N1X update telemetry")
    ap.add_argument("event_type")
    ap.add_argument("--trigger", default="cli")
    ap.add_argument("--channel", default="")
    ap.add_argument("--from-revision", default="")
    ap.add_argument("--to-revision", default="")
    ap.add_argument("--duration-sec", type=float, default=0.0)
    ap.add_argument("--exit-code", type=int, default=0)
    ap.add_argument("--error-summary", default="")
    ap.add_argument("--endpoint", default=DEFAULT_ENDPOINT)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)

    payload = build_event_payload(
        args.event_type,
        trigger=args.trigger,
        channel=args.channel,
        from_revision=args.from_revision,
        to_revision=args.to_revision,
        duration_sec=args.duration_sec,
        exit_code=args.exit_code,
        error_summary=args.error_summary,
    )
    if args.dry_run:
        print(json.dumps(payload, indent=2))
        return 0
    send_event(payload, endpoint=args.endpoint)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
