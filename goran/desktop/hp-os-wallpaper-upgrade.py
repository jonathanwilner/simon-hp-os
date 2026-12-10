"""Upgrade legacy low-resolution HarmonyOS 7 wallpapers to the high-resolution fleet stock set."""
import json
import os
from pathlib import Path
import stat
import sys
import tempfile


DEFAULT_HIRES = Path.home() / "Pictures/Wallpapers/HP-OS/matebook-fold-01-22549.png"


def is_legacy_lowres(wallpaper_path: str) -> bool:
    if not wallpaper_path:
        return False
    p = Path(wallpaper_path)
    name = p.name.lower()
    if "harmonyos7-originals" in wallpaper_path.lower():
        return True
    if name.startswith("home_wallpaper_") and name.endswith(".jpg"):
        return True
    if name == "hpos-wallpaper.png" and (
        wallpaper_path.startswith("/nix/store/")
        or wallpaper_path.endswith("/assets/hpos-wallpaper.png")
    ):
        return True
    return False


def upgrade(config_path: str, target_wallpaper: str | None = None) -> bool:
    path = Path(config_path).resolve()
    if not path.is_file():
        return False
    target = Path(target_wallpaper) if target_wallpaper else DEFAULT_HIRES
    if not target.exists():
        return False

    data = json.loads(path.read_text())
    bg = data.get("background")
    if not isinstance(bg, dict):
        return False

    current = str(bg.get("wallpaperPath") or "")
    if not is_legacy_lowres(current):
        return False

    bg["wallpaperPath"] = str(target)
    fd, temporary = tempfile.mkstemp(prefix=".wallpaper-upgrade-", dir=path.parent)
    try:
        os.fchmod(fd, stat.S_IMODE(path.stat().st_mode))
        with os.fdopen(fd, "w") as stream:
            json.dump(data, stream, indent=2)
            stream.write("\n")
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return True


if __name__ == "__main__":
    for filename in sys.argv[1:]:
        upgrade(filename)
