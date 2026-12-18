# Compatibility shim forwarding programs.goran-hp-os.appearanceSchedule to the
# shared programs.hp-os-fleet.appearanceSchedule module.
{ config, lib, ... }:
let
  cfg = config.programs.goran-hp-os.appearanceSchedule;
  defaultPackage =
    if lib.attrByPath [ "programs" "hp-os" "package" ] null config != null
    then config.programs.hp-os.package
    else null;
in {
  imports = [ ../../fleet/appearance-schedule/home.nix ];
  options.programs.goran-hp-os.appearanceSchedule = {
    package = lib.mkOption {
      type = lib.types.nullOr lib.types.package;
      default = defaultPackage;
      description = "HP-OS package that publishes the desktop appearance.";
    };
    enable = lib.mkEnableOption "local sunrise/sunset application appearance" // { default = true; };
    autoLocation = lib.mkOption {
      type = lib.types.bool;
      default = true;
      description = "Automatically resolve sunrise and sunset coordinates from IP geolocation when traveling.";
    };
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
  config = lib.mkIf (lib.attrByPath [ "programs" "goran-hp-os" "enable" ] false config) {
    programs.hp-os-fleet.appearanceSchedule = {
      enable = lib.mkDefault cfg.enable;
      package = lib.mkIf (cfg.package != null) (lib.mkDefault cfg.package);
      autoLocation = lib.mkDefault cfg.autoLocation;
      latitude = lib.mkDefault cfg.latitude;
      longitude = lib.mkDefault cfg.longitude;
    };
  };
}
