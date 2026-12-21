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

  passWithOtp = lib.hiPrio (
    if pkgs.pass ? withExtensions then
      pkgs.pass.withExtensions (exts: [ exts.pass-otp ])
    else
      pkgs.pass
  );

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
      description = "Package providing hp-os-auth, hp-os-auth-escape, hp-os-auth-center, and hp-os-auth-m365-reauth.";
    };

    enableTpmWalletAutoUnlock = lib.mkOption {
      type = lib.types.bool;
      default = true;
      description = "Start hpos-tpm-wallet-unlock.service before passless.service to unlock ksecretd/KWallet via TPM 2.0 Owner hierarchy.";
    };

    integratePassless = lib.mkOption {
      type = lib.types.bool;
      default = true;
      description = "Wire PASSLESS_ALLOWLIST_FILE into passless.service when services.passless.enable is active.";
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

    passStoreDir = lib.mkOption {
      type = lib.types.str;
      default = "${config.home.homeDirectory}/.local/share/passless/password-store";
      defaultText = lib.literalExpression ''"''${config.home.homeDirectory}/.local/share/passless/password-store"'';
      description = "Dedicated fleet passless password-store directory.";
    };

    passGnupgHome = lib.mkOption {
      type = lib.types.str;
      default = "${config.home.homeDirectory}/.local/share/passless/gnupg";
      defaultText = lib.literalExpression ''"''${config.home.homeDirectory}/.local/share/passless/gnupg"'';
      description = "Dedicated fleet passless GnuPG keyring directory passed via PASSWORD_STORE_GPG_OPTS without overriding global GNUPGHOME.";
    };

    installPassCli = lib.mkOption {
      type = lib.types.bool;
      default = true;
      description = "Install pass with pass-otp extension into home.packages.";
    };

    m365Reauth = {
      enable = lib.mkEnableOption "declarative M365 -> PingOne -> passless CDP session auto-recovery service and timer";

      cdpUrl = lib.mkOption {
        type = lib.types.str;
        default = "http://127.0.0.1:9222";
        description = "Local Chrome DevTools Protocol HTTP endpoint.";
      };

      email = lib.mkOption {
        type = lib.types.str;
        default = "jonathan.wilner@hp.com";
        description = "Corporate M365 / PingOne email hint (never enters passwords).";
      };

      interval = lib.mkOption {
        type = lib.types.str;
        default = "2m";
        description = "OnUnitActiveSec interval for m365-cdp-reauth.timer.";
      };

      onBootSec = lib.mkOption {
        type = lib.types.str;
        default = "45s";
        description = "OnBootSec initial delay for m365-cdp-reauth.timer.";
      };
    };

    chromeToPassSync = {
      enable = lib.mkEnableOption "periodic idempotent Chrome Login Data -> fleet passless-store encrypted vault sync";

      interval = lib.mkOption {
        type = lib.types.str;
        default = "30m";
        description = "OnUnitActiveSec interval for hpos-chrome-pass-sync.timer.";
      };

      onBootSec = lib.mkOption {
        type = lib.types.str;
        default = "2m";
        description = "OnBootSec initial delay for hpos-chrome-pass-sync.timer.";
      };

      gitPush = lib.mkOption {
        type = lib.types.bool;
        default = false;
        description = "Pass --git-push to hp-os-auth sync-pass.";
      };
    };

    tpmWalletEnroll = {
      enable = lib.mkEnableOption "guarded, idempotent Home Manager TPM 2.0 Owner-hierarchy wallet/keyring enrollment from an agenix secret file";

      passwordFile = lib.mkOption {
        type = lib.types.nullOr lib.types.str;
        default = null;
        description = "Path to user-readable agenix secret file (e.g. config.age.secrets.<host>-kwallet-password.path).";
      };

      verifyUnseal = lib.mkOption {
        type = lib.types.bool;
        default = true;
        description = "Immediately unseal from hardware TPM 2.0 after sealing and verify exact match.";
      };

      rollbackOnFailure = lib.mkOption {
        type = lib.types.bool;
        default = true;
        description = "Automatically clear TPM sealed blobs if sealing or verification fails.";
      };
    };
  };

  config = lib.mkIf cfg.enable (
    lib.mkMerge [
      {
        home.packages = [ cfg.package ] ++ lib.optional cfg.installPassCli passWithOtp;

        home.sessionVariables = {
          HPOS_AUTH_PRIMARY_STORE = lib.mkDefault "chrome-ksecretd";
          HPOS_AUTH_FALLBACK_STORE = lib.mkDefault "pass";
          HPOS_AUTH_TPM_DEVICE = lib.mkDefault "/dev/tpmrm0";
          HPOS_AUTH_TPM_HIERARCHY = lib.mkDefault "ESYS_TR_RH_OWNER";
          HPOS_AUTH_NO_PCR7 = lib.mkDefault "1";
          PASSLESS_ALLOWLIST_FILE = lib.mkDefault allowlistPath;
          HPOS_PASS_DIR = lib.mkDefault cfg.passStoreDir;
          HPOS_PASS_GNUPGHOME = lib.mkDefault cfg.passGnupgHome;
          PASSWORD_STORE_DIR = lib.mkDefault cfg.passStoreDir;
          PASSWORD_STORE_GPG_OPTS = lib.mkDefault "--homedir ${cfg.passGnupgHome}";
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

        systemd.user.services.m365-cdp-reauth = lib.mkIf cfg.m365Reauth.enable {
          Unit = {
            Description = "HP-OS M365 -> PingOne -> passless CDP Session Auto-Recovery";
            After = [
              "graphical-session.target"
              "passless.service"
            ];
            ConditionKernelCommandLine = "!hpos.auth=off";
            ConditionPathExists = [
              "!/var/lib/hpos-auth/DISABLED"
              "!%h/.config/hpos-auth/DISABLED"
            ];
          };
          Service = {
            Type = "oneshot";
            TimeoutStartSec = "45s";
            ExecStart = "${cfg.package}/bin/hp-os-auth-m365-reauth --cdp-url ${lib.escapeShellArg cfg.m365Reauth.cdpUrl} --email ${lib.escapeShellArg cfg.m365Reauth.email}";
          };
        };

        systemd.user.timers.m365-cdp-reauth = lib.mkIf cfg.m365Reauth.enable {
          Unit = {
            Description = "Periodic HP-OS M365 -> PingOne -> passless CDP Session Auto-Recovery Timer";
          };
          Timer = {
            OnBootSec = cfg.m365Reauth.onBootSec;
            OnUnitActiveSec = cfg.m365Reauth.interval;
            Persistent = true;
          };
          Install = {
            WantedBy = [ "timers.target" ];
          };
        };

        systemd.user.services.hpos-chrome-pass-sync = lib.mkIf cfg.chromeToPassSync.enable {
          Unit = {
            Description = "HP-OS Chrome Login Data -> Fleet passless-store Encrypted Vault Sync";
            After = [ "hpos-tpm-wallet-unlock.service" ];
            ConditionKernelCommandLine = "!hpos.auth=off";
            ConditionPathExists = [
              "!/var/lib/hpos-auth/DISABLED"
              "!%h/.config/hpos-auth/DISABLED"
            ];
          };
          Service = {
            Type = "oneshot";
            TimeoutStartSec = "120s";
            Environment = [
              "HPOS_PASS_DIR=${cfg.passStoreDir}"
              "HPOS_PASS_GNUPGHOME=${cfg.passGnupgHome}"
            ];
            ExecStart = "-${cfg.package}/bin/hp-os-auth sync-pass${lib.optionalString cfg.chromeToPassSync.gitPush " --git-push"}";
          };
        };

        systemd.user.timers.hpos-chrome-pass-sync = lib.mkIf cfg.chromeToPassSync.enable {
          Unit = {
            Description = "Periodic HP-OS Chrome Login Data -> Fleet passless-store Encrypted Vault Sync Timer";
          };
          Timer = {
            OnBootSec = cfg.chromeToPassSync.onBootSec;
            OnUnitActiveSec = cfg.chromeToPassSync.interval;
            Persistent = true;
          };
          Install = {
            WantedBy = [ "timers.target" ];
          };
        };

        systemd.user.services.hpos-tpm-wallet-enroll = lib.mkIf (cfg.tpmWalletEnroll.enable && cfg.tpmWalletEnroll.passwordFile != null) {
          Unit = {
            Description = "Guarded HP-OS TPM 2.0 Owner Wallet & Keyring Enrollment from agenix (No PCR 7)";
            After = [ "agenix.service" ];
            Before = [
              "hpos-tpm-wallet-unlock.service"
              "passless.service"
            ];
            ConditionKernelCommandLine = "!hpos.auth=off";
            ConditionPathExists = [
              "/dev/tpmrm0"
              cfg.tpmWalletEnroll.passwordFile
              "!/var/lib/hpos-auth/DISABLED"
              "!%h/.config/hpos-auth/DISABLED"
            ];
          };
          Service = {
            Type = "oneshot";
            RemainAfterExit = true;
            TimeoutStartSec = "15s";
            ExecStart = lib.concatStringsSep " " (
              [
                "${cfg.package}/bin/hp-os-auth-tpm-enroll-guard"
                "--password-file"
                (lib.escapeShellArg cfg.tpmWalletEnroll.passwordFile)
              ]
              ++ lib.optional (!cfg.tpmWalletEnroll.verifyUnseal) "--no-verify"
              ++ lib.optional (!cfg.tpmWalletEnroll.rollbackOnFailure) "--no-rollback"
            );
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
          ]
        )
      ))
    ]
  );
}
