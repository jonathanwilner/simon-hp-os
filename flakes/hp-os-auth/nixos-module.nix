{ self ? null }:
{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.services.hpOsAuth;
  system = pkgs.stdenv.hostPlatform.system;
  defaultPackage =
    if self != null && (self ? packages) && (self.packages ? ${system}) && (self.packages.${system} ? hp-os-auth) then
      self.packages.${system}.hp-os-auth
    else if pkgs ? hp-os-auth then
      pkgs.hp-os-auth
    else
      pkgs.callPackage ./package.nix { };

  allowlistRuleModule = lib.types.submodule {
    freeformType = lib.types.attrsOf lib.types.anything;
    options = {
      domain = lib.mkOption {
        type = lib.types.str;
        description = "Canonical WebAuthn relying-party domain (e.g. hp.com, microsoftonline.com, google.com).";
      };
      group = lib.mkOption {
        type = lib.types.str;
        default = "Custom";
        description = "Display group in HP-OS Passkeys & Vault Center (HP, Microsoft, Google, Custom).";
      };
      includeSubdomains = lib.mkOption {
        type = lib.types.bool;
        default = true;
        description = "Allow all subdomains of this relying party (e.g. login.microsoftonline.com).";
      };
      enabled = lib.mkOption {
        type = lib.types.bool;
        default = true;
        description = "Enable unattended passkey assertion for matching relying parties.";
      };
      allowRegistration = lib.mkOption {
        type = lib.types.bool;
        default = false;
        description = "Whether unattended WebAuthn credential registration is allowed without interactive confirmation.";
      };
    };
  };

  defaultAllowlistRules = [
    {
      domain = "hp.com";
      group = "HP";
      includeSubdomains = true;
      enabled = true;
      allowRegistration = false;
    }
    {
      domain = "hpe.com";
      group = "HP";
      includeSubdomains = true;
      enabled = true;
      allowRegistration = false;
    }
    {
      domain = "hpconsumertests.com";
      group = "HP";
      includeSubdomains = true;
      enabled = true;
      allowRegistration = false;
    }
    {
      domain = "pingone.com";
      group = "HP";
      includeSubdomains = true;
      enabled = true;
      allowRegistration = false;
    }
    {
      domain = "microsoft.com";
      group = "Microsoft";
      includeSubdomains = true;
      enabled = true;
      allowRegistration = false;
    }
    {
      domain = "microsoftonline.com";
      group = "Microsoft";
      includeSubdomains = true;
      enabled = true;
      allowRegistration = false;
    }
    {
      domain = "live.com";
      group = "Microsoft";
      includeSubdomains = true;
      enabled = true;
      allowRegistration = false;
    }
    {
      domain = "office.com";
      group = "Microsoft";
      includeSubdomains = true;
      enabled = true;
      allowRegistration = false;
    }
    {
      domain = "microsoft365.com";
      group = "Microsoft";
      includeSubdomains = true;
      enabled = true;
      allowRegistration = false;
    }
    {
      domain = "sharepoint.com";
      group = "Microsoft";
      includeSubdomains = true;
      enabled = true;
      allowRegistration = false;
    }
    {
      domain = "google.com";
      group = "Google";
      includeSubdomains = true;
      enabled = true;
      allowRegistration = false;
    }
    {
      domain = "gmail.com";
      group = "Google";
      includeSubdomains = true;
      enabled = true;
      allowRegistration = false;
    }
    {
      domain = "youtube.com";
      group = "Google";
      includeSubdomains = true;
      enabled = true;
      allowRegistration = false;
    }
  ];

  bootEscapeScript = ''
    (
      entries_dir="''${HPOS_BOOT_ENTRIES_DIR:-/boot/loader/entries}"
      if [ -d "$entries_dir" ]; then
        newest_entry="$(
          ${pkgs.coreutils}/bin/ls -1 "$entries_dir"/nixos-generation-*.conf 2>/dev/null \
            | ${pkgs.gnugrep}/bin/grep -v -- '-escape' \
            | ${pkgs.coreutils}/bin/sort -V \
            | ${pkgs.coreutils}/bin/tail -n 1 || true
        )"
        if [ -n "$newest_entry" ] && [ -f "$newest_entry" ]; then
          escape_tmp="$entries_dir/.nixos-zz-hpos-auth-escape.conf.tmp"
          escape_dst="$entries_dir/nixos-zz-hpos-auth-escape.conf"
          ${pkgs.gawk}/bin/awk '
            /^title([[:space:]]|$)/ {
              print "title NixOS (SAFE AUTH ESCAPE - TPM & Passkey Auto-Auth OFF)"
              title_written = 1
              next
            }
            /^sort-key([[:space:]]|$)/ {
              next
            }
            /^options([[:space:]]|$)/ {
              if ($0 ~ /(^|[[:space:]])hpos\.auth=off([[:space:]]|$)/) {
                print $0
              } else {
                print $0 " hpos.auth=off"
              }
              options_written = 1
              next
            }
            { print $0 }
            END {
              if (!title_written) {
                print "title NixOS (SAFE AUTH ESCAPE - TPM & Passkey Auto-Auth OFF)"
              }
              if (!options_written) {
                print "options hpos.auth=off"
              }
              print "sort-key zz-hpos-auth-escape"
            }
          ' "$newest_entry" > "$escape_tmp"
          ${pkgs.coreutils}/bin/chmod 0644 "$escape_tmp"
          ${pkgs.coreutils}/bin/mv -f "$escape_tmp" "$escape_dst"
        fi
      fi
    ) || true
  '';
in
{
  _file = ./nixos-module.nix;
  key = "hp-os-auth-nixos-module";

  options.services.hpOsAuth = {
    enable = lib.mkEnableOption "HP-OS automatic passkey allowlist, Chrome/ksecretd -> pass vault, and TPM 2.0 Owner wallet auto-open";

    package = lib.mkOption {
      type = lib.types.package;
      default = defaultPackage;
      defaultText = lib.literalExpression "self.packages.\${pkgs.stdenv.hostPlatform.system}.hp-os-auth";
      description = "Package providing hp-os-auth, hp-os-auth-escape, and hp-os-auth-center.";
    };

    user = lib.mkOption {
      type = lib.types.str;
      default = "jonathan";
      description = "Primary unprivileged desktop user granted TPM 2.0 tss group access and session variables.";
    };

    primaryPasswordStore = lib.mkOption {
      type = lib.types.enum [
        "chrome-ksecretd"
        "pass"
      ];
      default = "chrome-ksecretd";
      description = "Primary password vault backend queried before falling back.";
    };

    fallbackPasswordStore = lib.mkOption {
      type = lib.types.enum [
        "pass"
        "chrome-ksecretd"
        "none"
      ];
      default = "pass";
      description = "Secondary fallback password vault backend.";
    };

    tpmDevice = lib.mkOption {
      type = lib.types.str;
      default = "/dev/tpmrm0";
      description = "Linux TPM 2.0 kernel resource manager device.";
    };

    tpmHierarchy = lib.mkOption {
      type = lib.types.enum [ "ESYS_TR_RH_OWNER" ];
      default = "ESYS_TR_RH_OWNER";
      description = "Mandatory TPM 2.0 Owner storage hierarchy (never bound to PCR 7).";
    };

    bindPcr7 = lib.mkOption {
      type = lib.types.bool;
      default = false;
      description = "Forbidden PCR 7 binding flag (must remain false so kernel and firmware updates never lock out keys).";
    };

    enableTpmWalletAutoUnlock = lib.mkOption {
      type = lib.types.bool;
      default = true;
      description = "Enable non-PAM TPM 2.0 Owner hierarchy user-session KWallet/ksecretd auto-unlock.";
    };

    enableBootEscapeEntry = lib.mkOption {
      type = lib.types.bool;
      default = true;
      description = "Generate a systemd-boot Escape Valve entry appending hpos.auth=off.";
    };

    defaultAllowlistDomains = lib.mkOption {
      type = lib.types.listOf allowlistRuleModule;
      default = defaultAllowlistRules;
      description = "Default relying-party passkey allowlist rules for HP, Microsoft, and Google.";
    };

    tpmWalletEnroll = {
      enable = lib.mkEnableOption "guarded, idempotent TPM 2.0 Owner-hierarchy KDE Wallet enrollment from an agenix secret file";

      user = lib.mkOption {
        type = lib.types.str;
        default = cfg.user;
        defaultText = lib.literalExpression "config.services.hpOsAuth.user";
        description = "Unprivileged user whose ~/.local/state/hpos-auth/kdewallet.tpm2.* blobs are sealed.";
      };

      passwordFile = lib.mkOption {
        type = lib.types.nullOr lib.types.str;
        default = null;
        description = "Path to root-readable secret file (e.g. config.age.secrets.<host>-kwallet-password.path), passed safely via systemd LoadCredential.";
      };

      verifyUnseal = lib.mkOption {
        type = lib.types.bool;
        default = true;
        description = "Immediately unseal from the TPM after sealing and verify a 56/56-byte match.";
      };

      rollbackOnFailure = lib.mkOption {
        type = lib.types.bool;
        default = true;
        description = "Automatically remove sealed TPM blobs (clear-wallet-seal) if sealing or verification fails.";
      };
    };
  };

  config = lib.mkIf cfg.enable (
    lib.mkMerge [
      {
        # 1. Hard Compile-Time Safety Assertions (ZERO PAM LOCKOUT: security.pam.services.* is never touched!)
        assertions = [
          {
            assertion = !cfg.bindPcr7;
            message = "services.hpOsAuth.bindPcr7 must remain false: TPM 2.0 Owner hierarchy (ESYS_TR_RH_OWNER) with zero PCR 7 binding is mandatory so kernel/boot updates never lock out keys.";
          }
          {
            assertion = cfg.user != "root";
            message = "services.hpOsAuth.user must be an unprivileged desktop user, never root.";
          }
          {
            assertion = (!cfg.tpmWalletEnroll.enable) || (cfg.tpmWalletEnroll.passwordFile != null);
            message = "services.hpOsAuth.tpmWalletEnroll.passwordFile must be set when tpmWalletEnroll.enable = true.";
          }
          {
            assertion = (!cfg.tpmWalletEnroll.enable) || (cfg.tpmWalletEnroll.user != "root");
            message = "services.hpOsAuth.tpmWalletEnroll.user must be an unprivileged desktop user, never root.";
          }
        ];

        # 2. TPM 2.0 & /dev/uhid Permissions
        boot.kernelModules = [ "uhid" ];
        security.tpm2.enable = lib.mkDefault true;
        security.tpm2.tctiEnvironment.enable = lib.mkDefault true;

        users.users.${cfg.user}.extraGroups = [ "tss" ];

        services.udev.extraRules = ''
          KERNEL=="tpmrm0", MODE="0660", GROUP="tss"
          KERNEL=="uhid", SUBSYSTEM=="misc", MODE="0660", GROUP="tss", TAG+="uaccess"
        '';

        systemd.tmpfiles.rules = [
          "d /var/lib/hpos-auth 0755 root root -"
        ];

        environment.etc."hpos-auth/default-allowlist.json".text = builtins.toJSON {
          version = 1;
          rules = cfg.defaultAllowlistDomains;
        };

        environment.systemPackages = [
          cfg.package
          pkgs.tpm2-tools
          pkgs.libsecret
          pkgs.age
          pkgs.mkpasswd
        ];

        environment.sessionVariables = {
          HPOS_AUTH_PRIMARY_STORE = cfg.primaryPasswordStore;
          HPOS_AUTH_FALLBACK_STORE = cfg.fallbackPasswordStore;
          HPOS_AUTH_TPM_DEVICE = cfg.tpmDevice;
          HPOS_AUTH_TPM_HIERARCHY = "ESYS_TR_RH_OWNER";
          HPOS_AUTH_NO_PCR7 = "1";
          PASSLESS_ALLOWLIST_FILE = "/home/${cfg.user}/.config/hpos-auth/allowlist.json";
          HPOS_PASS_DIR = lib.mkDefault "/home/${cfg.user}/.local/share/passless/password-store";
          HPOS_PASS_GNUPGHOME = lib.mkDefault "/home/${cfg.user}/.local/share/passless/gnupg";
        };
      }

      # 3. Zero-Overhead systemd-boot Escape Menu Entry
      (lib.mkIf (cfg.enableBootEscapeEntry && config.boot.loader.systemd-boot.enable) {
        system.activationScripts.hposAuthBootEscape.text = bootEscapeScript;
        boot.loader.systemd-boot.extraInstallCommands = lib.mkAfter bootEscapeScript;
      })

      # 4. Guarded, Idempotent TPM 2.0 Wallet Enrollment from an agenix Secret File (LoadCredential)
      (lib.mkIf cfg.tpmWalletEnroll.enable {
        users.users.${cfg.tpmWalletEnroll.user}.extraGroups = [ "tss" ];

        systemd.tmpfiles.rules = [
          "d /home/${cfg.tpmWalletEnroll.user}/.local/state/hpos-auth 0700 ${cfg.tpmWalletEnroll.user} users -"
          "d /home/${cfg.tpmWalletEnroll.user}/.local/share/kwalletd 0700 ${cfg.tpmWalletEnroll.user} users -"
        ];

        systemd.services."hpos-tpm-wallet-enroll-${cfg.tpmWalletEnroll.user}" = {
          description = "Guarded TPM 2.0 Owner-hierarchy KDE Wallet enrollment for ${cfg.tpmWalletEnroll.user} (No PCR 7)";
          wantedBy = [ "multi-user.target" ];
          after = [
            "local-fs.target"
            "systemd-udev-settle.service"
          ];
          unitConfig = {
            ConditionKernelCommandLine = "!hpos.auth=off";
            ConditionPathExists = [
              cfg.tpmDevice
              cfg.tpmWalletEnroll.passwordFile
              "!/var/lib/hpos-auth/DISABLED"
              "!/home/${cfg.tpmWalletEnroll.user}/.config/hpos-auth/DISABLED"
            ];
          };
          serviceConfig = {
            Type = "oneshot";
            User = cfg.tpmWalletEnroll.user;
            SupplementaryGroups = [ "tss" ];
            LoadCredential = "wallet-password:${cfg.tpmWalletEnroll.passwordFile}";
            Environment = [
              "HPOS_AUTH_TPM_DEVICE=${cfg.tpmDevice}"
              "HPOS_AUTH_TPM_HIERARCHY=ESYS_TR_RH_OWNER"
              "HPOS_AUTH_NO_PCR7=1"
            ];
            ExecStart = lib.concatStringsSep " " (
              [ "${cfg.package}/bin/hp-os-auth-tpm-enroll-guard" ]
              ++ lib.optional (!cfg.tpmWalletEnroll.verifyUnseal) "--no-verify"
              ++ lib.optional (!cfg.tpmWalletEnroll.rollbackOnFailure) "--no-rollback"
            );
            NoNewPrivileges = true;
            PrivateTmp = true;
            ProtectSystem = "strict";
            ReadWritePaths = [
              "/home/${cfg.tpmWalletEnroll.user}/.local/state/hpos-auth"
              "/home/${cfg.tpmWalletEnroll.user}/.local/share/kwalletd"
            ];
          };
        };
      })
    ]
  );
}
