import json
from pathlib import Path
import shutil
import sys
import tempfile


def save(path: Path, data: dict) -> None:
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
    plugin_data = json.loads(plugin_settings_path.read_text()) if plugin_settings_path.exists() else {}
    plugin_data.setdefault("hpOsAuth", {}).update(
        enabled=True,
        authBin=auth_bin,
        escapeBin=escape_bin,
        centerBin=center_bin,
    )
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
    src_plugin = src_root / "plugins" / "hpOsAuth"
    if not (src_plugin.exists() or src_plugin.is_symlink()):
        return
    dst_plugins = dst_root / "plugins"
    dst_plugins.mkdir(parents=True, exist_ok=True)
    dst_plugin = dst_plugins / "hpOsAuth"
    target = src_plugin.resolve()
    if dst_plugin.is_symlink():
        if dst_plugin.resolve() == target:
            return
        dst_plugin.unlink()
    elif dst_plugin.is_dir():
        shutil.rmtree(dst_plugin)
    elif dst_plugin.exists():
        dst_plugin.unlink()
    dst_plugin.symlink_to(target)


def reconcile(root_dir: str, auth_bin: str, escape_bin: str, center_bin: str) -> None:
    root = Path(root_dir)
    reconcile_dir(root, auth_bin, escape_bin, center_bin)

    alt_root = root.parent / "dms"
    if alt_root != root and alt_root.exists():
        is_same = False
        try:
            is_same = alt_root.resolve() == root.resolve()
        except OSError:
            is_same = False
        if not is_same and alt_root.is_dir():
            sync_plugin_dir(root, alt_root)
            reconcile_dir(alt_root, auth_bin, escape_bin, center_bin)


if __name__ == "__main__":
    reconcile(sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4])
