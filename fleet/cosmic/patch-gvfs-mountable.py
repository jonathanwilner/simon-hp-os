"""Idempotently patch cosmic-files src/mounter/gvfs.rs for GVFS SMB target-uri resolution."""
from pathlib import Path
import sys


def patch_gvfs_text(txt: str) -> tuple[str, bool]:
    """Return (patched_text, changed). Raises RuntimeError if expected hunks do not match."""
    if "is_shortcut_or_mountable" in txt:
        return txt, False

    scan_marker = 'const SCAN_ATTRIBUTES: &str = "'
    if scan_marker in txt:
        start = txt.index(scan_marker)
        end = txt.index('";', start) + 2
        scan_block = txt[start:end]
        if "standard::target-uri" not in scan_block:
            anchor = "standard::type,\\\n"
            if scan_block.count(anchor) != 1:
                raise RuntimeError(
                    f"Expected 1 {anchor!r} in SCAN_ATTRIBUTES, found {scan_block.count(anchor)}"
                )
            scan_block = scan_block.replace(
                anchor, "standard::type,\\\nstandard::target-uri,\\\n", 1
            )
            txt = txt[:start] + scan_block + txt[end:]

    old_location = (
        "        let uri = String::from(file.child(info.name()).uri());\n"
        "\n"
        "        //TODO: what is the best way to resolve shortcuts?\n"
        "        let location = Location::Network(uri, display_name.clone(), file.child(&name).path());"
    )
    new_location = (
        "        let is_shortcut_or_mountable = matches!(\n"
        "            info.file_type(),\n"
        "            gio::FileType::Shortcut | gio::FileType::Mountable\n"
        "        );\n"
        "        let child_file = if is_shortcut_or_mountable\n"
        "            && let Some(target_uri) = info.attribute_as_string(TARGET_URI_ATTRIBUTE)\n"
        "        {\n"
        "            gio::File::for_uri(&target_uri)\n"
        "        } else {\n"
        "            file.child(info.name())\n"
        "        };\n"
        "        let uri = String::from(child_file.uri());\n"
        "        let child_path = child_file.path();\n"
        "\n"
        "        let location = Location::Network(uri, display_name.clone(), child_path.clone());"
    )
    if txt.count(old_location) != 1:
        raise RuntimeError(
            f"Expected 1 shortcut/location block in gvfs.rs, found {txt.count(old_location)}"
        )
    txt = txt.replace(old_location, new_location, 1)

    old_meta_1_0 = (
        "        let metadata = if !force_dir"
        " && !info.boolean(gio::FILE_ATTRIBUTE_FILESYSTEM_REMOTE) {"
    )
    new_meta_1_0 = (
        "        let metadata = if !force_dir"
        " && !is_shortcut_or_mountable"
        " && !info.boolean(gio::FILE_ATTRIBUTE_FILESYSTEM_REMOTE) {"
    )
    old_meta_1_11 = "        let metadata = if force_dir {"
    new_meta_1_11 = "        let metadata = if force_dir || is_shortcut_or_mountable {"
    c_1_0 = txt.count(old_meta_1_0)
    c_1_11 = txt.count(old_meta_1_11)
    if (c_1_0, c_1_11) == (1, 0):
        txt = txt.replace(old_meta_1_0, new_meta_1_0, 1)
    elif (c_1_0, c_1_11) == (0, 1):
        txt = txt.replace(old_meta_1_11, new_meta_1_11, 1)
    else:
        raise RuntimeError(
            f"Expected one metadata branch (1.0.x or 1.11.x), found ({c_1_0}, {c_1_11})"
        )

    old_child_path = "if let Some(path) = file.child(&name).path() {"
    new_child_path = "if let Some(path) = child_path {"
    if txt.count(old_child_path) != 1:
        raise RuntimeError(
            f"Expected 1 child path check in gvfs.rs, found {txt.count(old_child_path)}"
        )
    txt = txt.replace(old_child_path, new_child_path, 1)

    old_hidden = "let hidden = name.starts_with('.')"
    new_hidden = "let hidden = (!is_shortcut_or_mountable && name.starts_with('.'))"
    if txt.count(old_hidden) != 1:
        raise RuntimeError(
            f"Expected 1 hidden check in gvfs.rs, found {txt.count(old_hidden)}"
        )
    txt = txt.replace(old_hidden, new_hidden, 1)

    old_scan = "network_scan(&uri, sizes)"
    new_scan = "network_scan(&resolved_uri, sizes)"
    if txt.count(old_scan) != 2:
        raise RuntimeError(
            f"Expected 2 {old_scan!r} calls in Cmd::NetworkScan, found {txt.count(old_scan)}"
        )
    txt = txt.replace(old_scan, new_scan)

    return txt, True


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        raise SystemExit("Usage: patch-gvfs-mountable.py <path/to/src/mounter/gvfs.rs>")
    target = Path(args[0])
    original = target.read_text(encoding="utf-8")
    patched, changed = patch_gvfs_text(original)
    if not changed:
        print("gvfs.rs already patched; skipping")
        return 0
    target.chmod(target.stat().st_mode | 0o200)
    target.write_text(patched, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
