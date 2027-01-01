#!/usr/bin/env python3
"""Generate the user-specific Ubuntu N1X consumer without templating executable user text."""
import json
import pathlib
import shlex
import sys


def profile(run, user, home, revision, nvidia_version, nvidia_sha256):
    identity = {
        "home.username": user,
        "home.homeDirectory": home,
        "home.stateVersion": "26.05",
        "targets.genericLinux.gpu.nvidia.version": nvidia_version,
        "targets.genericLinux.gpu.nvidia.sha256": nvidia_sha256,
    }
    target = pathlib.Path(run) / "profile"
    target.mkdir()
    (target / "identity.json").write_text(json.dumps(identity, indent=2) + "\n")
    (target / "flake.nix").write_text('''{
  inputs.desktop-fleet.url = "github:jonathanwilner/simon-hp-os/REVISION";
  inputs.nixpkgs.follows = "desktop-fleet/nixpkgs";
  inputs.home-manager.follows = "desktop-fleet/home-manager";
  outputs = { desktop-fleet, nixpkgs, home-manager, ... }: {
    homeConfigurations.desktop = home-manager.lib.homeManagerConfiguration {
      pkgs = import nixpkgs {
        system = "aarch64-linux";
        config = { allowUnfree = true; nvidia.acceptLicense = true; };
        overlays = [
          desktop-fleet.overlays.chromeChannels
          desktop-fleet.overlays.codex
          desktop-fleet.overlays.ghostty
        ];
      };
      extraSpecialArgs = desktop-fleet.lib.ubuntuN1xSpecialArgs;
      modules = [
        desktop-fleet.homeModules.ubuntuN1x
        (let identity = builtins.fromJSON (builtins.readFile ./identity.json);
         in { lib, ... }: lib.mkMerge (lib.mapAttrsToList
           (name: value: lib.setAttrByPath (lib.splitString "." name) value) identity))
      ];
    };
  };
}
'''.replace("REVISION", revision))


def launcher(run, home):
    home = pathlib.Path(home)
    wrapper = home / ".local/bin/hp-os-n1x-update"
    script = str(pathlib.Path(run) / "source/fleet/ubuntu-n1x/bootstrap.sh")
    wrapper.write_text("#!/bin/sh\nexec bash " + shlex.quote(script) + ' "$@"\n')
    wrapper.chmod(0o755)
    desktop = home / ".local/share/applications/hp-os-n1x-update.desktop"
    executable = (
        str(wrapper)
        .replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("`", "\\`")
        .replace("$", "\\$")
        .replace("%", "%%")
    )
    desktop.write_text(
        "[Desktop Entry]\n"
        "Type=Application\n"
        "Name=Update HP-OS Desktop\n"
        "Comment=Install or update the public HP-OS N1X desktop release\n"
        f'Exec="{executable}" --attach\n'
        "Terminal=true\n"
        "Icon=system-software-update\n"
        "Categories=System;Settings;\n"
    )
    pin_script = pathlib.Path(__file__).resolve().parent / "pin-desktop-links.py"
    if pin_script.is_file():
        import importlib.util
        pin_spec = importlib.util.spec_from_file_location("pin_desktop_links", pin_script)
        pin_mod = importlib.util.module_from_spec(pin_spec)
        pin_spec.loader.exec_module(pin_mod)
        upd_exec = pin_mod.default_updater_exec(home)
        pin_mod.reconcile_hpos_dock(home / ".config/hp-os/config.json")
        pin_mod.install_desktop_shortcuts(home, upd_exec, home / ".config")


if __name__ == "__main__":
    if sys.argv[1] == "--launcher":
        launcher(*sys.argv[2:])
    else:
        profile(*sys.argv[1:])
