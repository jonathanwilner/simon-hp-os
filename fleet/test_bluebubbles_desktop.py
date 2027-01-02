"""Tests for fleet BlueBubbles dock, tray, and notification reconciliation."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest


MODULE_PATH = Path(__file__).with_name("bluebubbles-desktop.py")
SPEC = importlib.util.spec_from_file_location("bluebubbles_desktop", MODULE_PATH)
MOD = importlib.util.module_from_spec(SPEC)
assert SPEC and SPEC.loader
SPEC.loader.exec_module(MOD)


class BlueBubblesDesktopTests(unittest.TestCase):
    def test_reconciles_hpos_dock_and_iris_notifications(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "hp-os" / "config.json"
            cfg.parent.mkdir(parents=True)
            cfg.write_text(
                json.dumps(
                    {
                        "dock": {
                            "pinnedApps": ["com.system76.CosmicFiles", "hp-os-settings"],
                            "ignoredAppRegexes": ["bluebubbles", "other-app"],
                        },
                        "iris": {"bar": {"pieces": ["clock", "battery"]}},
                    }
                ),
                encoding="utf-8",
            )
            self.assertTrue(MOD.reconcile_hpos_config(cfg))
            updated = json.loads(cfg.read_text(encoding="utf-8"))
            self.assertEqual(updated["dock"]["ignoredAppRegexes"], ["other-app"])
            self.assertIn("bluebubbles", updated["dock"]["pinnedApps"])
            self.assertIn("notifications", updated["iris"]["bar"]["pieces"])
            # Second pass is a no-op.
            self.assertFalse(MOD.reconcile_hpos_config(cfg))

    def test_preserves_existing_bluebubbles_pin_and_user_prefs(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            cfg = home / ".config/hp-os/config.json"
            cfg.parent.mkdir(parents=True)
            cfg.write_text(
                json.dumps(
                    {
                        "dock": {
                            "pinnedApps": ["app.bluebubbles.BlueBubbles"],
                            "ignoredAppRegexes": [],
                        }
                    }
                ),
                encoding="utf-8",
            )
            prefs = home / ".local/share/app.bluebubbles.BlueBubbles/shared_preferences.json"
            prefs.parent.mkdir(parents=True)
            prefs.write_text(
                json.dumps(
                    {
                        "flutter.serverAddress": "https://bb.example.com",
                        "flutter.closeToTray": True,
                        "flutter.minimizeToTray": True,
                        "flutter.desktopNotifications": False,
                    }
                ),
                encoding="utf-8",
            )
            result = MOD.reconcile_all(home, home / ".config", home / ".local/share")
            self.assertFalse(result["hpos_config"])
            self.assertTrue(result["native_prefs"])
            self.assertFalse(result["flatpak_prefs"])

            updated_prefs = json.loads(prefs.read_text(encoding="utf-8"))
            self.assertEqual(updated_prefs["flutter.serverAddress"], "https://bb.example.com")
            self.assertFalse(updated_prefs["flutter.closeToTray"])
            self.assertFalse(updated_prefs["flutter.minimizeToTray"])
            self.assertTrue(updated_prefs["flutter.desktopNotifications"])
            self.assertTrue(updated_prefs["flutter.notifyOnChatList"])

            # Second pass is a no-op.
            result2 = MOD.reconcile_all(home, home / ".config", home / ".local/share")
            self.assertFalse(any(result2.values()))

    def test_enables_close_and_minimize_to_tray_on_dms_hosts(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            dms_cfg = home / ".config/DankMaterialShell/settings.json"
            dms_cfg.parent.mkdir(parents=True)
            dms_cfg.write_text("{}", encoding="utf-8")
            prefs = home / ".local/share/app.bluebubbles.BlueBubbles/shared_preferences.json"
            prefs.parent.mkdir(parents=True)
            prefs.write_text(
                json.dumps(
                    {
                        "closeToTray": False,
                        "minimizeToTray": False,
                        "flutter.closeToTray": False,
                        "flutter.minimizeToTray": False,
                    }
                ),
                encoding="utf-8",
            )
            result = MOD.reconcile_all(home, home / ".config", home / ".local/share")
            self.assertTrue(result["native_prefs"])
            updated = json.loads(prefs.read_text(encoding="utf-8"))
            self.assertTrue(updated["closeToTray"])
            self.assertTrue(updated["minimizeToTray"])
            self.assertTrue(updated["flutter.closeToTray"])
            self.assertTrue(updated["flutter.minimizeToTray"])
            self.assertEqual(updated["titleBarStyle"], 1)


if __name__ == "__main__":
    unittest.main()
