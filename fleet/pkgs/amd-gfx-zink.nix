{ lib, stdenvNoCC, bash }:

stdenvNoCC.mkDerivation {
  pname = "hp-os-amd-gfx-zink";
  version = "1.0.0";

  dontUnpack = true;
  dontBuild = true;

  installPhase = ''
    runHook preInstall

    install -d -m 0755 \
      "$out/bin" \
      "$out/lib/systemd/user-environment-generators" \
      "$out/etc/profile.d"

    cat > "$out/bin/hp-os-amd-gfx-env" <<'EOF'
    #!@bash@/bin/bash
    # Automatically route OpenGL through Mesa Zink (Vulkan RADV/ACO) on AMD GPUs
    # with Graphics Core IP >= 11.7 (e.g. gfx1170 Radeon 960M / PCI 1002:190x on
    # Ryzen AI 500 / Krackan), where radeonsi's LLVM backend lacks gfx1170 target
    # definitions ("amd: LLVM doesn't support gfx1170, bailing out...") while
    # RADV's ACO shader compiler supports gfx1170 natively.
    if [[ -n "''${MESA_LOADER_DRIVER_OVERRIDE:-}" ]]; then
      exit 0
    fi

    needs_zink=0
    for gc_dir in /sys/class/drm/card*/device/ip_discovery/die/*/GC/*; do
      [[ -r "$gc_dir/major" && -r "$gc_dir/minor" ]] || continue
      read -r major < "$gc_dir/major" || continue
      read -r minor < "$gc_dir/minor" || continue
      if [[ "$major" =~ ^[0-9]+$ && "$minor" =~ ^[0-9]+$ ]]; then
        if (( (major == 11 && minor >= 7) || major > 11 )); then
          needs_zink=1
          break
        fi
      fi
    done

    if (( ! needs_zink )); then
      for dev_dir in /sys/class/drm/card*/device; do
        [[ -r "$dev_dir/vendor" && -r "$dev_dir/device" ]] || continue
        read -r vendor < "$dev_dir/vendor" || continue
        read -r device < "$dev_dir/device" || continue
        if [[ "''${vendor,,}" == "0x1002" && "''${device,,}" == 0x190* ]]; then
          needs_zink=1
          break
        fi
      done
    fi

    if (( needs_zink )); then
      printf 'MESA_LOADER_DRIVER_OVERRIDE=zink\n'
    fi
    EOF
    substituteInPlace "$out/bin/hp-os-amd-gfx-env" \
      --replace-fail '@bash@' "${bash}"
    chmod 0755 "$out/bin/hp-os-amd-gfx-env"

    ln -s "$out/bin/hp-os-amd-gfx-env" \
      "$out/lib/systemd/user-environment-generators/60-hp-os-amd-gfx-zink"

    cat > "$out/etc/profile.d/hp-os-amd-gfx-zink.sh" <<EOF
    if [ -z "\''${MESA_LOADER_DRIVER_OVERRIDE:-}" ] && [ -x "$out/bin/hp-os-amd-gfx-env" ]; then
      eval "\$("$out/bin/hp-os-amd-gfx-env" | sed 's/^/export /')"
    fi
    EOF
    chmod 0644 "$out/etc/profile.d/hp-os-amd-gfx-zink.sh"

    runHook postInstall
  '';

  meta = {
    description = "Automatic Mesa Zink (Vulkan RADV/ACO) OpenGL routing for AMD GC >= 11.7 (gfx1170) GPUs";
    mainProgram = "hp-os-amd-gfx-env";
    platforms = lib.platforms.linux;
  };
}
