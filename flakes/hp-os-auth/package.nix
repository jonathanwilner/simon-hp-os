{
  lib,
  stdenvNoCC,
  makeWrapper,
  python3,
  openssl,
  libsecret,
  systemd,
  tpm2-tools,
  pass,
  gnupg,
  sqlite,
  xdg-utils,
  kdePackages,
  mkpasswd,
  age,
  git,
  openssh,
}:
let
  pyEnv =
    if python3 ? withPackages then
      python3.withPackages (ps: lib.optional (ps ? dbus-python) ps.dbus-python)
    else
      python3;
  passWithOtp =
    if pass ? withExtensions then
      pass.withExtensions (exts: [ exts.pass-otp ])
    else
      pass;

  runtimeInputs = [
    openssl
    libsecret
    systemd
    tpm2-tools
    passWithOtp
    gnupg
    sqlite
    xdg-utils
    kdePackages.kwallet
    mkpasswd
    age
    git
    openssh
  ];
  runtimePath = lib.makeBinPath runtimeInputs;
in
stdenvNoCC.mkDerivation {
  pname = "hp-os-auth";
  version = "0.1.0";
  src = builtins.path {
    path = ./src;
    name = "hp-os-auth-src";
  };

  nativeBuildInputs = [ makeWrapper ];

  dontBuild = true;

  installPhase = ''
    runHook preInstall

    mkdir -p "$out/lib/hp-os-auth" "$out/bin" "$out/share/applications"
    cp -r "$src"/. "$out/lib/hp-os-auth/"

    cat > "$out/bin/hp-os-auth" <<'EOF'
    #!@python3@
    import inspect
    import runpy
    import sys

    def _invoke(fn, argv):
        sig = inspect.signature(fn)
        req = [
            p for p in sig.parameters.values()
            if p.default is inspect.Parameter.empty
            and p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
        ]
        return fn(argv) if req else fn()

    def _entry():
        args = list(sys.argv[1:])
        sys.argv = ["hp-os-auth", *args]
        import hpos_auth.cli as cli
        if hasattr(cli, "main_auth"):
            rc = _invoke(cli.main_auth, args)
            sys.exit(rc if isinstance(rc, int) else 0)
        if hasattr(cli, "main"):
            if hasattr(cli, "build_parser"):
                try:
                    parser = cli.build_parser()
                    choices = set()
                    for action in getattr(parser, "_actions", []):
                        if isinstance(getattr(action, "choices", None), dict):
                            choices.update(action.choices.keys())
                    if "auth" in choices and (not args or args[0] not in choices):
                        args = ["auth", *args]
                        sys.argv = ["hp-os-auth", *args]
                except Exception:
                    pass
            rc = _invoke(cli.main, args)
            sys.exit(rc if isinstance(rc, int) else 0)
        runpy.run_module("hpos_auth.cli", run_name="__main__", alter_sys=True)

    if __name__ == "__main__":
        _entry()
    EOF

    cat > "$out/bin/hp-os-auth-escape" <<'EOF'
    #!@python3@
    import inspect
    import runpy
    import sys

    def _invoke(fn, argv):
        sig = inspect.signature(fn)
        req = [
            p for p in sig.parameters.values()
            if p.default is inspect.Parameter.empty
            and p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
        ]
        return fn(argv) if req else fn()

    def _entry():
        args = list(sys.argv[1:])
        sys.argv = ["hp-os-auth-escape", *args]
        import hpos_auth.cli as cli
        if hasattr(cli, "main_escape"):
            rc = _invoke(cli.main_escape, args)
            sys.exit(rc if isinstance(rc, int) else 0)
        escape_args = args if (args and args[0] == "escape") else ["escape", *args]
        sys.argv = ["hp-os-auth-escape", *escape_args]
        if hasattr(cli, "main"):
            rc = _invoke(cli.main, escape_args)
            sys.exit(rc if isinstance(rc, int) else 0)
        runpy.run_module("hpos_auth.cli", run_name="__main__", alter_sys=True)

    if __name__ == "__main__":
        _entry()
    EOF

    cat > "$out/bin/hp-os-auth-center" <<'EOF'
    #!@python3@
    import inspect
    import runpy
    import sys

    def _invoke(fn, argv):
        sig = inspect.signature(fn)
        req = [
            p for p in sig.parameters.values()
            if p.default is inspect.Parameter.empty
            and p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
        ]
        return fn(argv) if req else fn()

    def _entry():
        args = list(sys.argv[1:])
        sys.argv = ["hp-os-auth-center", *args]
        import hpos_auth_gui.launcher as launcher
        if hasattr(launcher, "main"):
            rc = _invoke(launcher.main, args)
            sys.exit(rc if isinstance(rc, int) else 0)
        runpy.run_module("hpos_auth_gui.launcher", run_name="__main__", alter_sys=True)

    if __name__ == "__main__":
        _entry()
    EOF

    cat > "$out/bin/hp-os-auth-tpm-enroll-guard" <<'EOF'
    #!@python3@
    import sys

    if __name__ == "__main__":
        import hpos_auth.tpm_enroll_guard as mod
        sys.exit(mod.main())
    EOF

    cat > "$out/bin/hp-os-auth-m365-reauth" <<'EOF'
    #!@python3@
    import sys

    if __name__ == "__main__":
        import hpos_auth.m365_cdp_reauth as mod
        sys.exit(mod.main())
    EOF

    for bin_name in hp-os-auth hp-os-auth-escape hp-os-auth-center hp-os-auth-tpm-enroll-guard hp-os-auth-m365-reauth; do
      substituteInPlace "$out/bin/$bin_name" \
        --replace-fail "@python3@" "${pyEnv}/bin/python3"
      chmod 0755 "$out/bin/$bin_name"
      wrapProgram "$out/bin/$bin_name" \
        --prefix PYTHONPATH : "$out/lib/hp-os-auth" \
        --prefix PATH : "${runtimePath}"
    done

    cat > "$out/share/applications/hp-os-auth-center.desktop" <<'EOF'
    [Desktop Entry]
    Type=Application
    Name=HP-OS Passkeys & Vault
    GenericName=Passkey Allowlist & TPM Wallet Center
    Comment=Manage unattended passkey domains (HP, Microsoft, Google), TPM 2.0 KWallet auto-open, and Escape Valve
    Exec=hp-os-auth-center
    Icon=security-high
    Terminal=false
    Categories=Settings;Security;System;
    Keywords=Passkey;FIDO2;TPM;Password;KWallet;Passless;HP-OS;
    EOF

    runHook postInstall
  '';

  meta = {
    description = "HP-OS unattended passkey allowlist, Chrome/ksecretd -> pass vault, TPM 2.0 Owner wallet unlock, M365 CDP reauth, and Escape Valve";
    mainProgram = "hp-os-auth";
    platforms = [
      "x86_64-linux"
      "aarch64-linux"
    ];
  };
}
