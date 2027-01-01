"""Reconcile BlueBubbles dock pinning, tray settings, and notifications across the fleet."""
import json
import os
from pathlib import Path
import sys
import tempfile


REQUIRED_PREFS = {
    "desktopNotifications": True,
    "notifyOnChatList": True,
    "hideTextPreviews": False,
    "hideMessageContent": False,
    "redactedMode": False,
    "flutter.closeToTray": False,
    "flutter.minimizeToTray": False,
    "flutter.desktopNotifications": True,
    "flutter.notifyOnChatList": True,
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


def reconcile_bluebubbles_prefs(prefs_path: Path) -> bool:
    """Disable close/minimize-to-tray and enable desktop notifications in BlueBubbles."""
    if not prefs_path.is_file():
        return False
    resolved = prefs_path.resolve()
    data = json.loads(resolved.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        return False

    changed = False
    for key, value in REQUIRED_PREFS.items():
        if data.get(key) is not value:
            data[key] = value
            changed = True

    if changed:
        _atomic_write_json(resolved, data)
    return changed


def reconcile_all(
    home_dir: Path | None = None,
    xdg_config_home: Path | None = None,
    xdg_data_home: Path | None = None,
) -> dict[str, bool]:
    home = home_dir or Path.home()
    config_home = xdg_config_home or Path(os.environ.get("XDG_CONFIG_HOME") or (home / ".config"))
    data_home = xdg_data_home or Path(os.environ.get("XDG_DATA_HOME") or (home / ".local/share"))

    return {
        "hpos_config": reconcile_hpos_config(config_home / "hp-os/config.json"),
        "native_prefs": reconcile_bluebubbles_prefs(
            data_home / "app.bluebubbles.BlueBubbles/shared_preferences.json"
        ),
        "flatpak_prefs": reconcile_bluebubbles_prefs(
            home / ".var/app/app.bluebubbles.BlueBubbles/data/app.bluebubbles.BlueBubbles/shared_preferences.json"
        ),
    }


def main(argv: list[str]) -> int:
    home = Path(argv[1]) if len(argv) > 1 else None
    config_home = Path(argv[2]) if len(argv) > 2 else None
    data_home = Path(argv[3]) if len(argv) > 3 else None
    reconcile_all(home, config_home, data_home)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
