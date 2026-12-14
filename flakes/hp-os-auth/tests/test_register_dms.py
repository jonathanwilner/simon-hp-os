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


def test_register_dms_skips_symlink_alias(tmp_path: Path):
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
