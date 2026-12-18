# Shared solar sunrise/sunset appearance schedule for active HP-OS sessions.
# Runs only while a live HP-OS Quickshell runtime is active so DMS sessions and
# dms-theme-sync stay completely undisturbed.
{ config, lib, pkgs, osConfig ? {}, ... }:
let
  cfg = config.programs.hp-os-fleet.appearanceSchedule;
  defaultHpOsPackage =
    if lib.attrByPath [ "programs" "hp-os" "enable" ] false config then config.programs.hp-os.package
    else if lib.attrByPath [ "programs" "hp-os" "enable" ] false osConfig then osConfig.programs.hp-os.package
    else null;
  appearanceArg = lib.optionalString (cfg.package != null)
    " --appearance ${lib.escapeShellArg "${cfg.package}/bin/hp-os-appearance"}";
  locationFlag = if cfg.autoLocation then "--auto-location" else "--no-auto-location";
  scheduler = pkgs.writeShellScriptBin "hp-os-appearance-schedule" ''
    export PATH="${lib.makeBinPath [ pkgs.iproute2 pkgs.systemd pkgs.coreutils ]}:$PATH"
    exec ${pkgs.python3}/bin/python3 ${./hp-os-appearance-schedule.py} \
      --sunwait ${pkgs.sunwait}/bin/sunwait${appearanceArg} \
      ${locationFlag} \
      --system-location-file ${lib.escapeShellArg cfg.systemLocationFile} \
      --latitude ${toString cfg.latitude} --longitude ${toString cfg.longitude} "$@"
  '';
in {
  options.programs.hp-os-fleet.appearanceSchedule = {
    enable = lib.mkEnableOption "local sunrise/sunset application appearance for active HP-OS sessions" // { default = true; };
    package = lib.mkOption {
      type = lib.types.nullOr lib.types.package;
      default = defaultHpOsPackage;
      description = "HP-OS package that publishes desktop appearance (auto-discovered from HP_OS_LAUNCHER or PATH when null).";
    };
    autoLocation = lib.mkOption {
      type = lib.types.bool;
      default = true;
      description = "Automatically resolve sunrise and sunset coordinates from physical IP geolocation (falling back to system IANA timezone coordinates when offline or behind a full-tunnel VPN).";
    };
    systemLocationFile = lib.mkOption {
      type = lib.types.str;
      default = "/var/lib/hp-os-location/location.json";
      description = "Path to physical-interface IP geolocation JSON written by the host location service.";
    };
    # Fallback coordinates used only when autoLocation is false or all dynamic sources are unavailable.
    latitude = lib.mkOption {
      type = lib.types.float;
      default = 34.05;
      description = "Fallback latitude for local sunrise and sunset when automatic geolocation is disabled or unavailable.";
    };
    longitude = lib.mkOption {
      type = lib.types.float;
      default = -118.24;
      description = "Fallback longitude for local sunrise and sunset when automatic geolocation is disabled or unavailable.";
    };
  };

  config = lib.mkIf (config.programs.hp-os-fleet.enable && cfg.enable) {
    assertions = [
      { assertion = cfg.latitude >= -90 && cfg.latitude <= 90; message = "HP-OS appearance latitude must be between -90 and 90."; }
      { assertion = cfg.longitude >= -180 && cfg.longitude <= 180; message = "HP-OS appearance longitude must be between -180 and 180."; }
    ];
    home.packages = [ scheduler ];
    systemd.user.services.hp-os-appearance-schedule = {
      Unit.Description = "Apply sunrise/sunset appearance to the active HP-OS session";
      Service = {
        Type = "oneshot";
        ExecCondition = "${scheduler}/bin/hp-os-appearance-schedule --check-active-session";
        ExecStart = "${scheduler}/bin/hp-os-appearance-schedule";
        TimeoutStartSec = 45;
      };
    };
    systemd.user.timers.hp-os-appearance-schedule = {
      Unit.Description = "Check HP-OS sunrise/sunset appearance every minute";
      Timer = {
        OnStartupSec = "10s";
        OnUnitActiveSec = "1min";
        AccuracySec = "1s";
      };
      Install.WantedBy = [ "timers.target" ];
    };
  };
}
