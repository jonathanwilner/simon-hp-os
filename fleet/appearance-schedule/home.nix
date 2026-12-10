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
  scheduler = pkgs.writeShellScriptBin "hp-os-appearance-schedule" ''
    exec ${pkgs.python3}/bin/python3 ${./hp-os-appearance-schedule.py} \
      --sunwait ${pkgs.sunwait}/bin/sunwait${appearanceArg} \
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
    # Match the established DMS_THEME_LAT/LON fleet location.
    latitude = lib.mkOption {
      type = lib.types.float;
      default = 34.05;
      description = "Latitude for local sunrise and sunset (Los Angeles by default).";
    };
    longitude = lib.mkOption {
      type = lib.types.float;
      default = -118.24;
      description = "Longitude for local sunrise and sunset (Los Angeles by default).";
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
