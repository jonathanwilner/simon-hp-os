#!/usr/bin/env python3
"""Unit tests for promoted Goran HP-OS fleet defaults and DMS first-boot protection."""
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


def load_module(name: str, relative_path: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


migrate_mod = load_module("fleet_hpos_migrate", "fleet/hp-os-controls/migrate.py")
bridge_mod = load_module("fleet_hpos_bridge", "fleet/hp-os-notifications-bridge.py")
schedule_mod = load_module("fleet_hpos_schedule", "fleet/appearance-schedule/hp-os-appearance-schedule.py")


class FleetHpOsSyncTests(unittest.TestCase):
    def test_default_config_sets_audio_protection_11(self):
        cfg = json.loads((ROOT / "vendor/HP-OSShell/packaging/default-config.json").read_text())
        self.assertEqual(cfg["audio"]["protection"]["maxAllowedIncrease"], 11)
        self.assertEqual(cfg["apps"]["browser"], "google-chrome-stable")
        self.assertEqual(cfg["apps"]["terminal"], "ghostty")

    def test_migrate_controls_apps_audio_and_wallpaper(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cfg_path = base / "config.json"
            marker = base / "state/desktop-controls-v1"
            power = base / "power_supply"
            (power / "BAT0").mkdir(parents=True)
            (power / "BAT0/type").write_text("Battery\n")
            hires = base / "matebook-fold-01-22549.png"
            hires.write_bytes(b"PNG")

            cfg_path.write_text(json.dumps({
                "apps": {"browser": "firefox", "terminal": "kitty"},
                "background": {
                    "wallpaperPath": "/nix/store/abc-hp-os-runtime-2.33.0/share/quickshell/inir/assets/hpos-wallpaper.png"
                },
                "dock": {"pinnedApps": ["org.kde.dolphin", "hp-os-settings"]},
            }))

            migrate_mod.migrate(cfg_path, marker, power_supply=power, target_wallpaper=hires)
            result = json.loads(cfg_path.read_text())

            self.assertEqual(result["apps"]["browser"], "google-chrome-stable")
            self.assertEqual(result["apps"]["terminal"], "ghostty")
            self.assertEqual(result["apps"]["network"], "nm-connection-editor")
            self.assertEqual(result["dock"]["pinnedApps"], ["com.system76.CosmicFiles", "hp-os-settings"])
            self.assertEqual(result["iris"]["bar"]["pieces"], ["sound", "battery", "notifications"])
            self.assertEqual(result["audio"]["protection"]["maxAllowedIncrease"], 11)
            self.assertEqual(result["background"]["wallpaperPath"], str(hires))

            # User choice after one-time migration stays preserved.
            result["background"]["wallpaperPath"] = "/custom/home_wallpaper_03.jpg"
            result["audio"]["protection"]["maxAllowedIncrease"] = 10
            cfg_path.write_text(json.dumps(result))
            migrate_mod.migrate(cfg_path, marker, power_supply=power, target_wallpaper=hires)
            after = json.loads(cfg_path.read_text())
            self.assertEqual(after["background"]["wallpaperPath"], "/custom/home_wallpaper_03.jpg")
            self.assertEqual(after["audio"]["protection"]["maxAllowedIncrease"], 10)

    def test_existing_controls_marker_still_upgrades_audio_and_wallpaper_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cfg_path = base / "config.json"
            marker = base / "state/desktop-controls-v1"
            marker.parent.mkdir(parents=True)
            marker.write_text("1\n")
            hires = base / "matebook-fold-01-22549.png"
            hires.write_bytes(b"PNG")
            cfg_path.write_text(json.dumps({
                "audio": {"protection": {"maxAllowedIncrease": 10}},
                "background": {"wallpaperPath": "/nix/store/xyz/assets/hpos-wallpaper.png"},
            }))

            migrate_mod.migrate(cfg_path, marker, power_supply=base / "no_power", target_wallpaper=hires)
            result = json.loads(cfg_path.read_text())
            self.assertEqual(result["audio"]["protection"]["maxAllowedIncrease"], 11)
            self.assertEqual(result["background"]["wallpaperPath"], str(hires))

    def test_notifications_bridge_proc_discovery_isolates_hpos_from_dms(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc = Path(tmp) / "proc"
            proc.mkdir()
            user_bus = "unix:path=/run/user/1000/bus"

            # DMS Quickshell on user bus must be ignored.
            dms_pid = proc / "101"
            dms_pid.mkdir()
            (dms_pid / "cmdline").write_bytes(b"/nix/store/dms/bin/dms\x00-c\x00/nix/store/dms/share/quickshell/dms\x00")
            (dms_pid / "environ").write_bytes(f"DBUS_SESSION_BUS_ADDRESS={user_bus}\x00WAYLAND_DISPLAY=wayland-1\x00".encode())

            self.assertFalse(bridge_mod.has_active_hpos_session(proc))
            self.assertIsNone(bridge_mod.discover_quickshell_bus_address(user_bus, proc_root=proc))

            # Live HP-OS Quickshell on private bus is discovered; newest PID wins.
            for pid_num, priv_bus in [(202, "unix:path=/tmp/dbus-old"), (305, "unix:path=/tmp/dbus-new")]:
                p = proc / str(pid_num)
                p.mkdir()
                (p / "cmdline").write_bytes(
                    b"/nix/store/qs/bin/.quickshell-wrapped\x00-n\x00-p\x00/nix/store/abc-hp-os-runtime-2.33.0/share/quickshell/inir\x00"
                )
                (p / "environ").write_bytes(
                    f"DBUS_SESSION_BUS_ADDRESS={priv_bus}\x00WAYLAND_DISPLAY=wayland-2\x00".encode()
                )

            self.assertTrue(bridge_mod.has_active_hpos_session(proc))
            self.assertEqual(
                bridge_mod.discover_quickshell_bus_address(user_bus, proc_root=proc),
                "unix:path=/tmp/dbus-new",
            )

    def test_appearance_schedule_finds_wrapped_quickshell_and_launcher_sibling(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            qs_dir = base / "qs/bin"
            qs_dir.mkdir(parents=True)
            wrapped = qs_dir / ".quickshell-wrapped"
            qs_wrapper = qs_dir / "qs"
            wrapped.write_text("")
            qs_wrapper.write_text("")

            hpos_dir = base / "hpos/bin"
            hpos_dir.mkdir(parents=True)
            launcher = hpos_dir / "hp-os"
            appearance = hpos_dir / "hp-os-appearance"
            launcher.write_text("")
            appearance.write_text("")

            proc = base / "proc"
            entry = proc / "444"
            entry.mkdir(parents=True)
            (entry / "cmdline").write_bytes(
                f"{wrapped}\x00-n\x00-p\x00/nix/store/xyz-hp-os-runtime-2.33.0/share/quickshell/inir".encode()
            )
            (entry / "environ").write_bytes(
                f"DBUS_SESSION_BUS_ADDRESS=unix:path=/tmp/priv\x00WAYLAND_DISPLAY=wayland-2\x00HP_OS_LAUNCHER={launcher}".encode()
            )
            fields = " ".join(["0"] * 19 + ["987654", "0", "0"])
            (entry / "stat").write_text(f"444 (.quickshell-wra) S {fields}\n")

            session = schedule_mod.find_session(proc)
            self.assertIsNotNone(session)
            self.assertEqual(session["executable"], str(qs_wrapper))
            self.assertEqual(schedule_mod.resolve_appearance_binary(None, session), str(appearance))

    def test_appearance_schedule_preserves_manual_dark_mode_until_next_solar_transition(self):
        # 1. Initial boot with no prior state applies solar mode.
        self.assertTrue(schedule_mod.should_apply_solar_mode({"mode": "light", "hposAppearance": "light"}, None, "light"))
        self.assertTrue(schedule_mod.should_apply_solar_mode({"mode": "dark", "hposAppearance": "dark"}, None, "light"))
        # 2. Within the same daytime solar window (prev solar_mode == "light"), manual Dark Mode is preserved!
        prev_daytime = {"pid": 100, "start": "111", "mode": "light", "solar_mode": "light", "publisher": "/bin/hp-os-appearance"}
        self.assertFalse(schedule_mod.should_apply_solar_mode({"mode": "dark", "hposAppearance": "dark"}, prev_daytime, "light"))
        # Even if quickshell refreshed to a new PID during daytime, manual Dark Mode stays preserved.
        prev_daytime_dark = {"pid": 100, "start": "111", "mode": "dark", "solar_mode": "light", "publisher": "/bin/hp-os-appearance"}
        self.assertFalse(schedule_mod.should_apply_solar_mode({"mode": "dark", "hposAppearance": "dark"}, prev_daytime_dark, "light"))
        # 3. At sunset (solar_mode changes light -> dark) or next sunrise (dark -> light), solar transition applies.
        self.assertTrue(schedule_mod.should_apply_solar_mode({"mode": "light", "hposAppearance": "light"}, prev_daytime, "dark"))
        prev_night = {"pid": 100, "start": "111", "mode": "dark", "solar_mode": "dark", "publisher": "/bin/hp-os-appearance"}
        self.assertTrue(schedule_mod.should_apply_solar_mode({"mode": "dark", "hposAppearance": "dark"}, prev_night, "light"))
        # 4. When HP-OS appearance preference is "auto", solar mode always drives when mismatched.
        self.assertTrue(schedule_mod.should_apply_solar_mode({"mode": "dark", "hposAppearance": "auto"}, prev_daytime, "light"))
        self.assertFalse(schedule_mod.should_apply_solar_mode({"mode": "light", "hposAppearance": "auto"}, prev_daytime, "light"))

    def test_omdrop_dms_control_preserves_unseeded_home_and_merges_dms22_grid(self):
        import re
        import shutil
        import subprocess

        jq_bin = shutil.which("jq")
        if not jq_bin:
            self.skipTest("jq unavailable")
        owly_nix = (ROOT / "fleet/owly/home.nix").read_text()
        self.assertIn('"dmsSettingsInit"', owly_nix)
        self.assertIn('"goranDmsSettingsInit"', owly_nix)
        self.assertIn('"hpOsFleetAppearanceDefaults"', owly_nix)
        match = re.search(r"home\.activation\.omdropDmsControl = [^\n]+\n(?:\s+\"[^\"]+\"\n)+\s+\] ''\n(.*?)\n    '';", owly_nix, re.S)
        self.assertIsNotNone(match)
        script = (
            match.group(1)
            .replace("''${", "${")
            .replace("${config.xdg.configHome}", "$XDG_CONFIG_HOME")
            .replace("${pkgs.coreutils}/bin/", "")
            .replace("${pkgs.jq}/bin/jq", jq_bin)
        )

        with tempfile.TemporaryDirectory() as tmp:
            cfg_home = Path(tmp) / "config"
            cfg_home.mkdir()
            env = dict(os.environ, XDG_CONFIG_HOME=str(cfg_home))
            env.pop("DRY_RUN_CMD", None)

            # Case 1: unseeded first-boot host -> must not create stub files.
            subprocess.run(["bash", "-euo", "pipefail", "-c", script], env=env, check=True)
            self.assertFalse((cfg_home / "DankMaterialShell/settings.json").exists())
            self.assertFalse((cfg_home / "DankMaterialShell/plugin_settings.json").exists())
            self.assertFalse((cfg_home / "dms/settings.json").exists())

            # Case 2: seeded DMS 2.2 host -> merges grid widget and preserves plugins.
            dms_dir = cfg_home / "DankMaterialShell"
            dms_dir.mkdir()
            (dms_dir / "settings.json").write_text(json.dumps({
                "currentThemeName": "custom",
                "controlCenterWidgets": [
                    {"id": "volumeSlider", "enabled": True, "w": 8, "h": 1},
                    {"id": "wifi", "enabled": True, "w": 4, "h": 1},
                ],
            }))
            (dms_dir / "plugin_settings.json").write_text(json.dumps({
                "tailscale": {"enabled": True},
                "wallhavenCarousel": {"enabled": True},
            }))
            subprocess.run(["bash", "-euo", "pipefail", "-c", script], env=env, check=True)
            merged_settings = json.loads((dms_dir / "settings.json").read_text())
            merged_plugins = json.loads((dms_dir / "plugin_settings.json").read_text())
            self.assertEqual(
                merged_settings["controlCenterWidgets"],
                [
                    {"id": "volumeSlider", "enabled": True, "w": 8, "h": 1},
                    {"id": "wifi", "enabled": True, "w": 4, "h": 1},
                    {"id": "plugin_omdrop", "enabled": True, "w": 8, "h": 1},
                ],
            )
            self.assertEqual(
                merged_plugins,
                {
                    "tailscale": {"enabled": True},
                    "wallhavenCarousel": {"enabled": True},
                    "omdrop": {"enabled": True},
                },
            )

    def test_hpos_updater_dms_control_merges_widget(self):
        import re
        import shutil
        import subprocess

        jq_bin = shutil.which("jq")
        if not jq_bin:
            self.skipTest("jq unavailable")
        n1x_nix = (ROOT / "fleet/ubuntu-n1x/home.nix").read_text()
        self.assertIn('"dmsSettingsInit"', n1x_nix)
        self.assertIn('"goranDmsSettingsInit"', n1x_nix)
        self.assertIn('"goranDmsVpnWidgets"', n1x_nix)
        self.assertIn('"hpOsFleetAppearanceDefaults"', n1x_nix)
        match = re.search(
            r"home\.activation\.hposUpdaterDmsControl = [^\n]+\n(?:\s+\"[^\"]+\"\n)+\s+\] ''\n(.*?)\n    '';",
            n1x_nix,
            re.S,
        )
        self.assertIsNotNone(match)
        script = (
            match.group(1)
            .replace("''${", "${")
            .replace("${config.xdg.configHome}", "$XDG_CONFIG_HOME")
            .replace("${pkgs.coreutils}/bin/", "")
            .replace("${pkgs.jq}/bin/jq", jq_bin)
        )

        with tempfile.TemporaryDirectory() as tmp:
            cfg_home = Path(tmp) / "config"
            cfg_home.mkdir()
            env = dict(os.environ, XDG_CONFIG_HOME=str(cfg_home))
            env.pop("DRY_RUN_CMD", None)

            # Case 1: unseeded first-boot host -> must leave $XDG_CONFIG_HOME untouched.
            subprocess.run(["bash", "-euo", "pipefail", "-c", script], env=env, check=True)
            self.assertFalse((cfg_home / "DankMaterialShell/settings.json").exists())
            self.assertFalse((cfg_home / "DankMaterialShell/plugin_settings.json").exists())
            self.assertFalse((cfg_home / "dms/settings.json").exists())
            self.assertFalse((cfg_home / "dms/plugin_settings.json").exists())

            # Case 2: seeded DMS 2.2 host -> merges plugin_hpos_updater and enables hpos_updater plugin.
            dms_dir = cfg_home / "DankMaterialShell"
            dms_dir.mkdir()
            (dms_dir / "settings.json").write_text(json.dumps({
                "currentThemeName": "custom",
                "controlCenterWidgets": [
                    {"id": "volumeSlider", "enabled": True, "w": 8, "h": 1},
                    {"id": "wifi", "enabled": True, "w": 4, "h": 1},
                ],
            }))
            (dms_dir / "plugin_settings.json").write_text(json.dumps({
                "tailscale": {"enabled": True},
                "omdrop": {"enabled": True},
            }))

            alt_dms = cfg_home / "dms"
            alt_dms.mkdir()
            (alt_dms / "settings.json").write_text(json.dumps({
                "controlCenterWidgets": [
                    {"id": "plugin_hpos_updater", "enabled": False},
                ],
            }))

            subprocess.run(["bash", "-euo", "pipefail", "-c", script], env=env, check=True)
            merged_settings = json.loads((dms_dir / "settings.json").read_text())
            merged_plugins = json.loads((dms_dir / "plugin_settings.json").read_text())
            alt_settings = json.loads((alt_dms / "settings.json").read_text())
            alt_plugins = json.loads((alt_dms / "plugin_settings.json").read_text())

            self.assertEqual(
                merged_settings["controlCenterWidgets"],
                [
                    {"id": "volumeSlider", "enabled": True, "w": 8, "h": 1},
                    {"id": "wifi", "enabled": True, "w": 4, "h": 1},
                    {"id": "plugin_hpos_updater", "enabled": True, "w": 8, "h": 1},
                ],
            )
            self.assertEqual(
                merged_plugins,
                {
                    "tailscale": {"enabled": True},
                    "omdrop": {"enabled": True},
                    "hpos_updater": {"enabled": True},
                },
            )
            self.assertEqual(
                alt_settings["controlCenterWidgets"],
                [{"id": "plugin_hpos_updater", "enabled": True, "w": 8, "h": 1}],
            )
            self.assertEqual(alt_plugins, {"hpos_updater": {"enabled": True}})


if __name__ == "__main__":
    unittest.main()
