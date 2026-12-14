import importlib.util
import json
from pathlib import Path


def _load_register_dms():
    script = Path(__file__).resolve().parent.parent / "dms" / "register-dms.py"
    spec = importlib.util.spec_from_file_location("register_dms", script)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


def test_register_dms_fresh_install_seeds_both_dankmaterialshell_and_dms(tmp_path: Path):
    """Dux 2.2-beta reads ~/.config/dms on first boot even when ~/.config/dms did not exist yet."""
    mod = _load_register_dms()
    cfg = tmp_path / ".config"
    dms_primary = cfg / "DankMaterialShell"
    dms_alt = cfg / "dms"
    plugin_src = dms_primary / "plugins" / "hpOsAuth"
    plugin_src.mkdir(parents=True)
    (plugin_src / "plugin.json").write_text('{"id": "hpOsAuth"}\n')
    (plugin_src / "HpOsAuthWidget.qml").write_text("Item {}\n")

    assert not dms_alt.exists()
    assert not (dms_primary / "settings.json").exists()

    mod.reconcile(str(dms_primary), "/bin/hp-os-auth", "/bin/hp-os-auth-escape", "/bin/hp-os-auth-center")

    for root in (dms_primary, dms_alt):
        p_settings = json.loads((root / "plugin_settings.json").read_text())
        assert p_settings == {
            "hpOsAuth": {
                "enabled": True,
                "authBin": "/bin/hp-os-auth",
                "escapeBin": "/bin/hp-os-auth-escape",
                "centerBin": "/bin/hp-os-auth-center",
            }
        }
        # Must not clobber first-boot settings.json generation when settings.json did not exist
        assert not (root / "settings.json").exists()

    synced_plugin = dms_alt / "plugins" / "hpOsAuth"
    assert synced_plugin.is_symlink()
    assert (synced_plugin / "plugin.json").is_file()
    assert (synced_plugin / "HpOsAuthWidget.qml").is_file()


def test_register_dms_updates_separate_dms_dir(tmp_path: Path):
    mod = _load_register_dms()
    cfg = tmp_path / ".config"
    dms_primary = cfg / "DankMaterialShell"
    dms_alt = cfg / "dms"
    plugin_src = dms_primary / "plugins" / "hpOsAuth"
    plugin_src.mkdir(parents=True)
    (plugin_src / "plugin.json").write_text('{"id": "hpOsAuth"}\n')
    dms_alt.mkdir(parents=True)

    sample_settings = {
        "barConfigs": [
            {
                "id": "default",
                "leftWidgets": ["launcherButton"],
                "centerWidgets": ["clock"],
                "rightWidgets": ["fleetProxy", "battery"],
            }
        ]
    }
    (dms_primary / "settings.json").write_text(json.dumps(sample_settings))
    (dms_alt / "settings.json").write_text(json.dumps(sample_settings))

    mod.reconcile(str(dms_primary), "/bin/hp-os-auth", "/bin/hp-os-auth-escape", "/bin/hp-os-auth-center")

    for root in (dms_primary, dms_alt):
        p_settings = json.loads((root / "plugin_settings.json").read_text())
        assert p_settings["hpOsAuth"]["enabled"] is True
        assert p_settings["hpOsAuth"]["centerBin"] == "/bin/hp-os-auth-center"

        s_data = json.loads((root / "settings.json").read_text())
        right = s_data["barConfigs"][0]["rightWidgets"]
        assert right[0] == "fleetProxy"
        assert right[1] == {"id": "hpOsAuth", "enabled": True}

    synced_plugin = dms_alt / "plugins" / "hpOsAuth"
    assert synced_plugin.is_symlink()
    assert (synced_plugin / "plugin.json").is_file()


def test_register_dms_skips_symlink_alias_either_direction(tmp_path: Path):
    mod = _load_register_dms()
    cfg = tmp_path / ".config"
    dms_primary = cfg / "DankMaterialShell"
    plugin_src = dms_primary / "plugins" / "hpOsAuth"
    plugin_src.mkdir(parents=True)
    (plugin_src / "plugin.json").write_text('{"id": "hpOsAuth"}\n')
    (cfg / "dms").symlink_to(dms_primary)

    mod.reconcile(str(dms_primary), "/bin/hp-os-auth", "/bin/hp-os-auth-escape", "/bin/hp-os-auth-center")

    assert not plugin_src.is_symlink()
    assert (dms_primary / "plugin_settings.json").is_file()

    # Reverse symlink direction: DankMaterialShell -> dms
    cfg2 = tmp_path / ".config2"
    dms_real = cfg2 / "dms"
    (dms_real / "plugins" / "hpOsAuth").mkdir(parents=True)
    ((dms_real / "plugins" / "hpOsAuth") / "plugin.json").write_text('{"id": "hpOsAuth"}\n')
    (cfg2 / "DankMaterialShell").symlink_to(dms_real)

    mod.reconcile(str(cfg2 / "DankMaterialShell"), "/bin/hp-os-auth", "/bin/hp-os-auth-escape", "/bin/hp-os-auth-center")
    assert not (dms_real / "plugins" / "hpOsAuth").is_symlink()
    assert (dms_real / "plugin_settings.json").is_file()
