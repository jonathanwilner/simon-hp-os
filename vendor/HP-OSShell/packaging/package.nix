{ pkgs, inir, inir-hub, touchGestures ? true }:
let
  lib = pkgs.lib;
  inirDeps = import (inir + "/nix/deps.nix") { inherit pkgs; };
  inirPrebuilt = import (inir + "/nix/prebuilt.nix") { inherit pkgs; withWebEngine = false; };
  inirAccel = inirPrebuilt.inir-accel;
  inirAccelBin = "${inirAccel}/accel/${inirAccel.version}/inir-accel";
  # Fetch the existing reference artwork from its public origins. Its original
  # terms remain applicable; these files are not redistributed in this Git tree.
  glow = pkgs.fetchurl {
    url = "https://raw.githubusercontent.com/zeankundev/HMOSLarp/9e3d184c31f2c5c25419e130eae9eabd4e5950f0/icons/misc/hmglow.png";
    sha256 = "a5028c63399d5c90aca8cb8bf1ef310e1b48ab8f69fe959e3cd3400597e8f821";
  };
  assistantArtwork = pkgs.fetchurl {
    url = "https://raw.githubusercontent.com/zeankundev/HMOSLarp/9e3d184c31f2c5c25419e130eae9eabd4e5950f0/icons/misc/celia.png";
    sha256 = "d28216bcdec5d13deaff5202df876f9d0080e77d9ada2bde6b3f4c68518968d2";
  };
  wallpaper = ./hpos-wallpaper.png;
  shell = pkgs.stdenvNoCC.mkDerivation {
    pname = "hp-os-runtime";
    version = lib.removeSuffix "\n" (builtins.readFile (inir + "/VERSION"));
    src = lib.cleanSourceWith {
      src = inir;
      filter = import (inir + "/nix/runtime-source-filter.nix") { inherit lib; root = inir; };
    };
    nativeBuildInputs = [ pkgs.rsync pkgs.jq ];
    dontPatchShebangs = true;
    prePatch = ''
      chmod -R u+w modules
      for fam in iris ii waffle nihil; do
        mkdir -p "modules/$fam"
        rsync -a --chmod=u+w "${inir-hub}/families/$fam/" "modules/$fam/"
      done
      printf 'ii\niris\nnihil\nwaffle\n' > plugins.list
    '';
    patches = [ ../patches/inir-hpos.patch ../patches/hpos-style.patch ../patches/hpos-wallpaper-startup.patch ../patches/hpos-desktop-labels.patch ../patches/hpos-portable-icons.patch ../patches/hpos-notification-banners.patch ../patches/hpos-hide-bluebubbles-tray.patch ../patches/hpos-wallpaper-picker-and-thumbnails.patch ../patches/hpos-unified-search.patch ../patches/hpos-pulse-cpu.patch ../patches/hpos-media-key-osd.patch ../patches/hpos-centered-osd.patch ../patches/hpos-pam-service.patch ../patches/hpos-main-volume.patch ../patches/hpos-passkeys-bar.patch ../patches/hpos-control-center-render.patch ];
    postPatch = ''
      cp -r ${../overlay}/. .
      chmod -R u+w assets
      mkdir -p assets/larp
      cp ${glow} assets/larp/hmglow.png
      cp ${assistantArtwork} assets/larp/hp-os.png
      cp ${wallpaper} assets/hpos-wallpaper.png
      chmod -R u+w modules/hpos
      # Regression guard: keep shared TrayService filtering hook across all HP-OS tray surfaces.
      grep -q "function isHiddenTrayItem" services/TrayService.qml
      for f in \
        modules/ii/barM3/BarContent.qml \
        modules/ii/barM3/SysTray.qml \
        modules/iris/bar/IrisBar.qml \
        modules/iris/bar/IrisIsland.qml \
        modules/iris/components/IrisBubbleFace.qml \
        modules/iris/components/IrisTrayStrip.qml \
        modules/iris/pieces/IrisPieces.qml \
        modules/iris/preview/scenes/TrayScene.qml \
        modules/iris/stage/IrisCardContent.qml \
        modules/iris/stage/IrisStage.qml \
        modules/ii/pill/Tray.qml; do
        grep -q "TrayService\." "$f" || { echo "Missing TrayService filter in $f" >&2; exit 1; }
      done
      # Regression guard: keep wallpaper picker and symlink-safe thumbnails working in HP-OS.
      grep -q '"hpos"' modules/ii/settings/BackgroundConfig.qml
      grep -q 'irisWallpaperSelector' modules/iris/ShellIrisPanelsImpl.qml
      grep -q 'realpath -s' scripts/thumbnails/generate-thumbnails-magick.sh
      grep -q 'INIR_CACHE_DIR' scripts/thumbnails/generate-thumbnails-magick.sh
      # Regression guard: keep primary-speaker and Audio Devices sliders routed through setNodeVolume/setSinkVolume ramp.
      grep -q 'function setNodeVolume' services/Audio.qml
      grep -q 'Audio.setNodeVolume(device.modelData, value)' modules/hpos/controlcenter/HposAudioDevices.qml
      # Regression guard: keep HP-OS Passkeys & Vault status pill in iNiR bar and Control Center.
      grep -q '"passkeys"' modules/iris/bar/IrisIsland.qml
      grep -q 'IrisPieces.openPasskeysCenter()' modules/iris/bar/IrisIsland.qml
      grep -q 'function openPasskeysCenter' modules/iris/pieces/IrisPieces.qml
      grep -q 'PasskeysControl' modules/hpos/controlcenter/HposControlCenter.qml
      # Regression guard: keep Control Center pre-warmed and never paint empty glass before arming.
      grep -q '!(panel.armed || panel.progress > 0)' modules/iris/control/IrisControlCenter.qml
      grep -q 'function completeLaunch' modules/iris/components/IrisMorphSurface.qml
      grep -q 'function stepBy' modules/iris/components/IrisSpring.qml
      grep -q 'readonly property bool resident: HposTokens.active && GlobalStates.deferredPanelsReady' modules/iris/bar/IrisBar.qml
    '';
    installPhase = ''
      runHook preInstall
      payload="$out/share/quickshell/inir"
      mkdir -p "$payload"
      bash -c 'source sdata/lib/runtime-payload.sh && runtime_payload copy --root . --target "$1"' _ "$payload"
      cp plugins.list "$payload/plugins.list"
      chmod +x "$payload/setup" "$payload/scripts/inir"
      find "$payload/scripts" -type f \( -name '*.sh' -o -name '*.fish' -o -name '*.py' -o -name 'accel-run' \) -exec chmod +x {} \;
      find "$payload/modules" "$payload/services" "$payload/defaults" "$payload/scripts" \
        -type f \( -name '*.qml' -o -name '*.js' -o -name '*.sh' -o -name '*.py' \) \
        -exec sed -i '1!s#/usr/bin/##g' {} +
      runHook postInstall
    '';
    passthru = {
      inherit inirDeps inirAccel;
      runtimeDependencies = inirDeps.packages;
    };
  };
  touchBackend = pkgs.callPackage ../touch/backend/default.nix { };
  searchOcr = pkgs.tesseract.override { enableLanguages = [ "eng" "chi_sim" ]; };
  touchPython = pkgs.python3.withPackages (ps: [ ps.evdev ps.pyudev ]);
  touchSupport = pkgs.callPackage ../touch/package.nix {
    inherit touchBackend touchPython touchGestures niri;
    squeekboard = pkgs.callPackage ../touch/squeekboard.nix { };
  };
  qmlDeps = inirDeps.qml;
  fontsConf = pkgs.makeFontsConf {
    fontDirectories = [ pkgs.inter pkgs.material-symbols pkgs.noto-fonts-cjk-sans pkgs.noto-fonts-color-emoji ];
    impureFontDirectories = [ "~/.local/share/fonts" "~/.fonts" "/run/current-system/sw/share/X11/fonts" "/usr/share/fonts" "~/.nix-profile/share/fonts" ];
  };
  # HP-OS owns a private D-Bus session without importing the global user
  # manager environment. Enable Niri's portal service channel in that mode.
  niriBase =
    if lib.versionAtLeast pkgs.niri.version "26.12" then
      pkgs.niri
    else
      pkgs.callPackage ./niri-26-12.nix { };
  tabletPatches = pkgs.fetchFromGitHub {
    owner = "GGEZUS"; repo = "niri-tablet";
    rev = "f01d10c841a6136ecfabe2c409c040c9c040de77";
    hash = "sha256-d04ht9yDyqkyoPlbPkX9X/g1PYu+VK1thpb0LMMQcXE=";
  };
  niriStock = niriBase.overrideAttrs (old: {
    patches = (old.patches or []) ++ [ ../patches/niri-private-session-service-channel.patch ];
  });
  niri = if !touchGestures then niriStock else niriStock.overrideAttrs (old: {
    # Rebased niri-tablet series against upstream v26.12.
    # Reject a silent upstream version change instead of applying loosely.
    prePatch = (old.prePatch or "") + ''
      test "${old.version}" = "26.12"
      for patch in ${tabletPatches}/pkg/*.patch; do
        patch -p1 --fuzz=0 < "$patch"
      done
    '';
    patches = (old.patches or []) ++ [ ../patches/niri-keyboard-touch-ownership.patch ../patches/niri-long-press.patch ];
  });
  # Keep the dynamic Users KCM and its QML imports on the same Qt/KDE version.
  # The shell and the host desktop can use different Nixpkgs revisions.
  userSettings = pkgs.writeShellScriptBin "hp-os-user-settings" ''
    if [ "''${1-}" = "--available" ]; then
      test -x ${pkgs.kdePackages.systemsettings}/bin/systemsettings
      exit $?
    fi
    unset QML_IMPORT_PATH QML2_IMPORT_PATH QT_PLUGIN_PATH
    unset NIXPKGS_QT6_QML_IMPORT_PATH NIXPKGS_QT6_PLUGIN_PATH
    export NIXPKGS_QT6_QML_IMPORT_PATH="${pkgs.kdePackages.plasma-workspace}/lib/qt-6/qml:${pkgs.kdePackages.kirigami-addons}/lib/qt-6/qml"
    export NIXPKGS_QT6_PLUGIN_PATH="${pkgs.kdePackages.plasma-workspace}/lib/qt-6/plugins"
    export XDG_DATA_DIRS="${pkgs.kdePackages.plasma-workspace}/share:''${XDG_DATA_DIRS:-/usr/local/share:/usr/share}"
    exec ${pkgs.kdePackages.systemsettings}/bin/systemsettings kcm_users
  '';
  desktopApps = [ pkgs.kdePackages.dolphin pkgs.kdePackages.gwenview ];
  runtimeDeps = [ niri touchSupport ] ++ (builtins.filter (p: lib.getName p != "niri") shell.runtimeDependencies) ++ [ pkgs.swayidle pkgs.dbus pkgs.libsecret pkgs.polkit_gnome pkgs.fontconfig pkgs.patch ];
in pkgs.stdenvNoCC.mkDerivation {
  pname = "hp-os";
  version = "0.1.0";
  src = ./.;
  nativeBuildInputs = [ pkgs.makeWrapper ];
  dontBuild = true;
  installPhase = ''
    mkdir -p "$out/bin" "$out/share/hp-os" "$out/share/wayland-sessions" "$out/share/applications" "$out/share/hp-os/applications"
    cp -r . "$out/share/hp-os/packaging"
    # DMS and other desktops resolve the icon theme selected by HP-OS through
    # the standard XDG icon directory, outside the HP-OS session wrapper.
    mkdir -p "$out/share/icons"
    ln -s ../hp-os/packaging/files/data/icons/HP-OS "$out/share/icons/HP-OS"
    ln -s ../hp-os/packaging/files/data/icons/HP-OS-Files "$out/share/icons/HP-OS-Files"
    cp hp-os "$out/bin/hp-os"
    chmod +x "$out/bin/hp-os"
    substituteInPlace "$out/bin/hp-os" \
      --replace-fail '@dbusSessionConfig@' '${pkgs.dbus}/share/dbus-1/session.conf' \
      --replace-fail '@runtime@' '${shell}/share/quickshell/inir' \
      --replace-fail '@packaging@' "$out/share/hp-os/packaging"
    ln -s ${touchSupport}/bin/touch-support "$out/bin/touch-support"
    ln -s ${touchSupport}/bin/hp-os-keyboard "$out/bin/hp-os-keyboard"
    ln -s ${userSettings}/bin/hp-os-user-settings "$out/bin/hp-os-user-settings"
    cp hp_os_theme.py "$out/bin/hp_os_theme.py"
    cp hp-os-appearance.py "$out/bin/hp-os-appearance"
    chmod +x "$out/bin/hp-os-appearance"
    substituteInPlace "$out/bin/hp-os-appearance" \
      --replace-fail '@python@' '${pkgs.python3}/bin/python3' \
      --replace-fail '@filesAssets@' "$out/share/hp-os/packaging/files" \
      --replace-fail '@gsettings@' '${pkgs.glib}/bin/gsettings' \
      --replace-fail '@dconfModules@' '${pkgs.dconf.lib}/lib/gio/modules' \
      --replace-fail '@schemas@' '${pkgs.gsettings-desktop-schemas}/share/gsettings-schemas/${pkgs.gsettings-desktop-schemas.name}/glib-2.0/schemas'
    cp hp-os-toggle-floating-all.py "$out/bin/hp-os-toggle-floating-all"
    chmod +x "$out/bin/hp-os-toggle-floating-all"
    substituteInPlace "$out/bin/hp-os-toggle-floating-all" \
      --replace-fail '@python@' '${pkgs.python3}/bin/python3' \
      --replace-fail '@niri@' '${niri}/bin/niri'
    cp hp-os-recents.py "$out/bin/hp-os-recents"
    chmod +x "$out/bin/hp-os-recents"
    substituteInPlace "$out/bin/hp-os-recents" --replace-fail '@python@' '${pkgs.python3}/bin/python3'
    cp hp-os-files.py "$out/bin/hp-os-files"
    chmod +x "$out/bin/hp-os-files"
    substituteInPlace "$out/bin/hp-os-files" \
      --replace-fail '@python@' '${pkgs.python3}/bin/python3' \
      --replace-fail '@qtPlugins@' '${pkgs.kdePackages.plasma-integration}/lib/qt-6/plugins:${pkgs.kdePackages.breeze}/lib/qt-6/plugins' \
      --replace-fail '@filesAssets@' "$out/share/hp-os/packaging/files" \
      --replace-fail '@dolphin@' '${pkgs.kdePackages.dolphin}/bin/dolphin'
    substitute hp-os-files.desktop "$out/share/hp-os/applications/org.kde.dolphin.desktop" \
      --replace-fail '@exec@' "$out/bin/hp-os-files"
    install -Dm755 hp-os-search "$out/bin/hp-os-search"
    substituteInPlace "$out/bin/hp-os-search" --replace-fail '@python@' '${pkgs.python3}/bin/python3'
    wrapProgram "$out/bin/hp-os-search" --prefix PERL5LIB : '${pkgs.perlPackages.makeFullPerlPath [ pkgs.perlPackages.JSON ]}' --prefix PATH : '${lib.makeBinPath [ pkgs.recoll searchOcr pkgs.poppler-utils ]}'
    wrapProgram "$out/bin/hp-os" \
      --set HP_OS_LAUNCHER "$out/bin/hp-os" \
      --set HP_OS_TOUCH_PATCHED "${if touchGestures then "1" else "0"}" \
      --set FONTCONFIG_FILE "${fontsConf}" \
      --set-default INIR_ACCEL "${inirAccelBin}" \
      --prefix XDG_DATA_DIRS : "$out/share/hp-os/packaging/files/data:$out/share/hp-os:$out/share:${pkgs.adwaita-icon-theme}/share:${pkgs.hicolor-icon-theme}/share:${lib.makeSearchPath "share" desktopApps}" \
      --prefix PATH : '${lib.makeBinPath runtimeDeps}' \
      --prefix QML2_IMPORT_PATH : '${lib.makeSearchPath "lib/qt-6/qml" qmlDeps}' \
      --prefix QT_PLUGIN_PATH : '${lib.makeSearchPath "lib/qt-6/plugins" qmlDeps}'
    substitute hp-os-settings.desktop "$out/share/applications/hp-os-settings.desktop" \
      --replace-fail '@exec@' "$out/bin/hp-os"
    substitute hp-os-trash.desktop "$out/share/applications/hp-os-trash.desktop" \
      --replace-fail '@dolphin@' "$out/bin/hp-os-files"
    substitute hp-os.desktop "$out/share/wayland-sessions/hp-os.desktop" \
      --replace-fail '@exec@' "$out/bin/hp-os"
  '';
  passthru = { inherit shell niri niriStock touchSupport touchBackend; hasTouchLongPress = touchGestures; providedSessions = [ "hp-os" ]; };
  meta = { description = "HP-OS mobile-inspired desktop session"; license = lib.licenses.gpl3Only; platforms = lib.platforms.linux; mainProgram = "hp-os"; };
}
