# Proxy org.freedesktop.Notifications from /run/user/%U/bus into HP-OS Quickshell's
# private D-Bus session while leaving DMS sessions untouched.
{ config, lib, pkgs, ... }:
let
  cfg = config.programs.hp-os-fleet.notificationsBridge;
  bridgePython = pkgs.python3.withPackages (ps: [ ps.pygobject3 ]);
  notificationsBridge = pkgs.writeShellApplication {
    name = "hp-os-notifications-bridge";
    runtimeInputs = [ bridgePython ];
    text = ''
      export GI_TYPELIB_PATH="${pkgs.glib.out}/lib/girepository-1.0${lib.optionalString (pkgs ? gobject-introspection) ":${pkgs.gobject-introspection}/lib/girepository-1.0"}"
      exec ${bridgePython}/bin/python3 ${../hp-os-notifications-bridge.py} "$@"
    '';
  };
  sessionWatcher = pkgs.writeShellApplication {
    name = "hp-os-notifications-bridge-session";
    runtimeInputs = [ pkgs.coreutils pkgs.util-linux pkgs.systemd ];
    text = ''
      : "''${XDG_RUNTIME_DIR:?A graphical session is required}"
      : "''${NIRI_SOCKET:?A Niri session is required}"
      [[ -S "$NIRI_SOCKET" ]] || exit 0
      umask 077
      lock="$XDG_RUNTIME_DIR/hp-os-notifications-bridge-session.lock"
      addr_file="$XDG_RUNTIME_DIR/hp-os-private-bus.address"
      exec 9>"$lock"
      flock -n 9 || exit 0
      user_bus="unix:path=$XDG_RUNTIME_DIR/bus"
      if [[ -n "''${DBUS_SESSION_BUS_ADDRESS:-}" && "$DBUS_SESSION_BUS_ADDRESS" != "$user_bus" ]]; then
        printf '%s\n' "$DBUS_SESSION_BUS_ADDRESS" > "$addr_file.tmp"
        mv -f "$addr_file.tmp" "$addr_file"
      fi
      cleanup() {
        rm -f "$addr_file" "$addr_file.tmp"
        DBUS_SESSION_BUS_ADDRESS="$user_bus" systemctl --user stop hp-os-notifications-bridge.service >/dev/null 2>&1 || true
      }
      trap cleanup EXIT
      trap 'exit 0' INT TERM HUP
      DBUS_SESSION_BUS_ADDRESS="$user_bus" systemctl --user start --no-block hp-os-notifications-bridge.service >/dev/null 2>&1 || true
      while [[ -S "$NIRI_SOCKET" ]]; do
        sleep 2
      done
    '';
  };
in {
  options.programs.hp-os-fleet.notificationsBridge = {
    enable = lib.mkEnableOption "Freedesktop notifications bridge from user D-Bus to HP-OS private bus" // { default = true; };
    package = lib.mkOption {
      type = lib.types.package;
      default = notificationsBridge;
      readOnly = true;
      description = "Packaged HP-OS user-bus notifications bridge executable.";
    };
  };

  config = lib.mkIf (config.programs.hp-os-fleet.enable && cfg.enable) {
    home.packages = [ notificationsBridge sessionWatcher ];

    # Claim org.freedesktop.Notifications inside the process rather than via
    # systemd BusName= so dms.service and this unit coexist in systemd's unit table.
    # Use mkDefault on unit attributes so hosts with transitional local units merge cleanly.
    systemd.user.services.hp-os-notifications-bridge = {
      Unit = {
        Description = lib.mkDefault "Proxy Freedesktop notifications from user D-Bus to HP-OS Quickshell private bus";
      };
      Service = {
        Type = lib.mkDefault "simple";
        Environment = lib.mkDefault [ "DBUS_SESSION_BUS_ADDRESS=unix:path=%t/bus" ];
        ExecCondition = lib.mkDefault "${notificationsBridge}/bin/hp-os-notifications-bridge --check-active-session";
        ExecStart = lib.mkDefault "${notificationsBridge}/bin/hp-os-notifications-bridge";
        Restart = lib.mkDefault "on-failure";
        RestartSec = lib.mkDefault "1s";
      };
    };

    # Wire into HP-OS's private compositor startup file on every fleet host
    # while preserving all unrelated startup lines.
    home.activation.hpOsNotificationsBridgeStartup = lib.hm.dag.entryAfter [ "writeBoundary" "linkGeneration" "hposNiriBindings" "snapdragonSessionStartup" ] ''
      $DRY_RUN_CMD ${pkgs.python3}/bin/python3 - ${lib.escapeShellArg "${config.xdg.configHome}/hp-os/niri/config.d/50-startup.kdl"} ${lib.escapeShellArg ''spawn-at-startup "${sessionWatcher}/bin/hp-os-notifications-bridge-session" // hp-os-notifications-bridge''} <<'PYTHON'
      import os
      from pathlib import Path
      import sys
      import tempfile

      startup = Path(sys.argv[1])
      desired = sys.argv[2]
      startup.parent.mkdir(parents=True, exist_ok=True)
      existing = startup.read_text().splitlines() if startup.exists() else ["// HP-OS user startup entries"]
      filtered = [
          line for line in existing
          if "// hp-os-notifications-bridge" not in line
          and "/bin/hp-os-notifications-bridge-session\"" not in line
      ]
      filtered.append(desired)
      rendered = "\n".join(filtered) + "\n"
      if not startup.exists() or startup.read_text() != rendered:
          fd, tmp = tempfile.mkstemp(prefix=".50-startup-", dir=startup.parent)
          try:
              with os.fdopen(fd, "w") as stream:
                  stream.write(rendered)
              os.chmod(tmp, 0o600)
              os.replace(tmp, startup)
          finally:
              if os.path.exists(tmp):
                  os.unlink(tmp)
      PYTHON
      if [ -z "''${DRY_RUN_CMD:-}" ] && ${notificationsBridge}/bin/hp-os-notifications-bridge --check-active-session >/dev/null 2>&1; then
        if ${pkgs.systemd}/bin/systemctl --user show-environment >/dev/null 2>&1; then
          ${pkgs.systemd}/bin/systemctl --user start --no-block hp-os-notifications-bridge.service >/dev/null 2>&1 || true
        fi
      fi
    '';
  };
}
