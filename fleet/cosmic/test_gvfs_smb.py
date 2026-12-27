"""Self-tests for cosmic-files-gvfs SMB target-uri patcher and smart D-Bus wrapper."""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
PATCHER_PATH = HERE / "patch-gvfs-mountable.py"
WRAPPER_TEMPLATE_PATH = HERE / "cosmic-files-wrapper.sh.in"

spec = importlib.util.spec_from_file_location("patch_gvfs_mountable", PATCHER_PATH)
patcher = importlib.util.module_from_spec(spec)
assert spec.loader is not None
spec.loader.exec_module(patcher)

FIXTURE_1_0_16 = """\
const TARGET_URI_ATTRIBUTE: &str = "standard::target-uri";

fn network_scan(uri: &str, sizes: IconSizes) -> Result<Vec<tab::Item>, String> {
    let force_dir = uri.starts_with("network:///");
    let (_, file) = resolve_uri(uri);
    let hidden_files: Box<[String]> = Box::from([]);
    let mut items = Vec::new();
    for info_res in file
        .enumerate_children("*", gio::FileQueryInfoFlags::NONE, gio::Cancellable::NONE)
        .map_err(err_str)?
    {
        let info = info_res.map_err(err_str)?;
        let name = info.name().to_string_lossy().into_owned();
        let display_name = String::from(info.display_name());

        let uri = String::from(file.child(info.name()).uri());

        //TODO: what is the best way to resolve shortcuts?
        let location = Location::Network(uri, display_name.clone(), file.child(&name).path());

        let metadata = if !force_dir && !info.boolean(gio::FILE_ATTRIBUTE_FILESYSTEM_REMOTE) {
            let mtime = info.attribute_uint64(gio::FILE_ATTRIBUTE_TIME_MODIFIED);
            let is_dir = matches!(info.file_type(), gio::FileType::Directory);
            let size_opt = (!is_dir).then_some(info.size() as u64);
            let mut children_opt = None;

            if is_dir {
                if let Some(path) = file.child(&name).path() {
                    children_opt = Some(0);
                } else {
                    children_opt = Some(0);
                }
            }
            ItemMetadata::GvfsPath {
                mtime,
                size_opt,
                children_opt,
            }
        } else {
            ItemMetadata::SimpleDir { entries: 0 }
        };

        // Check if item is hidden
        let hidden = name.starts_with('.')
            || info.boolean(gio::FILE_ATTRIBUTE_STANDARD_IS_HIDDEN)
            || hidden_files.contains(&name);
    }
    Ok(items)
}

fn handle_cmd() {
    match command {
        Cmd::NetworkScan(uri, sizes, items_tx) => {
            let (resolved_uri, file) = resolve_uri(&uri);
            if needs_mount {
                items_tx.blocking_send(network_scan(&uri, sizes)).unwrap();
            } else {
                items_tx.send(network_scan(&uri, sizes)).await.unwrap();
            }
        }
    }
}
"""

FIXTURE_1_11_0 = """\
const TARGET_URI_ATTRIBUTE: &str = "standard::target-uri";

// Attributes requested when listing a network directory.
const SCAN_ATTRIBUTES: &str = "standard::name,\\
standard::display-name,\\
standard::type,\\
standard::size,\\
standard::icon,\\
standard::is-hidden,\\
time::modified";

fn network_scan(uri: &str, sizes: IconSizes) -> Result<Vec<tab::Item>, String> {
    let force_dir = uri.starts_with("network:///");
    let (_, file) = resolve_uri(uri);
    let hidden_files: Box<[String]> = Box::from([]);
    let remote = true;
    let mut items = Vec::new();
    for info_res in file
        .enumerate_children(
            SCAN_ATTRIBUTES,
            gio::FileQueryInfoFlags::NONE,
            gio::Cancellable::NONE,
        )
        .map_err(err_str)?
    {
        let info = info_res.map_err(err_str)?;
        let name = info.name().to_string_lossy().into_owned();
        let display_name = String::from(info.display_name());

        let uri = String::from(file.child(info.name()).uri());

        //TODO: what is the best way to resolve shortcuts?
        let location = Location::Network(uri, display_name.clone(), file.child(&name).path());

        let metadata = if force_dir {
            ItemMetadata::SimpleDir { entries: 0 }
        } else {
            let mtime = info.attribute_uint64(gio::FILE_ATTRIBUTE_TIME_MODIFIED);
            let is_dir = matches!(info.file_type(), gio::FileType::Directory);
            let size_opt = (!is_dir).then_some(info.size() as u64);
            let mut children_opt = None;

            if is_dir && !remote {
                if let Some(path) = file.child(&name).path() {
                    children_opt = Some(0);
                } else {
                    children_opt = Some(0);
                }
            }
            ItemMetadata::GvfsPath {
                mtime,
                size_opt,
                children_opt,
                is_dir,
            }
        };

        // Check if item is hidden
        let hidden = name.starts_with('.')
            || info.boolean(gio::FILE_ATTRIBUTE_STANDARD_IS_HIDDEN)
            || hidden_files.contains(&name);
    }
    Ok(items)
}

fn handle_cmd() {
    match command {
        Cmd::NetworkScan(uri, sizes, items_tx) => {
            let (resolved_uri, file) = resolve_uri(&uri);
            if needs_mount {
                items_tx.blocking_send(network_scan(&uri, sizes)).unwrap();
            } else {
                items_tx.send(network_scan(&uri, sizes)).await.unwrap();
            }
        }
    }
}
"""


class GvfsMountablePatchTests(unittest.TestCase):
    def test_patches_1_0_16_and_is_idempotent(self):
        patched, changed = patcher.patch_gvfs_text(FIXTURE_1_0_16)
        self.assertTrue(changed)
        self.assertNotIn("SCAN_ATTRIBUTES", patched)
        self.assertIn("gio::FileType::Shortcut | gio::FileType::Mountable", patched)
        self.assertIn(
            "let location = Location::Network(uri, display_name.clone(), child_path.clone());",
            patched,
        )
        self.assertIn(
            "let metadata = if !force_dir && !is_shortcut_or_mountable"
            " && !info.boolean(gio::FILE_ATTRIBUTE_FILESYSTEM_REMOTE) {",
            patched,
        )
        self.assertIn("if let Some(path) = child_path {", patched)
        self.assertIn(
            "let hidden = (!is_shortcut_or_mountable && name.starts_with('.'))",
            patched,
        )
        self.assertEqual(patched.count("network_scan(&resolved_uri, sizes)"), 2)
        self.assertNotIn("network_scan(&uri, sizes)", patched)

        second, changed_again = patcher.patch_gvfs_text(patched)
        self.assertFalse(changed_again)
        self.assertEqual(second, patched)

    def test_patches_1_11_0_including_scan_attributes_and_is_idempotent(self):
        patched, changed = patcher.patch_gvfs_text(FIXTURE_1_11_0)
        self.assertTrue(changed)
        self.assertIn(
            'const SCAN_ATTRIBUTES: &str = "standard::name,\\\n'
            "standard::display-name,\\\n"
            "standard::type,\\\n"
            "standard::target-uri,\\\n"
            "standard::size,\\\n",
            patched,
        )
        self.assertIn("let metadata = if force_dir || is_shortcut_or_mountable {", patched)
        self.assertIn("if let Some(path) = child_path {", patched)
        self.assertIn(
            "let hidden = (!is_shortcut_or_mountable && name.starts_with('.'))",
            patched,
        )
        self.assertEqual(patched.count("network_scan(&resolved_uri, sizes)"), 2)
        self.assertNotIn("network_scan(&uri, sizes)", patched)

        second, changed_again = patcher.patch_gvfs_text(patched)
        self.assertFalse(changed_again)
        self.assertEqual(second, patched)

    def test_cli_handles_readonly_file_and_skips_already_patched(self):
        with tempfile.TemporaryDirectory() as tmp:
            gvfs_rs = Path(tmp) / "gvfs.rs"
            gvfs_rs.write_text(FIXTURE_1_11_0, encoding="utf-8")
            gvfs_rs.chmod(0o444)

            first = subprocess.run(
                [sys.executable, str(PATCHER_PATH), str(gvfs_rs)],
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertEqual(first.stdout.strip(), "")
            patched_content = gvfs_rs.read_text(encoding="utf-8")
            self.assertIn("is_shortcut_or_mountable", patched_content)

            gvfs_rs.chmod(0o444)
            second = subprocess.run(
                [sys.executable, str(PATCHER_PATH), str(gvfs_rs)],
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertIn("gvfs.rs already patched; skipping", second.stdout)
            self.assertEqual(gvfs_rs.read_text(encoding="utf-8"), patched_content)

    def test_rejects_unexpected_upstream_drift(self):
        broken = FIXTURE_1_11_0.replace("let metadata = if force_dir {", "let metadata = if other {")
        with self.assertRaises(RuntimeError):
            patcher.patch_gvfs_text(broken)


class CosmicFilesWrapperTests(unittest.TestCase):
    def _build_wrapper(
        self, root: Path, shell: str, gvfs_modules: str, gdbus_bin: str, tr_bin: str
    ) -> Path:
        target = root / "fake-cosmic-files"
        target.write_text(
            f"#!{sys.executable}\n"
            "import json, os, sys\n"
            "print(json.dumps({\n"
            '  "argv0": sys.argv[0],\n'
            '  "args": sys.argv[1:],\n'
            '  "dbus": os.environ.get("DBUS_SESSION_BUS_ADDRESS"),\n'
            '  "gio": os.environ.get("GIO_EXTRA_MODULES"),\n'
            "}))\n",
            encoding="utf-8",
        )
        target.chmod(0o755)

        wrapper = root / "cosmic-files"
        template = WRAPPER_TEMPLATE_PATH.read_text(encoding="utf-8")
        rendered = (
            template.replace("@runtimeShell@", shell)
            .replace("@gvfsModules@", gvfs_modules)
            .replace("@gdbusBin@", gdbus_bin)
            .replace("@trBin@", tr_bin)
            .replace("@cosmicFilesBin@", str(target))
        )
        wrapper.write_text(rendered, encoding="utf-8")
        wrapper.chmod(0o755)
        return wrapper

    def test_smart_bus_selection_via_gdbus_and_proc_fallback(self):
        shell = os.environ.get("TEST_RUNTIME_SHELL") or "/bin/sh"
        tr_bin = os.environ.get("TEST_TR_BIN") or shutil.which("tr") or "/usr/bin/tr"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            runtime_dir = root / "run"
            runtime_dir.mkdir()
            bus_path = runtime_dir / "bus"
            fake_gdbus = root / "fake-gdbus"
            fake_gdbus.write_text(
                f"#!{sys.executable}\n"
                "import os, sys\n"
                'mode = os.environ.get("FAKE_GDBUS_OWNER", "")\n'
                'if mode == "true":\n'
                '    print("(true,)")\n'
                'elif mode == "false":\n'
                '    print("(false,)")\n'
                "else:\n"
                "    sys.exit(1)\n",
                encoding="utf-8",
            )
            fake_gdbus.chmod(0o755)

            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                sock.bind(str(bus_path))
                wrapper = self._build_wrapper(
                    root, shell, "/nix/store/fake-gvfs/lib/gio/modules", str(fake_gdbus), tr_bin
                )
                base_env = {
                    "PATH": os.environ.get("PATH", ""),
                    "XDG_RUNTIME_DIR": str(runtime_dir),
                    "DBUS_SESSION_BUS_ADDRESS": "unix:path=/tmp/hpos-private-bus",
                }

                # 1. Goran/Edberg: gvfsd owns org.gtk.vfs.Daemon on user bus -> join user bus.
                res_active = subprocess.run(
                    [str(wrapper), "smb://synology.local/media"],
                    env={**base_env, "FAKE_GDBUS_OWNER": "true"},
                    capture_output=True,
                    text=True,
                    check=True,
                )
                payload_active = json.loads(res_active.stdout)
                self.assertEqual(payload_active["dbus"], f"unix:path={bus_path}")
                self.assertEqual(payload_active["gio"], "/nix/store/fake-gvfs/lib/gio/modules")
                self.assertEqual(payload_active["args"], ["smb://synology.local/media"])

                # 2. Standalone NixOS HP-OS: gvfsd NOT active on user bus -> stay on private bus!
                res_inactive = subprocess.run(
                    [str(wrapper)],
                    env={**base_env, "FAKE_GDBUS_OWNER": "false"},
                    capture_output=True,
                    text=True,
                    check=True,
                )
                self.assertEqual(
                    json.loads(res_inactive.stdout)["dbus"], "unix:path=/tmp/hpos-private-bus"
                )

                # 3. COSMIC_FILES_USE_USER_BUS=1 forces user bus even when gvfsd is inactive there.
                res_forced = subprocess.run(
                    [str(wrapper)],
                    env={
                        **base_env,
                        "FAKE_GDBUS_OWNER": "false",
                        "COSMIC_FILES_USE_USER_BUS": "1",
                    },
                    capture_output=True,
                    text=True,
                    check=True,
                )
                self.assertEqual(json.loads(res_forced.stdout)["dbus"], f"unix:path={bus_path}")

                # 4. COSMIC_FILES_KEEP_PRIVATE_DBUS=1 preserves private bus and deduplicates GIO.
                res_keep = subprocess.run(
                    [str(wrapper)],
                    env={
                        **base_env,
                        "FAKE_GDBUS_OWNER": "true",
                        "COSMIC_FILES_USE_USER_BUS": "1",
                        "COSMIC_FILES_KEEP_PRIVATE_DBUS": "1",
                        "GIO_EXTRA_MODULES": "/nix/store/fake-gvfs/lib/gio/modules:/other/gio",
                    },
                    capture_output=True,
                    text=True,
                    check=True,
                )
                payload_keep = json.loads(res_keep.stdout)
                self.assertEqual(payload_keep["dbus"], "unix:path=/tmp/hpos-private-bus")
                self.assertEqual(
                    payload_keep["gio"], "/nix/store/fake-gvfs/lib/gio/modules:/other/gio"
                )

                # 5. /proc fallback when gdbus fails: ignores zombie gvfsd-fuse and private-bus
                #    gvfsd-fuse, switches only for live user-bus gvfsd-fuse.
                proc_root = root / "proc"
                (proc_root / "101").mkdir(parents=True)
                (proc_root / "101/comm").write_text("gvfsd-fuse\n", encoding="utf-8")
                (proc_root / "101/status").write_text("State:\tZ (zombie)\n", encoding="utf-8")
                (proc_root / "101/environ").write_bytes(
                    f"DBUS_SESSION_BUS_ADDRESS=unix:path={bus_path}\0".encode()
                )
                (proc_root / "102").mkdir(parents=True)
                (proc_root / "102/comm").write_text("gvfsd-fuse\n", encoding="utf-8")
                (proc_root / "102/status").write_text("State:\tS (sleeping)\n", encoding="utf-8")
                (proc_root / "102/environ").write_bytes(
                    b"DBUS_SESSION_BUS_ADDRESS=unix:path=/tmp/hpos-private-bus\0"
                )
                res_proc_private = subprocess.run(
                    [str(wrapper)],
                    env={**base_env, "COSMIC_FILES_PROC_ROOT": str(proc_root)},
                    capture_output=True,
                    text=True,
                    check=True,
                )
                self.assertEqual(
                    json.loads(res_proc_private.stdout)["dbus"], "unix:path=/tmp/hpos-private-bus"
                )

                (proc_root / "103").mkdir(parents=True)
                (proc_root / "103/comm").write_text("gvfsd-fuse\n", encoding="utf-8")
                (proc_root / "103/status").write_text("State:\tS (sleeping)\n", encoding="utf-8")
                (proc_root / "103/environ").write_bytes(
                    f"PATH=/bin\0DBUS_SESSION_BUS_ADDRESS=unix:path={bus_path},guid=abc\0".encode()
                )
                res_proc_user = subprocess.run(
                    [str(wrapper)],
                    env={**base_env, "COSMIC_FILES_PROC_ROOT": str(proc_root)},
                    capture_output=True,
                    text=True,
                    check=True,
                )
                self.assertEqual(
                    json.loads(res_proc_user.stdout)["dbus"], f"unix:path={bus_path}"
                )
            finally:
                sock.close()

            # 6. Non-socket file at $XDG_RUNTIME_DIR/bus must not override DBUS_SESSION_BUS_ADDRESS.
            bus_path.unlink(missing_ok=True)
            bus_path.write_text("not-a-socket", encoding="utf-8")
            self.assertFalse(stat.S_ISSOCK(bus_path.stat().st_mode))
            res_nonsock = subprocess.run(
                [str(wrapper)],
                env={
                    "PATH": os.environ.get("PATH", ""),
                    "XDG_RUNTIME_DIR": str(runtime_dir),
                    "DBUS_SESSION_BUS_ADDRESS": "unix:path=/tmp/hpos-private-bus",
                    "FAKE_GDBUS_OWNER": "true",
                },
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertEqual(
                json.loads(res_nonsock.stdout)["dbus"], "unix:path=/tmp/hpos-private-bus"
            )


if __name__ == "__main__":
    unittest.main()
