# Portable launcher applications observed on Goran. Use the consumer's native
# package set; NVIDIA overrides and host-specific launchers stay with the host.
{ config, lib, pkgs, ... }:
let
  defaults = pkgs.writeText "hp-os-fuzzel.ini" ''
    [main]
    font=HarmonyOS Sans,Noto Color Emoji:size=13
    prompt=>
    width=50
    lines=10
    horizontal-pad=24
    vertical-pad=12
    inner-pad=8
    line-height=22
    layer=overlay
    keyboard-focus=exclusive
    exit-on-keyboard-focus-loss=no
    terminal=${config.programs.hp-os-fleet.ghostty.package}/bin/ghostty -e
    launch-prefix=${config.home.homeDirectory}/.local/bin/fuzzel-launch

    [colors]
    background=f1f3f5ff
    text=182431ff
    prompt=0a59f7ff
    placeholder=747c83ff
    input=182431ff
    match=0a59f7ff
    selection=0a59f7ff
    selection-text=ffffffff
    selection-match=ffffffff
    counter=747c83ff
    border=0a59f7ff

    [border]
    width=2
    radius=16
    selection-radius=8
  '';
in {
  options.programs.hp-os-fleet.ghostty.package = lib.mkOption {
    type = lib.types.package;
    default = pkgs.ghostty;
    description = "Ghostty 1.4 native Wayland package. Hosts can supply the shared overlay with their GPU overrides.";
  };
  options.programs.hp-os-fleet.bluebubbles.package = lib.mkPackageOption pkgs "bluebubbles" {
    extraDescription = "Private fleet consumers can supply the Glass build.";
  };
  config = lib.mkIf config.programs.hp-os-fleet.enable {
    # A scope inherits the calling desktop environment. A transient service
    # instead uses the user manager environment, which can be stale or empty.
    home.file.".local/bin/fuzzel-launch" = {
      executable = true;
      text = ''
        #!${pkgs.bash}/bin/bash
        set -euo pipefail
        (( $# )) || exit 0
        # Standalone HP-OS sessions have a private D-Bus, without a user manager.
        if [[ "''${HP_OS_OWNED_SESSION:-}" == 1 ]]; then
          exec "$@"
        fi
        exec ${pkgs.systemd}/bin/systemd-run --user --scope --collect --quiet \
          --unit="fuzzel-launched-$(${pkgs.coreutils}/bin/date +%s%N)-$RANDOM" -- "$@"
      '';
    };
    home.packages = import ./launcher-packages.nix {
      inherit pkgs;
      ghostty = config.programs.hp-os-fleet.ghostty.package;
      bluebubbles = config.programs.hp-os-fleet.bluebubbles.package;
    };
    # Goran's theme service maintains its existing writable file. Seed the same
    # launcher appearance only for new accounts, without replacing user edits.
    home.activation.hpOsFleetLauncherDefaults = lib.hm.dag.entryAfter [ "writeBoundary" ] ''
      if [ ! -e "${config.xdg.configHome}/fuzzel/fuzzel.ini" ]; then
        $DRY_RUN_CMD ${pkgs.coreutils}/bin/install -Dm644 ${defaults} \
          "${config.xdg.configHome}/fuzzel/fuzzel.ini"
      fi
    '';
    # Keep BlueBubbles pinned in the HP-OS dock, keep notifications enabled in
    # the Iris bar, and disable close/minimize-to-tray across the fleet.
    home.activation.hpOsFleetBlueBubblesDesktop = lib.hm.dag.entryAfter [ "writeBoundary" ] ''
      $DRY_RUN_CMD ${pkgs.python3}/bin/python3 ${./bluebubbles-desktop.py} \
        ${lib.escapeShellArg config.home.homeDirectory} \
        ${lib.escapeShellArg config.xdg.configHome} \
        ${lib.escapeShellArg config.xdg.dataHome}
    '';
  };
}
