"""Reconcile BlueBubbles dock pinning, tray settings, and notifications across the fleet."""
import argparse
import json
import os
from pathlib import Path
import sys
import tempfile


BASE_REQUIRED_PREFS = {
    "desktopNotifications": True,
    "notifyOnChatList": True,
    "hideTextPreviews": False,
    "hideMessageContent": False,
    "redactedMode": False,
    "flutter.desktopNotifications": True,
    "flutter.notifyOnChatList": True,
}

HPOS_DOCK_TRAY_PREFS = {
    "closeToTray": False,
    "minimizeToTray": False,
    "flutter.closeToTray": False,
    "flutter.minimizeToTray": False,
}

DMS_TOPBAR_TRAY_PREFS = {
    "closeToTray": True,
    "minimizeToTray": True,
    "flutter.closeToTray": True,
    "flutter.minimizeToTray": True,
    "titleBarStyle": 1,
    "flutter.titleBarStyle": 1,
}


def _atomic_write_json(path: Path, data: dict) -> None:
    resolved = path.resolve()
    fd, temporary = tempfile.mkstemp(prefix=".fleet-bb-", dir=resolved.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(data, stream, indent=2)
            stream.write("\n")
        os.chmod(temporary, resolved.stat().st_mode & 0o777)
        os.replace(temporary, resolved)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def detect_tray_mode(config_home: Path, requested_mode: str = "auto") -> str:
    if requested_mode in ("dms-tray", "hpos-dock"):
        return requested_mode
    for rel in ("DankMaterialShell/settings.json", "dms/settings.json"):
        if (config_home / rel).exists():
            return "dms-tray"
    return "hpos-dock"


def reconcile_hpos_config(config_path: Path) -> bool:
    """Keep BlueBubbles pinned in the HP-OS dock and notifications enabled in the Iris bar."""
    if not config_path.is_file():
        return False
    resolved = config_path.resolve()
    data = json.loads(resolved.read_text(encoding="utf-8"))
    changed = False

    dock = data.setdefault("dock", {})
    if isinstance(dock, dict):
        ignored = dock.get("ignoredAppRegexes")
        if isinstance(ignored, list):
            filtered = [item for item in ignored if "bluebubbles" not in str(item).lower()]
            if filtered != ignored:
                dock["ignoredAppRegexes"] = filtered
                changed = True

        pinned = dock.get("pinnedApps")
        if pinned is None:
            dock["pinnedApps"] = ["bluebubbles"]
            changed = True
        elif isinstance(pinned, list):
            if not any("bluebubbles" in str(item).lower() for item in pinned):
                dock["pinnedApps"] = pinned + ["bluebubbles"]
                changed = True

    iris = data.get("iris")
    if isinstance(iris, dict):
        bar = iris.get("bar")
        if isinstance(bar, dict):
            pieces = bar.get("pieces")
            if isinstance(pieces, list) and "notifications" not in pieces:
                bar["pieces"] = pieces + ["notifications"]
                changed = True

    if changed:
        _atomic_write_json(resolved, data)
    return changed


def reconcile_bluebubbles_prefs(prefs_path: Path, tray_mode: str = "hpos-dock") -> bool:
    """Configure close/minimize-to-tray for the active shell and enable desktop notifications."""
    if not prefs_path.is_file():
        return False
    resolved = prefs_path.resolve()
    data = json.loads(resolved.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        return False

    target_prefs = dict(BASE_REQUIRED_PREFS)
    if tray_mode == "dms-tray":
        target_prefs.update(DMS_TOPBAR_TRAY_PREFS)
    else:
        target_prefs.update(HPOS_DOCK_TRAY_PREFS)

    changed = False
    for key, value in target_prefs.items():
        if data.get(key) != value or type(data.get(key)) is not type(value):
            data[key] = value
            changed = True

    if changed:
        _atomic_write_json(resolved, data)
    return changed


def reconcile_all(
    home_dir: Path | None = None,
    xdg_config_home: Path | None = None,
    xdg_data_home: Path | None = None,
    tray_mode: str = "auto",
) -> dict[str, bool]:
    home = home_dir or Path.home()
    config_home = xdg_config_home or Path(os.environ.get("XDG_CONFIG_HOME") or (home / ".config"))
    data_home = xdg_data_home or Path(os.environ.get("XDG_DATA_HOME") or (home / ".local/share"))
    effective_mode = detect_tray_mode(config_home, tray_mode)

    return {
        "hpos_config": reconcile_hpos_config(config_home / "hp-os/config.json"),
        "native_prefs": reconcile_bluebubbles_prefs(
            data_home / "app.bluebubbles.BlueBubbles/shared_preferences.json",
            tray_mode=effective_mode,
        ),
        "flatpak_prefs": reconcile_bluebubbles_prefs(
            home / ".var/app/app.bluebubbles.BlueBubbles/data/app.bluebubbles.BlueBubbles/shared_preferences.json",
            tray_mode=effective_mode,
        ),
    }


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("home", nargs="?", default=None)
    ap.add_argument("config_home", nargs="?", default=None)
    ap.add_argument("data_home", nargs="?", default=None)
    ap.add_argument("--tray-mode", choices=["auto", "dms-tray", "hpos-dock"], default="auto")
    args = ap.parse_args(argv[1:])
    home = Path(args.home) if args.home else None
    config_home = Path(args.config_home) if args.config_home else None
    data_home = Path(args.data_home) if args.data_home else None
    reconcile_all(home, config_home, data_home, tray_mode=args.tray_mode)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
