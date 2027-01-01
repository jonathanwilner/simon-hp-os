#!/usr/bin/env python3
"""Pin HP-OS N1X Updater in the HP-OS dock and materialize post-install Desktop links."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

PORTAL_URL = "https://gmtupdates.hpconsumertests.com/"


def _atomic_write_json(path: Path, data: dict) -> None:
    resolved = path.resolve()
    fd, tmp_name = tempfile.mkstemp(prefix=".hpos-updater-pin-", dir=resolved.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2)
            handle.write("\n")
        os.chmod(tmp_name, resolved.stat().st_mode & 0o777)
        os.replace(tmp_name, resolved)
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)


def _desktop_exec_quote(raw_path: str) -> str:
    escaped = (
        raw_path.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("`", "\\`")
        .replace("$", "\\$")
        .replace("%", "%%")
    )
    return f'"{escaped}"'


def resolve_desktop_dir(home_dir: Path, config_home: Path | None = None) -> Path:
    cfg = config_home or (home_dir / ".config")
    user_dirs = cfg / "user-dirs.dirs"
    if user_dirs.is_file():
        for line in user_dirs.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if line.startswith("XDG_DESKTOP_DIR="):
                val = line.split("=", 1)[1].strip().strip('"').strip("'")
                val = re.sub(r"^\$HOME(?=/|$)", str(home_dir), val)
                if val:
                    return Path(val)
    return home_dir / "Desktop"


def reconcile_hpos_dock(config_path: Path) -> bool:
    """Ensure hp-os-n1x-updater is pinned in ~/.config/hp-os/config.json when present."""
    if not config_path.is_file():
        return False
    try:
        data = json.loads(config_path.read_text(encoding="utf-8"))
    except Exception:
        return False
    if not isinstance(data, dict):
        return False

    changed = False
    dock = data.setdefault("dock", {})
    if isinstance(dock, dict):
        ignored = dock.get("ignoredAppRegexes")
        if isinstance(ignored, list):
            filtered = [
                item
                for item in ignored
                if "hp-os-n1x-updater" not in str(item).lower()
                and "hp-os-n1x-rollback" not in str(item).lower()
            ]
            if filtered != ignored:
                dock["ignoredAppRegexes"] = filtered
                changed = True

        pinned = dock.get("pinnedApps")
        if pinned is None:
            dock["pinnedApps"] = ["hp-os-n1x-updater"]
            changed = True
        elif isinstance(pinned, list):
            if not any(str(item) == "hp-os-n1x-updater" for item in pinned):
                dock["pinnedApps"] = pinned + ["hp-os-n1x-updater"]
                changed = True

    if changed:
        _atomic_write_json(config_path, data)
    return changed


def _mark_trusted(path: Path) -> None:
    gio = shutil.which("gio")
    if not gio:
        return
    if not (os.environ.get("DBUS_SESSION_BUS_ADDRESS") or os.environ.get("XDG_RUNTIME_DIR")):
        return
    subprocess.run(
        [gio, "set", str(path), "metadata::trusted", "true"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=2,
        check=False,
    )


def install_desktop_shortcuts(
    home_dir: Path,
    updater_exec: str,
    config_home: Path | None = None,
) -> list[Path]:
    desktop_dir = resolve_desktop_dir(home_dir, config_home)
    desktop_dir.mkdir(parents=True, exist_ok=True)
    quoted_exec = _desktop_exec_quote(updater_exec)

    entries = {
        "hp-os-n1x-updater.desktop": (
            "[Desktop Entry]\n"
            "Version=1.0\n"
            "Type=Application\n"
            "Name=HP-OS N1X Updater\n"
            "Comment=Manage HP-OS N1X automatic updates and NVIDIA 620.85.02 driver\n"
            f"Exec={quoted_exec} %u\n"
            "Icon=system-software-update\n"
            "Terminal=false\n"
            "Categories=System;Settings;PackageManager;\n"
            "StartupNotify=true\n"
        ),
        "hp-os-n1x-rollback.desktop": (
            "[Desktop Entry]\n"
            "Version=1.0\n"
            "Type=Application\n"
            "Name=HP-OS Rollback\n"
            "Comment=Restore a previous Home Manager desktop generation\n"
            f"Exec={quoted_exec} --rollback-gui\n"
            "Icon=edit-undo\n"
            "Terminal=false\n"
            "Categories=System;Settings;PackageManager;\n"
            "StartupNotify=true\n"
        ),
        "hp-os-updates-portal.desktop": (
            "[Desktop Entry]\n"
            "Version=1.0\n"
            "Type=Application\n"
            "Name=HP-OS Updates Portal\n"
            "Comment=Open gmtupdates.hpconsumertests.com updater and analytics portal\n"
            f"Exec=xdg-open {PORTAL_URL}\n"
            "Icon=web-browser\n"
            "Terminal=false\n"
            "Categories=System;Settings;\n"
            "StartupNotify=true\n"
        ),
    }

    written: list[Path] = []
    for filename, content in entries.items():
        dest = desktop_dir / filename
        dest.write_text(content, encoding="utf-8")
        dest.chmod(0o755)
        _mark_trusted(dest)
        written.append(dest)
    return written


def default_updater_exec(home_dir: Path) -> str:
    candidates = [
        home_dir / ".nix-profile/bin/hp-os-n1x-updater",
        home_dir / ".local/state/nix/profiles/home-manager/home-path/bin/hp-os-n1x-updater",
        Path("/usr/bin/hp-os-n1x-updater"),
    ]
    for c in candidates:
        if c.exists():
            return str(c)
    found = shutil.which("hp-os-n1x-updater")
    return found or "/usr/bin/hp-os-n1x-updater"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Pin HP-OS N1X Updater to dock and Desktop")
    parser.add_argument("--home", default="")
    parser.add_argument("--config-home", default="")
    parser.add_argument("--updater-exec", default="")
    parser.add_argument("--dock-only", action="store_true")
    args = parser.parse_args(argv)

    home_dir = Path(args.home) if args.home else Path.home()
    cfg_home = (
        Path(args.config_home)
        if args.config_home
        else Path(os.environ.get("XDG_CONFIG_HOME") or (home_dir / ".config"))
    )
    updater_exec = args.updater_exec or default_updater_exec(home_dir)

    reconcile_hpos_dock(cfg_home / "hp-os/config.json")
    if not args.dock_only:
        install_desktop_shortcuts(home_dir, updater_exec, cfg_home)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
