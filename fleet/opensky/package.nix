{ lib, stdenvNoCC, fetchurl, asar, electron, nodejs, makeWrapper
, makeDesktopItem, copyDesktopItems, grim, wl-clipboard, wlrctl, wtype, xdotool, xdg-utils
}:
stdenvNoCC.mkDerivation (finalAttrs: {
  pname = "opensky";
  version = "0.9.1";

  # The release's ASAR contains JavaScript, assets, WASM and a Python script.
  # Discard the bundled x64 Electron and launch with the host's native runtime.
  src = fetchurl {
    url = "https://github.com/saadkamal/opensky/releases/download/v${finalAttrs.version}/Opensky-${finalAttrs.version}-linux-x64.tar.gz";
    hash = "sha256-pjziV2k/WbCFbiLIO/cEY5Ti1qVkSNhJDmTxmIPhbio=";
  };
  nativeBuildInputs = [ asar makeWrapper copyDesktopItems ];

  postUnpack = ''
    asar extract "$sourceRoot/resources/app.asar" application
    cp "$sourceRoot/resources/assets/icon.png" application/assets/
    cp "$sourceRoot/resources/LICENSE" application/LICENSE
    sourceRoot=application
  '';

  postPatch = ''
    substituteInPlace app/codex.js --replace-fail '"--stdio",' '"--listen", "stdio://",'
  '';

  desktopItems = [ (makeDesktopItem {
    name = "opensky";
    desktopName = "Opensky";
    comment = "Control your desktop by voice or text";
    exec = "opensky";
    icon = "opensky";
    categories = [ "Utility" ];
  }) ];

  installPhase = ''
    runHook preInstall
    appDir="$out/share/opensky"
    mkdir -p "$appDir" "$out/bin"
    cp -r app assets node_modules package.json LICENSE "$appDir/"
    install -Dm644 assets/icon.png "$out/share/icons/hicolor/1024x1024/apps/opensky.png"
    runtimePath=${lib.makeBinPath [ grim wl-clipboard wlrctl wtype xdotool xdg-utils ]}
    makeWrapper ${electron}/bin/electron "$out/bin/opensky" \
      --add-flags "$appDir" --prefix PATH : "$runtimePath"

    cat > "$appDir/cli.cjs" <<'JS'
    const { main } = require("./app/headless/cli");
    main().then(code => process.stdout.write("", () => process.exit(code)));
    JS
    makeWrapper ${nodejs}/bin/node "$out/bin/opensky-cli" \
      --add-flags "$appDir/cli.cjs" --prefix PATH : "$runtimePath"
    runHook postInstall
  '';

  doInstallCheck = true;
  installCheckPhase = ''
    "$out/bin/opensky-cli" --help | grep -F 'Usage: opensky-cli'
    test -f "$out/share/opensky/app/gnome-portal.py"
  '';

  meta = {
    description = "Desktop assistant controlled by voice or text";
    homepage = "https://github.com/saadkamal/opensky";
    license = lib.licenses.mit;
    mainProgram = "opensky";
    platforms = [ "aarch64-linux" "x86_64-linux" ];
  };
})
