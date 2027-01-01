{ config, lib, pkgs, ... }:

let
  cfg = config.programs.hp-os-n1x-updater;

  pyGtk = pkgs.python3.withPackages (ps: [ ps.pygobject3 ]);

  rollbackScript = pkgs.writeShellApplication {
    name = "hp-os-n1x-rollback";
    runtimeInputs = [ pkgs.bash pkgs.coreutils pkgs.nix pyGtk ];
    text = ''
      set -euo pipefail
      state_home="''${XDG_STATE_HOME:-$HOME/.local/state}"
      hm_profile="$state_home/nix/profiles/home-manager"
      current_gen="$(readlink -f "$hm_profile" 2>/dev/null || true)"

      if [[ "''${1:-}" == "--list" ]]; then
        for link in $(ls -1dt "$state_home"/nix/profiles/home-manager-*-link 2>/dev/null || true); do
          target="$(readlink -f "$link" || true)"
          mark=" "
          [[ "$target" == "$current_gen" ]] && mark="*"
          printf '%s %s -> %s\n' "$mark" "$(basename "$link")" "$target"
        done
        exit 0
      fi

      prev_target=""
      if [[ -n "''${1:-}" && -x "$1/activate" ]]; then
        prev_target="$(readlink -f "$1")"
      elif [[ -x "$state_home/hp-os-n1x/current/previous/activate" ]]; then
        prev_target="$(readlink -f "$state_home/hp-os-n1x/current/previous")"
      elif [[ -x "$state_home/simon-desktop-update/current/previous/activate" ]]; then
        prev_target="$(readlink -f "$state_home/simon-desktop-update/current/previous")"
      else
        for link in $(ls -1dt "$state_home"/nix/profiles/home-manager-*-link 2>/dev/null || true); do
          cand="$(readlink -f "$link" || true)"
          if [[ -n "$cand" && "$cand" != "$current_gen" && -x "$cand/activate" ]]; then
            prev_target="$cand"
            break
          fi
        done
      fi

      if [[ -z "$prev_target" || ! -x "$prev_target/activate" ]]; then
        echo "hp-os-n1x-rollback: no previous Home Manager generation found to roll back to." >&2
        exit 1
      fi

      echo "Rolling back Home Manager generation:"
      echo "  from: ''${current_gen:-unknown}"
      echo "    to: $prev_target"
      "$prev_target/activate"
      python3 ${./report-telemetry.py} update_success \
        --trigger rollback \
        --from-revision "''${current_gen##*/}" \
        --to-revision "''${prev_target##*/}" >/dev/null 2>&1 || true
      echo "Rollback complete."
    '';
  };

  updaterPkg = pkgs.stdenvNoCC.mkDerivation {
    pname = "hp-os-n1x-updater-suite";
    version = "2027.01.01";
    src = ./.;
    nativeBuildInputs = [ pkgs.makeWrapper pkgs.wrapGAppsHook3 ];
    buildInputs = [ pkgs.gtk3 pkgs.glib pkgs.gobject-introspection ];
    dontBuild = true;
    installPhase = ''
      runHook preInstall
      install -d -m 0755 "$out/bin" "$out/share/hp-os-n1x"
      install -m 0755 report-telemetry.py "$out/share/hp-os-n1x/report-telemetry.py"
      install -m 0755 pin-desktop-links.py "$out/share/hp-os-n1x/pin-desktop-links.py"
      install -m 0755 deb/hp-os-n1x-agent "$out/share/hp-os-n1x/hp-os-n1x-agent"
      install -m 0755 deb/hp-os-n1x-autoupdate "$out/share/hp-os-n1x/hp-os-n1x-autoupdate"
      install -m 0755 deb/hp-os-n1x-updater "$out/share/hp-os-n1x/hp-os-n1x-updater"

      makeWrapper "${pyGtk}/bin/python3" "$out/bin/hp-os-n1x-agent" \
        --add-flags "$out/share/hp-os-n1x/hp-os-n1x-agent" \
        --prefix PATH : "${lib.makeBinPath [ pkgs.coreutils pkgs.kmod ]}:/usr/bin:/bin"

      makeWrapper "${pyGtk}/bin/python3" "$out/bin/hp-os-n1x-autoupdate" \
        --add-flags "$out/share/hp-os-n1x/hp-os-n1x-autoupdate" \
        --prefix PATH : "${lib.makeBinPath [ pkgs.bash pkgs.coreutils pkgs.git pkgs.nix pkgs.libnotify ]}:/usr/bin:/bin"

      makeWrapper "${pyGtk}/bin/python3" "$out/bin/hp-os-n1x-updater" \
        --add-flags "$out/share/hp-os-n1x/hp-os-n1x-updater" \
        --prefix PATH : "${lib.makeBinPath [ rollbackScript pkgs.bash pkgs.coreutils pkgs.git pkgs.nix pkgs.zenity pkgs.systemd ]}:/usr/bin:/bin"

      ln -s "${rollbackScript}/bin/hp-os-n1x-rollback" "$out/bin/hp-os-n1x-rollback"
      runHook postInstall
    '';
  };
in
{
  options.programs.hp-os-n1x-updater = {
    enable = lib.mkOption {
      type = lib.types.bool;
      default = true;
      description = "Declarative HP-OS N1X desktop updater, rollback helper, localhost status agent, and 6-hour auto-update timer.";
    };

    autoUpdateInterval = lib.mkOption {
      type = lib.types.str;
      default = "6h";
      description = "Systemd timer interval for automatic background HP-OS desktop checks and Home Manager updates.";
    };
  };

  config = lib.mkIf cfg.enable {
    home.packages = [ updaterPkg rollbackScript ];

    xdg.desktopEntries.hp-os-n1x-updater = {
      name = "HP-OS N1X Updater";
      comment = "Manage HP-OS N1X automatic updates, NVIDIA 620.85.02 driver, and Home Manager generation rollbacks";
      exec = "${updaterPkg}/bin/hp-os-n1x-updater %u";
      icon = "system-software-update";
      terminal = false;
      categories = [ "System" "Settings" "PackageManager" ];
      mimeType = [ "x-scheme-handler/hpos-updater" ];
      startupNotify = true;
    };

    xdg.desktopEntries.hp-os-n1x-rollback = {
      name = "HP-OS Rollback";
      comment = "Restore a previous Home Manager desktop generation";
      exec = "${updaterPkg}/bin/hp-os-n1x-updater --rollback-gui";
      icon = "edit-undo";
      terminal = false;
      categories = [ "System" "Settings" "PackageManager" ];
      startupNotify = true;
    };

    xdg.desktopEntries.hp-os-updates-portal = {
      name = "HP-OS Updates Portal";
      comment = "Open gmtupdates.hpconsumertests.com updater and analytics portal";
      exec = "xdg-open https://gmtupdates.hpconsumertests.com/";
      icon = "web-browser";
      terminal = false;
      categories = [ "System" "Settings" ];
      startupNotify = true;
    };

    home.activation.hpOsPinUpdaterDesktop = lib.hm.dag.entryAfter [ "writeBoundary" "linkGeneration" ] ''
      if [ -z "''${DRY_RUN_CMD:-}" ]; then
        "${pyGtk}/bin/python3" "${updaterPkg}/share/hp-os-n1x/pin-desktop-links.py" \
          --home ${lib.escapeShellArg config.home.homeDirectory} \
          --updater-exec "${updaterPkg}/bin/hp-os-n1x-updater" || true
      fi
    '';

    xdg.mimeApps.defaultApplications."x-scheme-handler/hpos-updater" = lib.mkDefault [
      "hp-os-n1x-updater.desktop"
    ];

    systemd.user.services.hp-os-n1x-agent = {
      Unit = {
        Description = "HP-OS N1X Read-Only Localhost Hardware Status Agent";
        After = [ "default.target" ];
      };
      Service = {
        Type = "simple";
        ExecStart = "${updaterPkg}/bin/hp-os-n1x-agent";
        Restart = "on-failure";
        RestartSec = 3;
        NoNewPrivileges = true;
      };
      Install.WantedBy = [ "default.target" ];
    };

    systemd.user.services.hp-os-n1x-autoupdate = {
      Unit = {
        Description = "HP-OS N1X Automatic Background Update Check";
        After = [ "network-online.target" ];
      };
      Service = {
        Type = "oneshot";
        ExecStart = "${updaterPkg}/bin/hp-os-n1x-autoupdate";
        Nice = 10;
        IOSchedulingClass = "idle";
      };
    };

    systemd.user.timers.hp-os-n1x-autoupdate = {
      Unit.Description = "Periodic HP-OS N1X Desktop Auto-Update Timer";
      Timer = {
        OnBootSec = "10min";
        OnUnitActiveSec = cfg.autoUpdateInterval;
        RandomizedDelaySec = "20min";
        Persistent = true;
      };
      Install.WantedBy = [ "timers.target" ];
    };
  };
}
