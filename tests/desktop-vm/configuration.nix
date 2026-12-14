{ hp-os, home-manager, owly, hp-os-auth, passless, dank-material-shell, ... }:
{ config, lib, pkgs, modulesPath, ... }:
let
  shell = hp-os.packages.x86_64-linux.default;
  passlessPkg = passless.packages.x86_64-linux.default;
  dmsGo = dank-material-shell.inputs.nixpkgs.legacyPackages.${pkgs.stdenv.hostPlatform.system}.go_1_27;
  pkgsForDms =
    if pkgs.lib.versionAtLeast pkgs.go_1_27.version "1.27.3"
    then pkgs
    else pkgs.extend (_: _: { go_1_27 = dmsGo; });
  dmsPackage = (dank-material-shell.lib.mkDmsShell pkgsForDms).overrideAttrs (old: {
    postFixup = (old.postFixup or "") + ''
      ${pkgs.python3}/bin/python3 ${../../fleet/dms-audio-controls/patch.py} "$out/share/quickshell/dms"
    '';
  });
  seedTesterPassless = pkgs.writeShellScript "seed-tester-passless" ''
    set -euo pipefail
    export GNUPGHOME="/home/tester/.local/share/passless/gnupg"
    export PASSWORD_STORE_DIR="/home/tester/.local/share/passless/password-store"
    mkdir -p -m 0700 "$GNUPGHOME" "$PASSWORD_STORE_DIR"
    if [ ! -r "$PASSWORD_STORE_DIR/.gpg-id" ]; then
      fpr="$(${pkgs.gnupg}/bin/gpg --list-secret-keys --with-colons 2>/dev/null | ${pkgs.gawk}/bin/awk -F: '$1 == "fpr" { print $10; exit }')"
      if [ -z "$fpr" ]; then
        ${pkgs.gnupg}/bin/gpg --batch --pinentry-mode loopback --passphrase "" \
          --quick-generate-key "HP-OS VM Tester <tester@hp-os-test.local>" ed25519 cert,sign never
        fpr="$(${pkgs.gnupg}/bin/gpg --list-secret-keys --with-colons | ${pkgs.gawk}/bin/awk -F: '$1 == "fpr" { print $10; exit }')"
        ${pkgs.gnupg}/bin/gpg --batch --pinentry-mode loopback --passphrase "" \
          --quick-add-key "$fpr" cv25519 encr never
      fi
      ${pkgs.pass}/bin/pass init "$fpr"
      mkdir -p -m 0700 "$PASSWORD_STORE_DIR/fido2"
    fi
  '';
in {
  imports = [
    (modulesPath + "/virtualisation/qemu-vm.nix")
    hp-os.nixosModules.default
    hp-os-auth.nixosModules.default
    passless.nixosModules.default
    home-manager.nixosModules.home-manager
  ];
  networking.hostName = "hp-os-test";
  system.stateVersion = "26.05";
  nixpkgs.config.allowUnfree = true;
  programs.hp-os = { enable = true; enableBluetooth = false; };
  services.hpOsAuth = {
    enable = true;
    user = "tester";
  };
  services.passless = {
    enable = true;
    package = passlessPkg;
    users = [ "tester" ];
  };
  hardware.graphics.enable = true;
  services.greetd = {
    enable = true;
    settings.default_session = {
      user = "tester";
      command = "${shell}/bin/hp-os session";
    };
  };
  users.users.tester = { isNormalUser = true; extraGroups = [ "wheel" "video" "render" ]; };
  security.sudo.wheelNeedsPassword = false;
  services.openssh = {
    enable = true;
    settings = {
      PasswordAuthentication = false;
      KbdInteractiveAuthentication = false;
      StrictModes = false;
      AuthorizedKeysFile = "/run/hpos-test-share/id_ed25519.pub";
    };
  };
  environment.systemPackages = [ pkgs.grim pkgs.jq pkgs.foot pkgs.curl pkgs.chromium dmsPackage ];
  home-manager.useGlobalPkgs = true;
  home-manager.useUserPackages = true;
  home-manager.extraSpecialArgs.owlySource = owly;
  home-manager.users.tester = { lib, ... }: {
    imports = [
      hp-os.homeManagerModules.default
      hp-os-auth.homeManagerModules.default
      passless.homeManagerModules.default
      ../../fleet/owly/home.nix
      ../../fleet/printing/home.nix
      ../../fleet/relay/home.nix
    ];
    options.programs.hp-os-fleet.enable = lib.mkOption { type = lib.types.bool; default = true; };
    config = {
      home.username = "tester";
      home.homeDirectory = "/home/tester";
      home.stateVersion = "26.05";
      programs.hp-os.enable = true;
      programs.hpOsAuth.enable = true;
      services.passless = {
        enable = true;
        package = passlessPkg;
        usbIdentity = "yubikey-fido";
        fidoProfile = "yubikey-5-nfc";
        gnupgHome = "/home/tester/.local/share/passless/gnupg";
        settings.pass.store_path = "/home/tester/.local/share/passless/password-store";
      };
      systemd.user.services.seed-tester-passless = {
        Unit = {
          Description = "Seed passwordless test Ed25519 GPG key and Passless store for VM verification";
          Before = [ "passless.service" ];
        };
        Service = {
          Type = "oneshot";
          RemainAfterExit = true;
          ExecStart = "${seedTesterPassless}";
        };
        Install = {
          WantedBy = [ "default.target" "graphical-session.target" ];
        };
      };
    };
  };
  virtualisation = {
    memorySize = 6144;
    cores = 4;
    diskSize = 12000;
    graphics = true;
    resolution = { x = 1280; y = 800; };
    forwardPorts = [{ from = "host"; host.address = "127.0.0.1"; host.port = 22291; guest.port = 22; }];
    sharedDirectories.hpos-test-share = {
      source = "$HPOS_VM_STATE";
      target = "/run/hpos-test-share";
      writable = true;
    };
    qemu.options = [ "-device virtio-vga-gl" "-vga none" "-display egl-headless,rendernode=/dev/dri/renderD128" "-vnc 127.0.0.1:91" "-qmp unix:$HPOS_VM_STATE/qmp.sock,server=on,wait=off" ];
  };
}
