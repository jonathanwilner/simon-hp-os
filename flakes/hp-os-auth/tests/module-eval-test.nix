{ pkgs, self }:
let
  inherit (pkgs) lib;
  system = pkgs.stdenv.hostPlatform.system;
  pkg = self.packages.${system}.hp-os-auth;

  evalNixos =
    extraModule:
    import "${pkgs.path}/nixos/lib/eval-config.nix" {
      inherit system;
      modules = [
        self.nixosModules.default
        {
          boot.loader.systemd-boot.enable = true;
          fileSystems."/" = {
            device = "/dev/disk/by-label/nixos";
            fsType = "ext4";
          };
          services.openssh.enable = true;
          users.users.jonathan = {
            isNormalUser = true;
            home = "/home/jonathan";
          };
          system.stateVersion = "25.05";
        }
        extraModule
      ];
    };

  baselineEval = evalNixos {
    services.hpOsAuth.enable = false;
  };

  validEval = evalNixos {
    services.hpOsAuth.enable = true;
  };

  badPcr7Eval = evalNixos {
    services.hpOsAuth = {
      enable = true;
      bindPcr7 = true;
    };
  };

  badRootUserEval = evalNixos {
    services.hpOsAuth = {
      enable = true;
      user = "root";
    };
  };

  badEnrollNoFileEval = evalNixos {
    services.hpOsAuth = {
      enable = true;
      tpmWalletEnroll.enable = true;
    };
  };

  validEnrollEval = evalNixos {
    services.hpOsAuth = {
      enable = true;
      tpmWalletEnroll = {
        enable = true;
        passwordFile = "/run/agenix/slazenger-kwallet-password";
      };
    };
  };

  enforceAssertions =
    evaled:
    let
      failed = builtins.filter (a: !a.assertion) evaled.config.assertions;
    in
    if failed == [ ] then
      true
    else
      throw (lib.concatMapStringsSep "\n" (a: a.message) failed);

  validAssertionsPass = (builtins.tryEval (enforceAssertions validEval)).success;
  badPcr7FailsTryEval = !(builtins.tryEval (enforceAssertions badPcr7Eval)).success;
  badRootFailsTryEval = !(builtins.tryEval (enforceAssertions badRootUserEval)).success;
  badEnrollNoFileFailsTryEval = !(builtins.tryEval (enforceAssertions badEnrollNoFileEval)).success;
  validEnrollAssertionsPass = (builtins.tryEval (enforceAssertions validEnrollEval)).success;
  enrollSvc = validEnrollEval.config.systemd.services.hpos-tpm-wallet-enroll-jonathan;

  pamServiceNamesIdentical =
    (builtins.attrNames validEval.config.security.pam.services)
    == (builtins.attrNames baselineEval.config.security.pam.services);

  pamTextUnchanged =
    svcName:
    (validEval.config.security.pam.services.${svcName}.text or "")
    == (baselineEval.config.security.pam.services.${svcName}.text or "");

  bootEscapeText = validEval.config.system.activationScripts.hposAuthBootEscape.text;

  hmStubOptions = {
    options = {
      home = {
        homeDirectory = lib.mkOption {
          type = lib.types.str;
          default = "/home/jonathan";
        };
        packages = lib.mkOption {
          type = lib.types.listOf lib.types.package;
          default = [ ];
        };
        activation = lib.mkOption {
          type = lib.types.attrsOf lib.types.anything;
          default = { };
        };
        sessionVariables = lib.mkOption {
          type = lib.types.attrsOf lib.types.str;
          default = { };
        };
      };
      xdg.configHome = lib.mkOption {
        type = lib.types.str;
        default = "/home/jonathan/.config";
      };
      systemd.user = {
        services = lib.mkOption {
          type = lib.types.attrsOf (lib.types.attrsOf lib.types.anything);
          default = { };
        };
        timers = lib.mkOption {
          type = lib.types.attrsOf (lib.types.attrsOf lib.types.anything);
          default = { };
        };
      };
    };
  };

  hmStandaloneEval = lib.evalModules {
    modules = [
      hmStubOptions
      { _module.args = { inherit pkgs; }; }
      self.homeManagerModules.default
      {
        programs.hpOsAuth.enable = true;
      }
    ];
  };

  hmWithPasslessEval = lib.evalModules {
    modules = [
      hmStubOptions
      {
        options.services.passless = {
          enable = lib.mkEnableOption "passless";
          environment = lib.mkOption {
            type = lib.types.attrsOf lib.types.str;
            default = { };
          };
        };
      }
      { _module.args = { inherit pkgs; }; }
      self.homeManagerModules.default
      {
        programs.hpOsAuth = {
          enable = true;
          m365Reauth.enable = true;
          chromeToPassSync = {
            enable = true;
            gitPush = true;
          };
          tpmWalletEnroll = {
            enable = true;
            passwordFile = "/run/user/1000/agenix/goran-kwallet-password";
          };
        };
        services.passless.enable = true;
      }
    ];
  };

  unlockSvc = hmStandaloneEval.config.systemd.user.services.hpos-tpm-wallet-unlock;
  hmCfg = hmWithPasslessEval.config;
  passlessSvc = hmCfg.systemd.user.services.passless;
  reauthSvc = hmCfg.systemd.user.services.m365-cdp-reauth;
  reauthTimer = hmCfg.systemd.user.timers.m365-cdp-reauth;
  syncSvc = hmCfg.systemd.user.services.hpos-chrome-pass-sync;
  syncTimer = hmCfg.systemd.user.timers.hpos-chrome-pass-sync;
  hmEnrollSvc = hmCfg.systemd.user.services.hpos-tpm-wallet-enroll;

  # 1. Valid NixOS module checks
  _ =
    assert validAssertionsPass;
    assert builtins.elem "tss" validEval.config.users.users.jonathan.extraGroups;
    assert builtins.elem "uhid" validEval.config.boot.kernelModules;
    assert validEval.config.security.tpm2.enable;
    assert builtins.elem pkgs.age validEval.config.environment.systemPackages;
    assert builtins.elem pkgs.mkpasswd validEval.config.environment.systemPackages;
    assert validEval.config.environment.sessionVariables.PASSLESS_ALLOWLIST_FILE == "/home/jonathan/.config/hpos-auth/allowlist.json";
    assert validEval.config.environment.sessionVariables.HPOS_PASS_DIR == "/home/jonathan/.local/share/passless/password-store";
    assert validEval.config.environment.sessionVariables.HPOS_PASS_GNUPGHOME == "/home/jonathan/.local/share/passless/gnupg";
    assert lib.hasInfix "pingone.com" validEval.config.environment.etc."hpos-auth/default-allowlist.json".text;
    assert validEval.config.environment.sessionVariables.HPOS_AUTH_TPM_HIERARCHY == "ESYS_TR_RH_OWNER";
    assert validEval.config.environment.sessionVariables.HPOS_AUTH_NO_PCR7 == "1";
    assert validEval.config.environment.sessionVariables.HPOS_AUTH_PRIMARY_STORE == "chrome-ksecretd";
    assert validEval.config.environment.sessionVariables.HPOS_AUTH_FALLBACK_STORE == "pass";
    assert pamServiceNamesIdentical;
    assert pamTextUnchanged "sshd";
    assert pamTextUnchanged "sddm";
    assert pamTextUnchanged "sudo";
    assert pamTextUnchanged "login";
    assert lib.hasInfix "nixos-zz-hpos-auth-escape.conf" bootEscapeText;
    assert lib.hasInfix "hpos.auth=off" bootEscapeText;
    assert lib.hasInfix "sort-key zz-hpos-auth-escape" bootEscapeText;
    assert lib.hasInfix "title NixOS (SAFE AUTH ESCAPE - TPM & Passkey Auto-Auth OFF)" bootEscapeText;

    # 2. PCR 7 prohibition & root user assertions
    assert badPcr7FailsTryEval;
    assert badRootFailsTryEval;

    # 3. Home Manager module checks (standalone + passless + m365Reauth + chromeToPassSync)
    assert builtins.elem pkg hmStandaloneEval.config.home.packages;
    assert builtins.length hmStandaloneEval.config.home.packages >= 2;
    assert hmStandaloneEval.config.home.sessionVariables.HPOS_AUTH_PRIMARY_STORE == "chrome-ksecretd";
    assert hmStandaloneEval.config.home.sessionVariables.HPOS_AUTH_FALLBACK_STORE == "pass";
    assert hmStandaloneEval.config.home.sessionVariables.HPOS_AUTH_TPM_DEVICE == "/dev/tpmrm0";
    assert hmStandaloneEval.config.home.sessionVariables.HPOS_AUTH_TPM_HIERARCHY == "ESYS_TR_RH_OWNER";
    assert hmStandaloneEval.config.home.sessionVariables.HPOS_AUTH_NO_PCR7 == "1";
    assert hmStandaloneEval.config.home.sessionVariables.PASSLESS_ALLOWLIST_FILE == "/home/jonathan/.config/hpos-auth/allowlist.json";
    assert hmStandaloneEval.config.home.sessionVariables.HPOS_PASS_DIR == "/home/jonathan/.local/share/passless/password-store";
    assert hmStandaloneEval.config.home.sessionVariables.HPOS_PASS_GNUPGHOME == "/home/jonathan/.local/share/passless/gnupg";
    assert hmStandaloneEval.config.home.sessionVariables.PASSWORD_STORE_DIR == "/home/jonathan/.local/share/passless/password-store";
    assert hmStandaloneEval.config.home.sessionVariables.PASSWORD_STORE_GPG_OPTS == "--homedir /home/jonathan/.local/share/passless/gnupg";
    assert !(hmStandaloneEval.config.home.sessionVariables ? GNUPGHOME);
    assert unlockSvc.Unit.ConditionKernelCommandLine == "!hpos.auth=off";
    assert unlockSvc.Unit.ConditionPathExists == [
      "!/var/lib/hpos-auth/DISABLED"
      "!%h/.config/hpos-auth/DISABLED"
    ];
    assert unlockSvc.Unit.Before == [ "passless.service" ];
    assert unlockSvc.Service.Type == "oneshot";
    assert unlockSvc.Service.RemainAfterExit == true;
    assert unlockSvc.Service.TimeoutStartSec == "8s";
    assert unlockSvc.Service.ExecStart == "-${pkg}/bin/hp-os-auth unlock-wallet";
    assert lib.hasInfix "hp-os-auth allowlist ensure-defaults" hmStandaloneEval.config.home.activation.seedHpOsAuthAllowlist.data;
    assert hmCfg.services.passless.environment.PASSLESS_ALLOWLIST_FILE == "/home/jonathan/.config/hpos-auth/allowlist.json";
    assert hmCfg.home.sessionVariables.PASSWORD_STORE_DIR == "/home/jonathan/.local/share/passless/password-store";
    assert hmCfg.home.sessionVariables.PASSWORD_STORE_GPG_OPTS == "--homedir /home/jonathan/.local/share/passless/gnupg";
    assert reauthSvc.Unit.ConditionKernelCommandLine == "!hpos.auth=off";
    assert reauthSvc.Unit.ConditionPathExists == [
      "!/var/lib/hpos-auth/DISABLED"
      "!%h/.config/hpos-auth/DISABLED"
    ];
    assert reauthSvc.Service.Type == "oneshot";
    assert reauthSvc.Service.TimeoutStartSec == "45s";
    assert lib.hasInfix "${pkg}/bin/hp-os-auth-m365-reauth" reauthSvc.Service.ExecStart;
    assert lib.hasInfix "--cdp-url" reauthSvc.Service.ExecStart;
    assert lib.hasInfix "http://127.0.0.1:9222" reauthSvc.Service.ExecStart;
    assert lib.hasInfix "jonathan.wilner@hp.com" reauthSvc.Service.ExecStart;
    assert reauthTimer.Timer.OnBootSec == "45s";
    assert reauthTimer.Timer.OnUnitActiveSec == "2m";
    assert reauthTimer.Timer.Persistent == true;
    assert reauthTimer.Install.WantedBy == [ "timers.target" ];
    assert syncSvc.Unit.After == [ "hpos-tpm-wallet-unlock.service" ];
    assert syncSvc.Unit.ConditionKernelCommandLine == "!hpos.auth=off";
    assert syncSvc.Unit.ConditionPathExists == [
      "!/var/lib/hpos-auth/DISABLED"
      "!%h/.config/hpos-auth/DISABLED"
    ];
    assert syncSvc.Service.Type == "oneshot";
    assert syncSvc.Service.TimeoutStartSec == "120s";
    assert builtins.elem "HPOS_PASS_DIR=/home/jonathan/.local/share/passless/password-store" syncSvc.Service.Environment;
    assert builtins.elem "HPOS_PASS_GNUPGHOME=/home/jonathan/.local/share/passless/gnupg" syncSvc.Service.Environment;
    assert syncSvc.Service.ExecStart == "-${pkg}/bin/hp-os-auth sync-pass --git-push";
    assert syncTimer.Timer.OnBootSec == "2m";
    assert syncTimer.Timer.OnUnitActiveSec == "30m";
    assert syncTimer.Timer.Persistent == true;
    assert syncTimer.Install.WantedBy == [ "timers.target" ];
    assert hmEnrollSvc.Unit.After == [ "agenix.service" ];
    assert hmEnrollSvc.Unit.Before == [ "hpos-tpm-wallet-unlock.service" "passless.service" ];
    assert lib.hasInfix "/run/user/1000/agenix/goran-kwallet-password" hmEnrollSvc.Service.ExecStart;
    assert !(passlessSvc ? Unit);
    assert builtins.elem "default.target" passlessSvc.Install.WantedBy;
    assert badEnrollNoFileFailsTryEval;
    assert validEnrollAssertionsPass;
    assert enrollSvc.serviceConfig.LoadCredential == "wallet-password:/run/agenix/slazenger-kwallet-password";
    assert enrollSvc.serviceConfig.User == "jonathan";
    assert (builtins.attrNames validEnrollEval.config.security.pam.services) == (builtins.attrNames baselineEval.config.security.pam.services);
    true;
  passCollisionEnv = pkgs.buildEnv {
    name = "hp-os-auth-pass-collision-test";
    paths = [ pkgs.pass ] ++ hmStandaloneEval.config.home.packages;
  };
in
pkgs.runCommand "hp-os-auth-module-eval-check"
  {
    bootEscapeRunner = pkgs.writeShellScript "test-boot-escape" bootEscapeText;
    inherit passCollisionEnv;
  }
  ''
    set -euo pipefail

    # Verify buildEnv with bare pkgs.pass + home.packages succeeds without passmenu collision
    test -x "${passCollisionEnv}/bin/pass"

    # Verify packaged binaries and desktop entry exist
    test -x "${pkg}/bin/hp-os-auth"
    test -x "${pkg}/bin/hp-os-auth-escape"
    test -x "${pkg}/bin/hp-os-auth-center"
    test -x "${pkg}/bin/hp-os-auth-tpm-enroll-guard"
    test -x "${pkg}/bin/hp-os-auth-m365-reauth"
    "${pkg}/bin/hp-os-auth-m365-reauth" --help >/dev/null
    test -f "${pkg}/share/applications/hp-os-auth-center.desktop"
    grep -Fq "Exec=hp-os-auth-center" "${pkg}/share/applications/hp-os-auth-center.desktop"

    # Verify OSS runtime tools (pass with pass-otp, mkpasswd, age, git, openssh) are wired into wrapper PATH
    grep -Fq "mkpasswd" "${pkg}/bin/hp-os-auth"
    grep -Fq "age" "${pkg}/bin/hp-os-auth"
    grep -Fq "openssh" "${pkg}/bin/hp-os-auth"
    grep -Fq "git" "${pkg}/bin/hp-os-auth"

    # Execute generated systemd-boot escape activation script against mock /boot entries
    export HPOS_BOOT_ENTRIES_DIR="$TMPDIR/boot/loader/entries"
    mkdir -p "$HPOS_BOOT_ENTRIES_DIR"
    cat > "$HPOS_BOOT_ENTRIES_DIR/nixos-generation-9.conf" <<'EOF'
    title NixOS
    version Generation 9
    linux /efi/nixos/old-bzImage.efi
    options init=/nix/store/old/init loglevel=4
    EOF
    cat > "$HPOS_BOOT_ENTRIES_DIR/nixos-generation-42.conf" <<'EOF'
    title NixOS
    version Generation 42
    sort-key nixos
    linux /efi/nixos/new-bzImage.efi
    initrd /efi/nixos/new-initrd.efi
    options init=/nix/store/new/init quiet splash
    EOF

    "$bootEscapeRunner"

    escape_conf="$HPOS_BOOT_ENTRIES_DIR/nixos-zz-hpos-auth-escape.conf"
    test -f "$escape_conf"
    grep -Fxq "title NixOS (SAFE AUTH ESCAPE - TPM & Passkey Auto-Auth OFF)" "$escape_conf"
    grep -Fxq "linux /efi/nixos/new-bzImage.efi" "$escape_conf"
    grep -Fxq "options init=/nix/store/new/init quiet splash hpos.auth=off" "$escape_conf"
    grep -Fxq "sort-key zz-hpos-auth-escape" "$escape_conf"
    test "$(grep -c '^sort-key ' "$escape_conf")" -eq 1

    # Running a second time is idempotent and never duplicates hpos.auth=off
    "$bootEscapeRunner"
    grep -Fxq "options init=/nix/store/new/init quiet splash hpos.auth=off" "$escape_conf"

    touch "$out"
  ''
