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
  options.programs.hp-os-fleet.bluebubbles = {
    package = lib.mkPackageOption pkgs "bluebubbles" {
      extraDescription = "Private fleet consumers can supply the Glass build.";
    };
    trayMode = lib.mkOption {
      type = lib.types.enum [ "auto" "dms-tray" "hpos-dock" ];
      default = "auto";
      description = "Whether BlueBubbles closes/minimizes to the DankMaterialShell top-bar tray or stays in the HP-OS dock.";
    };
    installTrayHelpers = lib.mkOption {
      type = lib.types.bool;
      default = false;
      description = "Install ~/.local/bin/bluebubbles-show and bluebubbles-native StatusNotifier DBusMenu Show App helpers for DMS top-bar tray hosts.";
    };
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
    home.file.".local/bin/bluebubbles-show" = lib.mkIf config.programs.hp-os-fleet.bluebubbles.installTrayHelpers {
      executable = true;
      text = ''
        #!${pkgs.bash}/bin/bash
        set -euo pipefail

        items="$(${pkgs.systemd}/bin/busctl --user --json=short get-property \
          org.kde.StatusNotifierWatcher /StatusNotifierWatcher \
          org.kde.StatusNotifierWatcher RegisteredStatusNotifierItems 2>/dev/null \
          | ${pkgs.jq}/bin/jq -r '.data[]' 2>/dev/null || true)"

        while IFS= read -r item; do
          [ -n "$item" ] || continue
          bus="''${item%%/*}"
          object="/''${item#*/}"
          title="$(${pkgs.systemd}/bin/busctl --user --json=short get-property \
            "$bus" "$object" org.kde.StatusNotifierItem Title 2>/dev/null \
            | ${pkgs.jq}/bin/jq -r '.data // empty' 2>/dev/null || true)"
          item_id="$(${pkgs.systemd}/bin/busctl --user --json=short get-property \
            "$bus" "$object" org.kde.StatusNotifierItem Id 2>/dev/null \
            | ${pkgs.jq}/bin/jq -r '.data // empty' 2>/dev/null || true)"
          menu="$(${pkgs.systemd}/bin/busctl --user --json=short get-property \
            "$bus" "$object" org.kde.StatusNotifierItem Menu 2>/dev/null \
            | ${pkgs.jq}/bin/jq -r '.data // empty' 2>/dev/null || true)"
          [ -n "$menu" ] || continue
          layout="$(${pkgs.systemd}/bin/busctl --user --json=short call \
            "$bus" "$menu" com.canonical.dbusmenu GetLayout iias 0 4 0 2>/dev/null || true)"
          identity="''${title,,} ''${item_id,,}"
          if [[ "$identity" != *bluebubbles* ]]; then
            # Ayatana appindicator sometimes sets a random Id until queried; check for Show App + Hide App/Close App layout
            if ! ${pkgs.jq}/bin/jq -e '[.data[1][2][]?.data[1].label.data // empty] | any(. == "Show App") and any(. == "Close App" or . == "Quit")' <<<"$layout" >/dev/null 2>&1; then
              continue
            fi
          fi
          action_id="$(${pkgs.jq}/bin/jq -r \
            '.data[1][2][] | .data | select(.[1].label.data == "Show App") | .[0]' \
            <<<"$layout" 2>/dev/null | ${pkgs.coreutils}/bin/head -n 1)"
          [ -n "$action_id" ] || continue

          ${pkgs.systemd}/bin/busctl --user call \
            "$bus" "$menu" com.canonical.dbusmenu Event isvu \
            "$action_id" clicked s "" 0 >/dev/null
          exit 0
        done <<<"$items"

        exit 1
      '';
    };
    home.file.".local/bin/bluebubbles-native" = lib.mkIf config.programs.hp-os-fleet.bluebubbles.installTrayHelpers (
      let
        bbWrapped = pkgs.callPackage ./pkgs/bluebubbles-fixed.nix {
          baseBluebubbles = config.programs.hp-os-fleet.bluebubbles.package;
        };
      in {
        executable = true;
        text = ''
          #!${pkgs.bash}/bin/bash
          set -euo pipefail

          if [ -z "''${NIRI_SOCKET:-}" ] && [ -n "''${XDG_RUNTIME_DIR:-}" ]; then
            NIRI_SOCKET="$(ls "''${XDG_RUNTIME_DIR}"/niri.*.sock 2>/dev/null | ${pkgs.coreutils}/bin/head -n 1 || true)"
            [ -n "$NIRI_SOCKET" ] && export NIRI_SOCKET
          fi

          focus_existing() {
            local window_id
            window_id="$(niri msg --json windows 2>/dev/null \
              | ${pkgs.jq}/bin/jq -r \
                  '[.[] | select((.app_id // "") == "app.bluebubbles.BlueBubbles" or (.app_id // "") == "bluebubbles" or (.app_id // "") == "Bluebubbles")][0].id // empty')" || true
            if [ -z "$window_id" ]; then
              return 1
            fi
            niri msg action focus-window --id "$window_id" >/dev/null 2>&1 || true
          }

          restore_hidden() {
            if ! "${config.home.homeDirectory}/.local/bin/bluebubbles-show"; then
              return 1
            fi
            for _ in $(${pkgs.coreutils}/bin/seq 1 30); do
              if focus_existing; then
                ${pkgs.coreutils}/bin/sleep 0.2
                focus_existing || true
                return 0
              fi
              ${pkgs.coreutils}/bin/sleep 0.1
            done
            return 0
          }

          if focus_existing || restore_hidden; then
            exit 0
          fi

          lock="''${XDG_RUNTIME_DIR:-/tmp}/bluebubbles-native-launch.lock"
          exec 9>"$lock"
          if ! ${pkgs.util-linux}/bin/flock -n 9; then
            for _ in $(${pkgs.coreutils}/bin/seq 1 50); do
              if focus_existing; then
                exit 0
              fi
              ${pkgs.coreutils}/bin/sleep 0.2
            done
            exit 0
          fi

          if focus_existing || restore_hidden; then
            exit 0
          fi

          exec "${bbWrapped}/bin/bluebubbles" "$@"
        '';
      }
    );
    home.file.".local/bin/bluebubbles-single" = lib.mkIf config.programs.hp-os-fleet.bluebubbles.installTrayHelpers {
      executable = true;
      text = ''
        #!${pkgs.bash}/bin/bash
        exec "${config.home.homeDirectory}/.local/bin/bluebubbles-native" "$@"
      '';
    };
    xdg.desktopEntries."app.bluebubbles.BlueBubbles" = lib.mkIf config.programs.hp-os-fleet.bluebubbles.installTrayHelpers {
      name = "BlueBubbles";
      genericName = "iMessage Client";
      comment = "BlueBubbles client for Linux";
      exec = "${config.home.homeDirectory}/.local/bin/bluebubbles-native %U";
      icon = "app.bluebubbles.BlueBubbles";
      terminal = false;
      categories = [ "Network" "InstantMessaging" "Chat" ];
      startupNotify = true;
      settings = {
        StartupWMClass = "bluebubbles";
      };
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
    # the Iris bar, and configure close/minimize-to-tray for the active shell.
    home.activation.hpOsFleetBlueBubblesDesktop = lib.hm.dag.entryAfter [ "writeBoundary" ] ''
      $DRY_RUN_CMD ${pkgs.python3}/bin/python3 ${./bluebubbles-desktop.py} \
        ${lib.escapeShellArg config.home.homeDirectory} \
        ${lib.escapeShellArg config.xdg.configHome} \
        ${lib.escapeShellArg config.xdg.dataHome} \
        --tray-mode ${lib.escapeShellArg config.programs.hp-os-fleet.bluebubbles.trayMode}
    '';
  };
}
