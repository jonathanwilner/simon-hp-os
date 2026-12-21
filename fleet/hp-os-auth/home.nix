{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.programs.hp-os-fleet;
  ubuntuInstaller = pkgs.callPackage ./ubuntu-system.nix { };
in
{
  imports = [
    (import ../../flakes/hp-os-auth/hm-module.nix { })
  ];

  options.programs.hp-os-fleet.auth = {
    enable =
      lib.mkEnableOption "HP-OS Passkeys & Vault GUI/CLI, TPM 2.0 Owner wallet unlock, and DMS widget"
      // {
        default = true;
      };
  };

  config = lib.mkIf cfg.enable {
    programs.hpOsAuth = {
      enable = lib.mkDefault cfg.auth.enable;
      m365Reauth.enable = lib.mkDefault cfg.auth.enable;
      chromeToPassSync.enable = lib.mkDefault cfg.auth.enable;
    };
    home.packages = lib.mkIf cfg.auth.enable [ ubuntuInstaller ];
  };
}
