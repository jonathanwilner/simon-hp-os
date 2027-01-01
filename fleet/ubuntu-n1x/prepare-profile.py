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
    autoupd = pathlib.Path(run) / "source/fleet/ubuntu-n1x/deb/hp-os-n1x-autoupdate"
    if autoupd.is_file() and not pathlib.Path("/usr/lib/systemd/user/hp-os-n1x-autoupdate.timer").is_file():
        unit_dir = home / ".config/systemd/user"
        unit_dir.mkdir(parents=True, exist_ok=True)
        (unit_dir / "hp-os-n1x-autoupdate.service").write_text(
            "[Unit]\n"
            "Description=HP-OS N1X Automatic Background Update Check\n"
            "After=network-online.target\n\n"
            "[Service]\n"
            "Type=oneshot\n"
            f"ExecStart=/usr/bin/python3 {shlex.quote(str(autoupd))}\n"
            "Nice=10\n"
        )
        (unit_dir / "hp-os-n1x-autoupdate.timer").write_text(
            "[Unit]\n"
            "Description=Periodic HP-OS N1X Desktop Auto-Update Timer\n\n"
            "[Timer]\n"
            "OnBootSec=10min\n"
            "OnUnitActiveSec=6h\n"
            "RandomizedDelaySec=20min\n"
            "Persistent=true\n\n"
            "[Install]\n"
            "WantedBy=timers.target\n"
        )


if __name__ == "__main__":
    if sys.argv[1] == "--launcher":
        launcher(*sys.argv[2:])
    else:
        profile(*sys.argv[1:])
