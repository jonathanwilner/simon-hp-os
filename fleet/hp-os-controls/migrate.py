"""One-time, atomic migration of portable HP-OS controls; retain user settings."""
import json
import os
from pathlib import Path
import sys
import tempfile


DEFAULT_HIRES_WALLPAPER = Path.home() / 'Pictures/Wallpapers/HP-OS/matebook-fold-01-22549.png'


def _atomic_write_json(path: Path, data: dict, prefix: str) -> None:
    fd, temporary = tempfile.mkstemp(prefix=prefix, dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as stream:
            json.dump(data, stream, indent=2)
            stream.write('\n')
        os.chmod(temporary, path.stat().st_mode & 0o777)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def is_upgradable_stock_wallpaper(wallpaper_path: str) -> bool:
    if not wallpaper_path:
        return False
    p = Path(wallpaper_path)
    name = p.name.lower()
    if 'harmonyos7-originals' in wallpaper_path.lower():
        return True
    if name.startswith('home_wallpaper_') and name.endswith('.jpg'):
        return True
    if name == 'hpos-wallpaper.png' and (
        wallpaper_path.startswith('/nix/store/')
        or wallpaper_path.endswith('/assets/hpos-wallpaper.png')
    ):
        return True
    return False


def migrate_apps(config_path, marker_path):
    path, marker = Path(config_path), Path(marker_path)
    if marker.exists() or not path.is_file():
        return
    path = path.resolve()
    data = json.loads(path.read_text())
    apps = data.setdefault('apps', {})
    replacements = {
        'network': ('kitty -1 fish -c nmtui', 'nm-connection-editor'),
        'networkEthernet': ('kcmshell6 kcm_networkmanagement', 'nm-connection-editor'),
        'browser': ('firefox', 'google-chrome-stable'),
        'terminal': ('kitty', 'ghostty'),
    }
    changed = False
    for key, (previous, replacement) in replacements.items():
        if key not in apps or apps[key] == previous:
            apps[key] = replacement
            changed = True
    if changed:
        _atomic_write_json(path, data, '.fleet-apps-')
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text('1\n')


def migrate_audio_protection(config_path, marker_path):
    path, marker = Path(config_path), Path(marker_path)
    if marker.exists() or not path.is_file():
        return
    path = path.resolve()
    data = json.loads(path.read_text())
    protection = data.setdefault('audio', {}).setdefault('protection', {})
    if protection.get('maxAllowedIncrease', 10) == 10:
        protection['maxAllowedIncrease'] = 11
        _atomic_write_json(path, data, '.fleet-audio-')
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text('1\n')


def migrate_wallpaper(config_path, marker_path, target_wallpaper=None):
    path, marker = Path(config_path), Path(marker_path)
    if marker.exists() or not path.is_file():
        return
    env_target = os.environ.get('HP_OS_FLEET_HIRES_WALLPAPER')
    target = Path(target_wallpaper or env_target) if (target_wallpaper or env_target) else DEFAULT_HIRES_WALLPAPER
    if not target.exists():
        return
    path = path.resolve()
    data = json.loads(path.read_text())
    bg = data.get('background')
    if isinstance(bg, dict):
        current = str(bg.get('wallpaperPath') or '')
        if is_upgradable_stock_wallpaper(current):
            bg['wallpaperPath'] = str(target)
            _atomic_write_json(path, data, '.fleet-wallpaper-')
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text('1\n')


def migrate(config_path, marker_path, power_supply=Path('/sys/class/power_supply'), target_wallpaper=None):
    path, marker = Path(config_path), Path(marker_path)
    migrate_apps(path, marker.with_name('desktop-app-commands-v1'))
    migrate_audio_protection(path, marker.with_name('desktop-audio-protection-v1'))
    migrate_wallpaper(path, marker.with_name('desktop-wallpaper-hires-v1'), target_wallpaper=target_wallpaper)
    if marker.exists() or not path.is_file():
        return
    # Resolve writable external configurations without replacing their symlink.
    path = path.resolve()
    data = json.loads(path.read_text())
    bar = data.setdefault('iris', {}).setdefault('bar', {})
    pieces = bar.setdefault('pieces', ['sound'])
    if not isinstance(pieces, list):
        raise ValueError('iris.bar.pieces must be a list')
    battery = any(p.read_text().strip() == 'Battery'
                  for p in Path(power_supply).glob('*/type'))
    for name in (['battery'] if battery else []) + ['notifications']:
        if name not in pieces:
            pieces.append(name)
    protection = data.setdefault('audio', {}).setdefault('protection', {})
    if protection.get('maxAllowedIncrease', 10) == 10:
        protection['maxAllowedIncrease'] = 11
    # Replace the inherited Dolphin pin only. Preserve deliberately unpinned
    # file managers, other applications, their order, and custom dock settings.
    dock = data.get('dock', {})
    pins = dock.get('pinnedApps')
    if isinstance(pins, list):
        result = []
        for pin in pins:
            replacement = ('com.system76.CosmicFiles' if pin in
                           ('org.kde.dolphin', 'org.kde.dolphin.desktop') else pin)
            if replacement not in result:
                result.append(replacement)
        dock['pinnedApps'] = result
    _atomic_write_json(path, data, '.fleet-controls-')
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text('1\n')


if __name__ == '__main__':
    migrate(*sys.argv[1:])
