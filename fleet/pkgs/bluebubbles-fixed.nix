{
  lib,
  symlinkJoin,
  python3,
  sqlite,
  callPackage,
  baseBluebubbles,
}:
let
  amdGfxZink = callPackage ./amd-gfx-zink.nix { };
in
if (baseBluebubbles.isHpOsBluebubblesFixed or false) then
  baseBluebubbles
else
  symlinkJoin {
    name = "${baseBluebubbles.pname or "bluebubbles"}-${baseBluebubbles.version or "fixed"}";
    paths = [ baseBluebubbles ];

    postBuild = ''
      rm -f "$out/bin/bluebubbles"
      ${python3}/bin/python3 ${./fix-bluebubbles-wrapper.py} \
        "${baseBluebubbles}/bin/bluebubbles" \
        "$out/bin/bluebubbles" \
        "${baseBluebubbles}" \
        "${sqlite.out}" \
        "${amdGfxZink}/bin/hp-os-amd-gfx-env"

      shopt -s nullglob nocaseglob
      for desktop in "$out/share/applications/"*bluebubbles*.desktop; do
        [[ -e "$desktop" || -L "$desktop" ]] || continue
        cp --remove-destination "$(readlink -f "$desktop")" "$desktop"
        chmod 0644 "$desktop"
        substituteInPlace "$desktop" \
          --replace-quiet "${baseBluebubbles}/bin/bluebubbles" "$out/bin/bluebubbles"
      done
      shopt -u nullglob nocaseglob
    '';

    passthru = (baseBluebubbles.passthru or { }) // {
      isHpOsBluebubblesFixed = true;
    };

    inherit (baseBluebubbles) pname version meta;
  }
