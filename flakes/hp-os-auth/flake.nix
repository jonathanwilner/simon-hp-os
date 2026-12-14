{
  description = "HP-OS Fleet Passkey Allowlist, Chrome/ksecretd -> pass Vault, TPM 2.0 Owner Wallet Auto-Unlock, and Safe Escape Valve";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";
  };

  outputs =
    { self, nixpkgs }:
    let
      systems = [
        "x86_64-linux"
        "aarch64-linux"
      ];
      forAllSystems = nixpkgs.lib.genAttrs systems;
      pkgsFor = system: import nixpkgs { inherit system; };
    in
    {
      packages = forAllSystems (
        system:
        let
          pkgs = pkgsFor system;
          pkg = pkgs.callPackage ./package.nix { };
        in
        {
          hp-os-auth = pkg;
          default = pkg;
        }
      );

      overlays.default = final: _prev: {
        hp-os-auth = final.callPackage ./package.nix { };
      };

      nixosModules.default = import ./nixos-module.nix { inherit self; };
      nixosModules.hpOsAuth = self.nixosModules.default;

      homeManagerModules.default = import ./hm-module.nix { inherit self; };
      homeManagerModules.hpOsAuth = self.homeManagerModules.default;

      checks = forAllSystems (
        system:
        let
          pkgs = pkgsFor system;
        in
        {
          moduleEval = import ./tests/module-eval-test.nix { inherit pkgs self; };
        }
      );
    };
}
