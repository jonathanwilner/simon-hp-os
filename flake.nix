{
  description = "Simon HP-OS desktop for Ubuntu 26.04 ARM64";
  inputs = {
    debug-tools.url = "github:jonathanwilner/simon-hp-os/5f7cc2aeeefbf921368ef4edec666cde064c4761?dir=flakes/debug-tools";
    owly = { url = "github:t4t5/owly/6f2e8ea99aed0687558d78a1dd49154ab3a5fa76"; inputs.nixpkgs.follows = "nixpkgs"; };
    nixpkgs.url = "github:NixOS/nixpkgs/nixpkgs-unstable";
    home-manager = { url = "github:nix-community/home-manager"; inputs.nixpkgs.follows = "nixpkgs"; };
    hp-os.url = "path:./vendor/HP-OSShell";
    codex-fleet = { url = "path:./vendor/codex-fleet"; inputs.nixpkgs.follows = "nixpkgs"; };
    ghostty-upstream.url = "github:ghostty-org/ghostty/ce787fc18a7782e81585beb63f0d905ccaf69284";
    dank-material-shell = { url = "github:duxlabs-dev/dux-shell"; inputs.nixpkgs.follows = "debug-tools/nixpkgs"; };
    dms-plugin-registry = { url = "github:AvengeMedia/dms-plugin-registry"; inputs.nixpkgs.follows = "nixpkgs"; };
    xwayland-satellite = { url = "github:Supreeeme/xwayland-satellite/8d135d3b2854b30fd01ea6cd6c27e523dd50a839"; inputs.nixpkgs.follows = "nixpkgs"; };
    hp-os-auth = { url = "path:./flakes/hp-os-auth"; inputs.nixpkgs.follows = "nixpkgs"; };
    passless = { url = "github:jonathanwilner/passless/064ce11928935da675d4b9e0130c097350af5686"; };
  };
  outputs = { self, debug-tools, owly, nixpkgs, home-manager, hp-os, codex-fleet, ghostty-upstream, dank-material-shell, dms-plugin-registry, xwayland-satellite, hp-os-auth, passless, ... }:
    let
      system = "aarch64-linux";
      ghosttyCpuPresentation = ghostty-upstream.packages.${system}.default.overrideAttrs (old: {
        patches = (old.patches or [ ]) ++ [ ./goran/desktop/ghostty-n1x-cpu-presentation.patch ];
      });
      pkgs = import nixpkgs {
        inherit system;
        config = { allowUnfree = true; nvidia.acceptLicense = true; };
        overlays = [
          (final: prev: { cloudflared = final.callPackage ./pkgs/cloudflared-release.nix { }; })
          codex-fleet.overlays.default
          (import ./goran/desktop/ghostty-overlay.nix { ghosttyPackage = ghosttyCpuPresentation; })
          (import ./goran/desktop/niri-hdr-overlay.nix)
        ];
      };
    in {
      checks = nixpkgs.lib.foldl' nixpkgs.lib.recursiveUpdate { } [
        (import ./tests/omdrop/fleet-checks.nix {
          inherit nixpkgs home-manager owly;
          standaloneGui = system: self.packages.${system}.omdrop-gui;
        })
        (import ./tests/agents-eval.nix { inherit nixpkgs home-manager; })
        {
          x86_64-linux.hpOsAuthModuleEval = hp-os-auth.checks.x86_64-linux.moduleEval;
          aarch64-linux.hpOsAuthModuleEval = hp-os-auth.checks.aarch64-linux.moduleEval;
        }
      ];
      apps.x86_64-linux.update-chrome-channels = let
        p = nixpkgs.legacyPackages.x86_64-linux;
        updater = p.writeShellApplication {
          name = "update-chrome-channels";
          runtimeInputs = [ p.python3 ];
          text = ''exec python3 ${./fleet/chrome-channels/update.py} --output "$PWD/fleet/chrome-channels/sources.json" "$@"'';
        };
      in { type = "app"; program = "${updater}/bin/update-chrome-channels"; };
      apps.aarch64-linux.update-chrome-channels = let
        p = nixpkgs.legacyPackages.aarch64-linux;
        updater = p.writeShellApplication {
          name = "update-chrome-channels";
          runtimeInputs = [ p.python3 ];
          text = ''exec python3 ${./fleet/chrome-channels/update.py} --output "$PWD/fleet/chrome-channels/sources.json" "$@"'';
        };
      in { type = "app"; program = "${updater}/bin/update-chrome-channels"; };
      lib.dmsAudioControlsPatch = ./fleet/dms-audio-controls/patch.py;
      lib.ubuntuN1xSpecialArgs = {
        owlySource = owly;
        inherit hp-os dank-material-shell dms-plugin-registry xwayland-satellite;
        n1xPersonalServices = false;
      };
      overlays.ghostty = final: prev: let
        baseGhostty = ghostty-upstream.packages.${prev.stdenv.hostPlatform.system}.default.overrideAttrs (old: {
          patches = (old.patches or [ ]) ++ nixpkgs.lib.optionals prev.stdenv.hostPlatform.isAarch64 [
            ./goran/desktop/ghostty-n1x-cpu-presentation.patch
          ];
          preFixup = (old.preFixup or "") + ''
            gappsWrapperArgs+=(--set GDK_BACKEND wayland)
          '';
        });
      in {
        # Disable GTK D-Bus single-instance handoff so Ghostty always opens on the
        # active compositor's WAYLAND_DISPLAY instead of an earlier/remote session.
        ghostty = prev.symlinkJoin {
          name = "${baseGhostty.pname or "ghostty"}-${baseGhostty.version or "1.4.0"}";
          paths = [ baseGhostty ];
          nativeBuildInputs = [ prev.makeWrapper ];
          postBuild = ''
            rm -f "$out/share/dbus-1/services/com.mitchellh.ghostty.service" \
                  "$out/share/systemd/user/app-com.mitchellh.ghostty.service"
            wrapProgram "$out/bin/ghostty" \
              --add-flags "--gtk-single-instance=false"
            desktop="$out/share/applications/com.mitchellh.ghostty.desktop"
            if [ -L "$desktop" ] || [ -f "$desktop" ]; then
              cp --remove-destination "$(readlink -f "$desktop")" "$desktop"
              chmod u+w "$desktop"
              substituteInPlace "$desktop" \
                --replace-quiet "${baseGhostty}/bin/ghostty" "$out/bin/ghostty" \
                --replace-quiet "--gtk-single-instance=true" "--gtk-single-instance=false" \
                --replace-quiet "DBusActivatable=true" "DBusActivatable=false"
            fi
          '';
          inherit (baseGhostty) pname version meta;
        };
      };
      packages.x86_64-linux.dms-plugin-tailscale = nixpkgs.legacyPackages.x86_64-linux.fetchFromGitHub {
        owner = "cglavin50";
        repo = "dms-tailscale";
        rev = "f035c3a0923e5872f912fc9bd4cc0c7f161fbe2a";
        hash = "sha256-cXuljANI8aO5cb7xwIs/ttucJD/y9s9PXuUw7LS+BGI=";
      };
      packages.aarch64-linux.dms-plugin-tailscale = nixpkgs.legacyPackages.aarch64-linux.fetchFromGitHub {
        owner = "cglavin50";
        repo = "dms-tailscale";
        rev = "f035c3a0923e5872f912fc9bd4cc0c7f161fbe2a";
        hash = "sha256-cXuljANI8aO5cb7xwIs/ttucJD/y9s9PXuUw7LS+BGI=";
      };
      packages.x86_64-linux.hp-os-ubuntu-branding = nixpkgs.legacyPackages.x86_64-linux.callPackage ./fleet/ubuntu-branding/package.nix {};
      packages.aarch64-linux.hp-os-ubuntu-branding = nixpkgs.legacyPackages.aarch64-linux.callPackage ./fleet/ubuntu-branding/package.nix {};
      packages.x86_64-linux.opensky = nixpkgs.legacyPackages.x86_64-linux.callPackage ./fleet/opensky/package.nix {};
      packages.aarch64-linux.opensky = nixpkgs.legacyPackages.aarch64-linux.callPackage ./fleet/opensky/package.nix {};
      packages.x86_64-linux.fleet-mosh = nixpkgs.legacyPackages.x86_64-linux.callPackage ./fleet/mosh/package.nix {};
      packages.aarch64-linux.fleet-mosh = nixpkgs.legacyPackages.aarch64-linux.callPackage ./fleet/mosh/package.nix {};
      packages.x86_64-linux.fleet-release-tools = nixpkgs.legacyPackages.x86_64-linux.callPackage ./fleet/release/package.nix {};
      packages.aarch64-linux.fleet-release-tools = nixpkgs.legacyPackages.aarch64-linux.callPackage ./fleet/release/package.nix {};
      packages.x86_64-linux.ghostty = (self.overlays.ghostty null nixpkgs.legacyPackages.x86_64-linux).ghostty;
      packages.aarch64-linux.ghostty = (self.overlays.ghostty null nixpkgs.legacyPackages.aarch64-linux).ghostty;
      overlays.codex = codex-fleet.overlays.default;
      overlays.bluebubbles = final: prev: {
        bluebubbles = final.callPackage ./fleet/pkgs/bluebubbles-fixed.nix {
          baseBluebubbles = prev.bluebubbles;
        };
        hp-os-amd-gfx-zink = final.callPackage ./fleet/pkgs/amd-gfx-zink.nix { };
      };
      overlays.chromeChannels = import ./fleet/chrome-channels/overlay.nix;
      overlays.chromeChannelsSilentDebugger = import ./fleet/chrome-channels/overlay-with-args.nix {
        extraCommandLineArgs = "--silent-debugger-extension-api";
      };
      packages.x86_64-linux.codex = codex-fleet.packages.x86_64-linux.codex-cli;
      packages.aarch64-linux.codex = codex-fleet.packages.aarch64-linux.codex-cli;
      packages.x86_64-linux.hp-os-auth = hp-os-auth.packages.x86_64-linux.default;
      packages.aarch64-linux.hp-os-auth = hp-os-auth.packages.aarch64-linux.default;
      packages.x86_64-linux.hp-os-auth-install-ubuntu-system = nixpkgs.legacyPackages.x86_64-linux.callPackage ./fleet/hp-os-auth/ubuntu-system.nix {};
      packages.aarch64-linux.hp-os-auth-install-ubuntu-system = pkgs.callPackage ./fleet/hp-os-auth/ubuntu-system.nix {};
      packages.x86_64-linux.passless = passless.packages.x86_64-linux.default;
      packages.aarch64-linux.passless = passless.packages.aarch64-linux.default;
      nixosModules.branding = import ./fleet/ubuntu-branding/nixos.nix;
      nixosModules.hpOsAuth = hp-os-auth.nixosModules.default;
      nixosModules.passless = { pkgs, lib, ... }: {
        imports = [ passless.nixosModules.default ];
        services.passless.package = lib.mkDefault passless.packages.${pkgs.stdenv.hostPlatform.system}.default;
      };
      homeModules.hpOsAuth = hp-os-auth.homeManagerModules.default;
      homeModules.passless = { pkgs, lib, ... }: {
        imports = [ passless.homeManagerModules.default ];
        services.passless.package = lib.mkDefault passless.packages.${pkgs.stdenv.hostPlatform.system}.default;
      };
      homeModules.microsoft365 = ./fleet/microsoft365/home.nix;
      homeModules.chromeChannels = ./fleet/chrome-channels/home.nix;
      nixosConfigurations.hp-os-test = nixpkgs.lib.nixosSystem {
        system = "x86_64-linux";
        modules = [
          self.nixosModules.branding
          { programs.hp-os-branding.enable = true; }
          (import ./tests/desktop-vm/configuration.nix {
            inherit hp-os home-manager owly hp-os-auth passless dank-material-shell;
          })
        ];
      };
      homeModules.debugTools = debug-tools.homeModules.default;
      homeModules.fleetApps = { pkgs, lib, ... }: {
        imports = [ ./fleet/home.nix self.homeModules.debugTools ];
        _module.args.owlySource = owly;
        programs.hp-os-fleet.release.revision = self.rev or "unknown";
        programs.hp-os-fleet.ghostty.package = lib.mkDefault self.packages.${pkgs.stdenv.hostPlatform.system}.ghostty;
      };
      homeModules.ubuntuSnapdragon = { pkgs, ... }: {
        imports = [ self.homeModules.fleetApps dank-material-shell.homeModules.dank-material-shell ./fleet/ubuntu-snapdragon/home.nix ];
        _module.args.snapdragonHpOs = import ./fleet/hp-os-controls/package.nix {
          hpOs = hp-os.packages.${pkgs.stdenv.hostPlatform.system}.default;
        };
        _module.args.snapdragonHpOsFonts = pkgs.callPackage (hp-os + "/packaging/fonts") { };
        _module.args.snapdragonDms = let
          dmsGo = dank-material-shell.inputs.nixpkgs.legacyPackages.${pkgs.stdenv.hostPlatform.system}.go_1_27;
          pkgsForDms = if pkgs.lib.versionAtLeast pkgs.go_1_27.version "1.27.3" then pkgs else pkgs.extend (_: _: { go_1_27 = dmsGo; });
        in (dank-material-shell.lib.mkDmsShell pkgsForDms).overrideAttrs (old: {
          postFixup = (old.postFixup or "") + ''
            ${pkgs.python3}/bin/python3 ${self.lib.dmsAudioControlsPatch} "$out/share/quickshell/dms"
          '';
        });
        programs.hp-os-snapdragon.enable = true;
        programs.fleet-debug-tools.enable = true;
        # Goran's N1X CPU presentation workaround is specific to its NVIDIA GPU.
        programs.hp-os-fleet.ghostty.package = ghostty-upstream.packages.${pkgs.stdenv.hostPlatform.system}.default;
      };
      packages.aarch64-linux.hp-os-steam-arm64 = import ./fleet/steam/package.nix { inherit pkgs; };
      homeManagerModules.default = self.homeModules.fleetApps;
      packages.x86_64-linux.google-chrome = let p = import nixpkgs { system = "x86_64-linux"; config.allowUnfree = true; overlays = [ (import ./fleet/chrome-channels/overlay.nix) ]; }; in p.google-chrome;
      packages.x86_64-linux.google-chrome-stable = let p = import nixpkgs { system = "x86_64-linux"; config.allowUnfree = true; overlays = [ (import ./fleet/chrome-channels/overlay.nix) ]; }; in p.google-chrome-stable;
      packages.x86_64-linux.google-chrome-beta = let p = import nixpkgs { system = "x86_64-linux"; config.allowUnfree = true; overlays = [ (import ./fleet/chrome-channels/overlay.nix) ]; }; in p.google-chrome-beta;
      packages.x86_64-linux.google-chrome-dev = let p = import nixpkgs { system = "x86_64-linux"; config.allowUnfree = true; overlays = [ (import ./fleet/chrome-channels/overlay.nix) ]; }; in p.google-chrome-dev;
      packages.x86_64-linux.google-chrome-canary = let p = import nixpkgs { system = "x86_64-linux"; config.allowUnfree = true; overlays = [ (import ./fleet/chrome-channels/overlay.nix) ]; }; in p.google-chrome-canary;
      packages.aarch64-linux.google-chrome = let p = import nixpkgs { system = "aarch64-linux"; config.allowUnfree = true; overlays = [ (import ./fleet/chrome-channels/overlay.nix) ]; }; in p.google-chrome;
      packages.aarch64-linux.google-chrome-stable = let p = import nixpkgs { system = "aarch64-linux"; config.allowUnfree = true; overlays = [ (import ./fleet/chrome-channels/overlay.nix) ]; }; in p.google-chrome-stable;
      packages.aarch64-linux.google-chrome-beta = let p = import nixpkgs { system = "aarch64-linux"; config.allowUnfree = true; overlays = [ (import ./fleet/chrome-channels/overlay.nix) ]; }; in p.google-chrome-beta;
      packages.aarch64-linux.google-chrome-dev = let p = import nixpkgs { system = "aarch64-linux"; config.allowUnfree = true; overlays = [ (import ./fleet/chrome-channels/overlay.nix) ]; }; in p.google-chrome-dev;
      packages.aarch64-linux.google-chrome-canary = let p = import nixpkgs { system = "aarch64-linux"; config.allowUnfree = true; overlays = [ (import ./fleet/chrome-channels/overlay.nix) ]; }; in p.google-chrome-canary;
      packages.x86_64-linux.hp-os-aware-radio = nixpkgs.legacyPackages.x86_64-linux.callPackage ./fleet/printing/radio.nix {};
      packages.aarch64-linux.hp-os-aware-radio = pkgs.callPackage ./fleet/printing/radio.nix {};
      packages.x86_64-linux.hp-os-aware-install-system = nixpkgs.legacyPackages.x86_64-linux.callPackage ./fleet/printing/ubuntu-system.nix {};
      packages.aarch64-linux.hp-os-aware-install-system = pkgs.callPackage ./fleet/printing/ubuntu-system.nix {};
      nixosModules.desktop = import ./fleet/desktop/nixos.nix;
      nixosModules.aware-printing = import ./fleet/printing/nixos.nix;
      packages.x86_64-linux.hp-os-aware-print-gui = nixpkgs.legacyPackages.x86_64-linux.callPackage ./fleet/printing/gui-package.nix {
        client = nixpkgs.legacyPackages.x86_64-linux.callPackage ./fleet/printing/package.nix {};
      };
      packages.aarch64-linux.hp-os-aware-print-gui = pkgs.callPackage ./fleet/printing/gui-package.nix {
        client = pkgs.callPackage ./fleet/printing/package.nix {};
      };
      packages.x86_64-linux.hp-os-aware-print = nixpkgs.legacyPackages.x86_64-linux.callPackage ./fleet/printing/package.nix {};
      packages.aarch64-linux.hp-os-aware-print = pkgs.callPackage ./fleet/printing/package.nix {};
      packages.x86_64-linux.hp-os-aware-supplicant = nixpkgs.legacyPackages.x86_64-linux.callPackage ./fleet/printing/supplicant.nix {};
      packages.aarch64-linux.hp-os-aware-supplicant = pkgs.callPackage ./fleet/printing/supplicant.nix {};
      nixosModules.owly = { config, lib, pkgs, ... }: {
        options.services.omdrop.authorizedUsers = lib.mkOption {
          type = lib.types.listOf lib.types.str;
          default = [];
          description = "Users allowed to operate the OM Drop radio from desktop and background services without authentication.";
        };
        config = {
          security.polkit.extraConfig = import ./fleet/owly/radio-policy.nix;
          users.groups.omdrop = {};
          users.users = lib.genAttrs config.services.omdrop.authorizedUsers (_: { extraGroups = [ "omdrop" ]; });
          services.owly.enable = lib.mkDefault true;
          environment.systemPackages = [ (pkgs.callPackage ./fleet/owly/omdrop-package.nix { owlySource = owly; }) ];
        };
        imports = [ owly.nixosModules.default ];
      };
      packages.x86_64-linux.omdrop = nixpkgs.legacyPackages.x86_64-linux.callPackage ./fleet/owly/omdrop-package.nix { owlySource = owly; };
      packages.aarch64-linux.omdrop = pkgs.callPackage ./fleet/owly/omdrop-package.nix { owlySource = owly; };
      packages.x86_64-linux.owly = nixpkgs.legacyPackages.x86_64-linux.callPackage "${owly}/nix/package.nix" {};
      packages.aarch64-linux.owly = pkgs.callPackage "${owly}/nix/package.nix" {};
      packages.x86_64-linux.omdrop-gui = let p = nixpkgs.legacyPackages.x86_64-linux; in p.callPackage ./fleet/owly/gui-package.nix { controller = p.callPackage ./fleet/owly/controller-package.nix { allowSteering = true; owly = p.callPackage "${owly}/nix/package.nix" {}; omdrop = p.callPackage ./fleet/owly/omdrop-package.nix { owlySource = owly; }; }; omdrop = p.callPackage ./fleet/owly/omdrop-package.nix { owlySource = owly; }; owly = p.callPackage "${owly}/nix/package.nix" {}; };
      packages.x86_64-linux.omdrop-identity = let p = nixpkgs.legacyPackages.x86_64-linux; in p.callPackage ./fleet/owly/identity/package.nix { omdrop = self.packages.x86_64-linux.omdrop; };
      packages.aarch64-linux.omdrop-gui = pkgs.callPackage ./fleet/owly/gui-package.nix { controller = pkgs.callPackage ./fleet/owly/controller-package.nix { allowSteering = true; owly = pkgs.callPackage "${owly}/nix/package.nix" {}; omdrop = pkgs.callPackage ./fleet/owly/omdrop-package.nix { owlySource = owly; }; }; omdrop = pkgs.callPackage ./fleet/owly/omdrop-package.nix { owlySource = owly; }; owly = pkgs.callPackage "${owly}/nix/package.nix" {}; };
      packages.aarch64-linux.omdrop-identity = pkgs.callPackage ./fleet/owly/identity/package.nix { omdrop = self.packages.aarch64-linux.omdrop; };
      packages.x86_64-linux.owly-ubuntu-system = nixpkgs.legacyPackages.x86_64-linux.callPackage ./fleet/owly/ubuntu-system.nix { owlySource = owly; owly = nixpkgs.legacyPackages.x86_64-linux.callPackage "${owly}/nix/package.nix" {}; };
      packages.aarch64-linux.owly-ubuntu-system = pkgs.callPackage ./fleet/owly/ubuntu-system.nix { owlySource = owly; owly = pkgs.callPackage "${owly}/nix/package.nix" {}; };
      packages.x86_64-linux.upscayl = let p = import nixpkgs { system = "x86_64-linux"; config.allowUnfree = true; }; in p.callPackage ./goran/desktop/upscayl/package.nix {};
      packages.aarch64-linux.upscayl = pkgs.callPackage ./goran/desktop/upscayl/package.nix {};
      packages.x86_64-linux.hp-os-media-key = let p = import nixpkgs { system = "x86_64-linux"; }; in p.callPackage ./fleet/media-key-package.nix {};
      packages.aarch64-linux.hp-os-media-key = pkgs.callPackage ./fleet/media-key-package.nix {};
      packages.aarch64-linux.foundation-sunshine = import ./goran/remote-access/pkgs/foundation-sunshine.nix { inherit pkgs; };
      homeModules.ubuntuN1x = { pkgs, lib, ... }: {
        imports = [
          self.homeModules.fleetApps
          {
            programs.fleet-debug-tools.enable = lib.mkDefault true;
          }
          ./goran/installer/simon-home.nix
          ./goran/remote-access/simon.nix
          ./goran/installer/simon-apps.nix
          ./goran/installer/simon-update.nix
          ./fleet/ubuntu-n1x/home.nix
          ./goran/desktop/cosmic-niri.nix
          ./goran/desktop/hp-os.nix
          ./goran/desktop/search-iq.nix
          ./goran/desktop/niri.nix
          ./goran/desktop/launchers.nix
          ./goran/desktop/dms.nix
          ./goran/desktop/power.nix
          ./goran/desktop/hp-os-theme.nix
          ./goran/desktop/apps.nix
          ./goran/headphones/home.nix
        ];
      };
      homeConfigurations.simon-daytona = home-manager.lib.homeManagerConfiguration {
        inherit pkgs;
        extraSpecialArgs = self.lib.ubuntuN1xSpecialArgs;
        modules = [
          self.homeModules.ubuntuN1x
        ];
      };
      homeConfigurations.simon-daytona-615 = home-manager.lib.homeManagerConfiguration {
        inherit pkgs;
        extraSpecialArgs = self.lib.ubuntuN1xSpecialArgs;
        modules = [
          self.homeModules.ubuntuN1x
          {
            targets.genericLinux.gpu.nvidia = {
              version = "615.78.08";
              sha256 = "sha256-UHYBE1AYHoGgMfD9AS/jX+S+N8eCDWUft6qolK9Eejc=";
            };
          }
        ];
      };
    };
}
