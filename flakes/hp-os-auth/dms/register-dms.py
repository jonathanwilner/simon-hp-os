import json
from pathlib import Path
import shutil
import sys
import tempfile


def save(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = path.stat().st_mode & 0o777 if path.exists() else 0o600
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, prefix=".hpos-auth-", delete=False) as handle:
        temp = Path(handle.name)
        json.dump(data, handle, indent=2)
        handle.write("\n")
    temp.chmod(mode)
    temp.replace(path)


def widget_id(item):
    return item.get("id") if isinstance(item, dict) else item


def deduplicate_widgets(widgets):
    seen = set()
    cleaned = []
    for item in widgets:
        wid = widget_id(item)
        if wid in seen:
            continue
        seen.add(wid)
        cleaned.append(item)
    return cleaned


def reconcile_dir(root: Path, auth_bin: str, escape_bin: str, center_bin: str) -> None:
    root.mkdir(parents=True, exist_ok=True)

    plugin_settings_path = root / "plugin_settings.json"
    plugin_data = {}
    if plugin_settings_path.exists():
        try:
            loaded = json.loads(plugin_settings_path.read_text())
            if isinstance(loaded, dict):
                plugin_data = loaded
        except (OSError, json.JSONDecodeError):
            plugin_data = {}

    entry = plugin_data.get("hpOsAuth")
    if not isinstance(entry, dict):
        entry = {}
    entry.update(
        enabled=True,
        authBin=auth_bin,
        escapeBin=escape_bin,
        centerBin=center_bin,
    )
    plugin_data["hpOsAuth"] = entry
    save(plugin_settings_path, plugin_data)

    settings_path = root / "settings.json"
    if settings_path.exists():
        settings = json.loads(settings_path.read_text())
        for bar in settings.get("barConfigs", []):
            for side in ("leftWidgets", "centerWidgets", "rightWidgets"):
                widgets = bar.get(side)
                if isinstance(widgets, list):
                    bar[side] = deduplicate_widgets(widgets)
            widgets = bar.get("rightWidgets")
            if isinstance(widgets, list) and not any(widget_id(w) == "hpOsAuth" for w in widgets):
                # Place directly after fleetProxy if present, otherwise at start of rightWidgets.
                insert_idx = 0
                for idx, item in enumerate(widgets):
                    if widget_id(item) == "fleetProxy":
                        insert_idx = idx + 1
                        break
                widgets.insert(insert_idx, {"id": "hpOsAuth", "enabled": True})
        save(settings_path, settings)


def sync_plugin_dir(src_root: Path, dst_root: Path) -> None:
    dst_plugins = dst_root / "plugins"
    dst_plugins.mkdir(parents=True, exist_ok=True)
    src_plugin = src_root / "plugins" / "hpOsAuth"
    if not (src_plugin.exists() or src_plugin.is_symlink()):
        return
    dst_plugin = dst_plugins / "hpOsAuth"
    target = src_plugin.resolve()
    if dst_plugin.is_symlink():
        try:
            if dst_plugin.resolve() == target:
                return
        except OSError:
            pass
        dst_plugin.unlink()
    elif dst_plugin.is_dir():
        shutil.rmtree(dst_plugin)
    elif dst_plugin.exists():
        dst_plugin.unlink()
    dst_plugin.symlink_to(target)


def _aliases_same_dir(root: Path, alt_root: Path) -> bool:
    if root == alt_root:
        return True
    if alt_root.exists() or alt_root.is_symlink():
        try:
            if alt_root.resolve() == root.resolve():
                return True
        except OSError:
            pass
    if root.is_symlink():
        try:
            if root.resolve() == alt_root.resolve():
                return True
        except OSError:
            pass
    return False


def reconcile(root_dir: str, auth_bin: str, escape_bin: str, center_bin: str) -> None:
    root = Path(root_dir)
    reconcile_dir(root, auth_bin, escape_bin, center_bin)

    alt_root = root.parent / "dms"
    if not _aliases_same_dir(root, alt_root):
        if alt_root.is_symlink() and not alt_root.exists():
            # Do not overwrite a user-managed broken symlink.
            return
        if not alt_root.exists():
            alt_root.mkdir(parents=True, exist_ok=True)
        if alt_root.is_dir():
            sync_plugin_dir(root, alt_root)
            reconcile_dir(alt_root, auth_bin, escape_bin, center_bin)


if __name__ == "__main__":
    reconcile(sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4])
