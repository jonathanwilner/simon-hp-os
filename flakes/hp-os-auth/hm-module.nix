{ self ? null }:
{
  config,
  lib,
  options,
  pkgs,
  ...
}:
let
  cfg = config.programs.hpOsAuth;
  system = pkgs.stdenv.hostPlatform.system;
  defaultPackage =
    if self != null && (self ? packages) && (self.packages ? ${system}) && (self.packages.${system} ? hp-os-auth) then
      self.packages.${system}.hp-os-auth
    else if pkgs ? hp-os-auth then
      pkgs.hp-os-auth
    else
      pkgs.callPackage ./package.nix { };

  allowlistPath = "${config.home.homeDirectory}/.config/hpos-auth/allowlist.json";
  dmsDir = builtins.path {
    path = ./dms;
    name = "hp-os-auth-dms";
  };

  dagEntryAfter =
    deps: data:
    if (lib ? hm) && (lib.hm ? dag) then
      lib.hm.dag.entryAfter deps data
    else if (config ? lib) && (config.lib ? dag) then
      config.lib.dag.entryAfter deps data
    else
      {
        after = deps;
        before = [ ];
        inherit data;
      };

  seedScript =
    ''
      allowlist_dir=${lib.escapeShellArg "${config.home.homeDirectory}/.config/hpos-auth"}
      allowlist_file=${lib.escapeShellArg allowlistPath}
      mkdir -p "$allowlist_dir" && chmod 700 "$allowlist_dir" || true
    ''
    + lib.optionalString (cfg.initialAllowlistJson != null) ''
      if [ ! -e "$allowlist_file" ]; then
        install -m 600 ${lib.escapeShellArg (toString cfg.initialAllowlistJson)} "$allowlist_file" || true
      fi
    ''
    + ''
      ${cfg.package}/bin/hp-os-auth allowlist ensure-defaults || true
      if [ -f "$allowlist_file" ]; then
        chmod 600 "$allowlist_file" || true
      fi
    '';
in
{
  _file = ./hm-module.nix;
  key = "hp-os-auth-hm-module";

  options.programs.hpOsAuth = {
    enable = lib.mkEnableOption "HP-OS user-session passkey allowlist seeding, TPM 2.0 Owner wallet auto-unlock, and passless integration";

    package = lib.mkOption {
      type = lib.types.package;
      default = defaultPackage;
      defaultText = lib.literalExpression "self.packages.\${pkgs.stdenv.hostPlatform.system}.hp-os-auth";
      description = "Package providing hp-os-auth, hp-os-auth-escape, and hp-os-auth-center.";
    };

    enableTpmWalletAutoUnlock = lib.mkOption {
      type = lib.types.bool;
      default = true;
      description = "Start hpos-tpm-wallet-unlock.service before passless.service to unlock ksecretd/KWallet via TPM 2.0 Owner hierarchy.";
    };

    integratePassless = lib.mkOption {
      type = lib.types.bool;
      default = true;
      description = "Wire PASSLESS_ALLOWLIST_FILE and escape-valve Unit conditions into passless.service when services.passless.enable is active.";
    };

    initialAllowlistJson = lib.mkOption {
      type = lib.types.nullOr lib.types.path;
      default = null;
      description = "Optional JSON file seeded with mode 0600 only when ~/.config/hpos-auth/allowlist.json does not yet exist.";
    };

    enableDmsWidget = lib.mkOption {
      type = lib.types.bool;
      default = true;
      description = "Install and register the native DankMaterialShell (DMS) top-bar Passkeys & Vault widget (hpOsAuth).";
    };
  };

  config = lib.mkIf cfg.enable (
    lib.mkMerge [
      {
        home.packages = [ cfg.package ];

        home.sessionVariables = {
          HPOS_AUTH_PRIMARY_STORE = lib.mkDefault "chrome-ksecretd";
          HPOS_AUTH_FALLBACK_STORE = lib.mkDefault "pass";
          HPOS_AUTH_TPM_DEVICE = lib.mkDefault "/dev/tpmrm0";
          HPOS_AUTH_TPM_HIERARCHY = lib.mkDefault "ESYS_TR_RH_OWNER";
          HPOS_AUTH_NO_PCR7 = lib.mkDefault "1";
          PASSLESS_ALLOWLIST_FILE = lib.mkDefault allowlistPath;
        };

        home.activation.seedHpOsAuthAllowlist = dagEntryAfter [ "writeBoundary" ] seedScript;

        systemd.user.services.hpos-tpm-wallet-unlock = lib.mkIf cfg.enableTpmWalletAutoUnlock {
          Unit = {
            Description = "HP-OS TPM 2.0 Owner Auto-Unlock for ksecretd and KWallet (No PCR 7)";
            After = [
              "graphical-session-pre.target"
              "dbus.socket"
            ];
            Before = [ "passless.service" ];
            ConditionKernelCommandLine = "!hpos.auth=off";
            ConditionPathExists = [
              "!/var/lib/hpos-auth/DISABLED"
              "!%h/.config/hpos-auth/DISABLED"
            ];
          };
          Service = {
            Type = "oneshot";
            RemainAfterExit = true;
            TimeoutStartSec = "8s";
            ExecStart = "-${cfg.package}/bin/hp-os-auth unlock-wallet";
          };
          Install = {
            WantedBy = [
              "graphical-session.target"
              "default.target"
            ];
          };
        };
      }

      (lib.optionalAttrs ((options ? xdg) && (options.xdg ? configFile)) (
        lib.mkIf cfg.enableDmsWidget {
          xdg.configFile."DankMaterialShell/plugins/hpOsAuth".source = dmsDir;
          home.activation.registerHpOsAuthDms = dagEntryAfter [
            "writeBoundary"
            "linkGeneration"
            "dmsSettingsInit"
            "goranDmsSettingsInit"
            "goranDmsVpnWidgets"
            "hpOsFleetAppearanceDefaults"
          ] ''
            if [ -z "''${DRY_RUN_CMD:-}" ]; then
              ${pkgs.python3}/bin/python3 ${dmsDir}/register-dms.py \
                "${config.xdg.configHome}/DankMaterialShell" \
                ${lib.escapeShellArg "${cfg.package}/bin/hp-os-auth"} \
                ${lib.escapeShellArg "${cfg.package}/bin/hp-os-auth-escape"} \
                ${lib.escapeShellArg "${cfg.package}/bin/hp-os-auth-center"} || true
            fi
          '';
        }
      ))

      (lib.optionalAttrs ((options ? services) && (options.services ? passless)) (
        lib.mkIf (cfg.integratePassless && (config.services.passless.enable or false)) (
          lib.mkMerge [
            {
              services.passless.environment.PASSLESS_ALLOWLIST_FILE = lib.mkDefault allowlistPath;
              systemd.user.services.passless.Install.WantedBy = lib.mkAfter [ "default.target" ];
            }
            (lib.optionalAttrs (options.services.passless ? allowlistFile) {
              services.passless.allowlistFile = lib.mkDefault allowlistPath;
            })
            (
              if (options.services.passless ? escapeCheck) then
                {
                  services.passless.escapeCheck = lib.mkDefault true;
                }
              else
                {
                  systemd.user.services.passless.Unit = {
                    ConditionKernelCommandLine = lib.mkDefault "!hpos.auth=off";
                    ConditionPathExists = [
                      "!/var/lib/hpos-auth/DISABLED"
                      "!%h/.config/hpos-auth/DISABLED"
                    ];
                  };
                }
            )
          ]
        )
      ))
    ]
  );
}
