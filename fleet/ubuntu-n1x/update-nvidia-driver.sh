#!/usr/bin/env bash
# Upgrade or reconcile NVIDIA 620.85.02 open kernel modules, Ubuntu 620 userspace,
# Omarchy N1X/GB10 unified-memory settings (NVreg_EnableSystemMemoryPools=0), and
# APT drift protection on HP OmniBook Ultra 16 / NVIDIA RTX Spark N1X (ARM64).
set -euo pipefail

export PATH=/usr/sbin:/usr/bin:/sbin:/bin LC_ALL=C
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PATCH_DIR="$SCRIPT_DIR/patches"
DRIVER_JSON="$SCRIPT_DIR/driver.json"

TARGET_VERSION="620.85.02"
UBUNTU_SERIES="620"
OPEN_MODULES_REPO="https://github.com/NVIDIA/open-gpu-kernel-modules.git"

fail() { echo "hp-os-n1x-nvidia: ERROR: $*" >&2; exit 1; }

usage() {
  cat <<'EOF'
Usage: sudo bash update-nvidia-driver.sh [options]

Options:
  --kernel RELEASE          Target kernel release (default: running uname -r)
  --kernel-source DIR       Linux source tree when /lib/modules/RELEASE/build is absent
  --symvers FILE            Module.symvers file when /lib/modules/RELEASE/build is absent
  --prebuilt-tar FILE|URL   Use or fallback to a SHA-256-verified prebuilt module archive
  --export-prebuilt FILE    Also build 7.0.14-2020-n1x-{hibernate,audio} bundle to FILE
  --build-from-source       Force source compilation instead of prebuilt archive
  --check                   Verify installed userspace, kernel modules, modprobe, and APT lock
  -h, --help                Show this help text
EOF
}

target_kernel="$(uname -r)"
kernel_source="${N1X_KERNEL_SOURCE:-}"
symvers_file="${N1X_KERNEL_SYMVERS:-}"
prebuilt_source="${N1X_PREBUILT_TAR:-}"
export_prebuilt=""
force_source=0
check_only=0

while (($#)); do
  case "$1" in
    --kernel) target_kernel="${2:?}"; shift 2 ;;
    --kernel-source) kernel_source="${2:?}"; shift 2 ;;
    --symvers) symvers_file="${2:?}"; shift 2 ;;
    --prebuilt-tar) prebuilt_source="${2:?}"; shift 2 ;;
    --export-prebuilt) export_prebuilt="${2:?}"; shift 2 ;;
    --build-from-source) force_source=1; shift ;;
    --check) check_only=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) fail "Unknown argument: $1" ;;
  esac
done

[[ $(uname -m) == aarch64 ]] || fail "Requires ARM64 (aarch64)"
# shellcheck disable=SC1091
source /etc/os-release
[[ "${ID:-}" == ubuntu && "${VERSION_ID:-}" == 26.04 ]] || fail "Requires Ubuntu 26.04 ARM64"

if [[ $check_only -eq 1 ]]; then
  mod_ver="$(modinfo -k "$target_kernel" -F version nvidia 2>/dev/null || true)"
  pkg_ver="$(dpkg-query -W -f='${Version}' "nvidia-utils-$UBUNTU_SERIES" 2>/dev/null || true)"
  live_ver="$(cat /sys/module/nvidia/version 2>/dev/null || true)"
  printf 'kernel=%s\nmodule_on_disk=%s\nrunning_module=%s\nubuntu_userspace=%s\n' \
    "$target_kernel" "${mod_ver:-missing}" "${live_ver:-unloaded}" "${pkg_ver:-missing}"
  [[ "$mod_ver" == "$TARGET_VERSION" ]] || fail "Kernel $target_kernel module is '$mod_ver'; expected $TARGET_VERSION"
  [[ "$pkg_ver" == "$TARGET_VERSION"* ]] || fail "Ubuntu nvidia-utils-$UBUNTU_SERIES is '$pkg_ver'; expected $TARGET_VERSION*"
  grep -Fqx "options nvidia NVreg_EnableSystemMemoryPools=0" /etc/modprobe.d/n1x-nvidia-unified-memory.conf \
    || fail "Missing /etc/modprobe.d/n1x-nvidia-unified-memory.conf"
  grep -Fq "Pin-Priority: 1001" /etc/apt/preferences.d/n1x-nvidia \
    || fail "Missing blocking APT pin in /etc/apt/preferences.d/n1x-nvidia"
  if [[ -n "$live_ver" && "$live_ver" != "$TARGET_VERSION" ]]; then
    echo "NOTE: Reboot pending to switch loaded kernel module from $live_ver to $TARGET_VERSION."
  fi
  exit 0
fi

[[ $EUID -eq 0 ]] || fail "Run with sudo"
[[ -d "/lib/modules/$target_kernel" ]] || fail "Missing /lib/modules/$target_kernel"
[[ -f "/boot/config-$target_kernel" ]] || fail "Missing /boot/config-$target_kernel"

work="$(mktemp -d /tmp/hp-os-n1x-nv620.XXXXXX)"
trap 'rm -rf "$work"' EXIT

echo "=== 1. Ensure Ubuntu NVIDIA $TARGET_VERSION userspace & firmware packages ==="
#Temporarily lift any old blocking pin/hold so apt can align on TARGET_VERSION.
rm -f /etc/apt/preferences.d/n1x-nvidia
held_pkgs="$(apt-mark showhold 2>/dev/null | grep -E '^(libnvidia|nvidia|xserver-xorg-video-nvidia|libxnvctrl|n1x-nvidia)' || true)"
if [[ -n "$held_pkgs" ]]; then
  # shellcheck disable=SC2086
  apt-mark unhold $held_pkgs >/dev/null || true
fi

pkg_ver="$(dpkg-query -W -f='${Version}' "nvidia-utils-$UBUNTU_SERIES" 2>/dev/null || true)"
if [[ "$pkg_ver" != "$TARGET_VERSION"* ]]; then
  apt-get update -q
  # Remove conflicting unversioned 615 packages cleanly when upgrading from 615.x.
  legacy_615=()
  for p in libnvidia-cfg1 libnvidia-common libnvidia-compute libnvidia-decode \
           libnvidia-egl-gbm1 libnvidia-egl-wayland21 libnvidia-egl-xcb1 libnvidia-egl-xlib1 \
           libnvidia-encode libnvidia-extra libnvidia-fbc1 libnvidia-gl libnvidia-gpucomp \
           n1x-nvidia-modules nvidia-compute-utils nvidia-firmware nvidia-kernel-common \
           nvidia-modprobe nvidia-persistenced nvidia-settings nvidia-utils xserver-xorg-video-nvidia; do
    if dpkg-query -W -f='${Status}' "$p" 2>/dev/null | grep -Fq "install ok installed"; then
      legacy_615+=("$p-")
    fi
  done
  DEBIAN_FRONTEND=noninteractive apt-get install -y \
    -o Dpkg::Options::="--force-overwrite" \
    "${legacy_615[@]}" \
    "libnvidia-cfg1-$UBUNTU_SERIES=${TARGET_VERSION}*" \
    "libnvidia-common-$UBUNTU_SERIES=${TARGET_VERSION}*" \
    "libnvidia-compute-$UBUNTU_SERIES=${TARGET_VERSION}*" \
    "libnvidia-decode-$UBUNTU_SERIES=${TARGET_VERSION}*" \
    "libnvidia-encode-$UBUNTU_SERIES=${TARGET_VERSION}*" \
    "libnvidia-extra-$UBUNTU_SERIES=${TARGET_VERSION}*" \
    "libnvidia-fbc1-$UBUNTU_SERIES=${TARGET_VERSION}*" \
    "libnvidia-gl-$UBUNTU_SERIES=${TARGET_VERSION}*" \
    "nvidia-compute-utils-$UBUNTU_SERIES=${TARGET_VERSION}*" \
    "nvidia-firmware-$UBUNTU_SERIES-$TARGET_VERSION=${TARGET_VERSION}*" \
    "nvidia-kernel-common-$UBUNTU_SERIES=${TARGET_VERSION}*" \
    "nvidia-utils-$UBUNTU_SERIES=${TARGET_VERSION}*" \
    "xserver-xorg-video-nvidia-$UBUNTU_SERIES=${TARGET_VERSION}*"
fi

installed_ubuntu_ver="$(dpkg-query -W -f='${Version}' "nvidia-utils-$UBUNTU_SERIES")"
[[ "$installed_ubuntu_ver" == "$TARGET_VERSION"* ]] || fail "Expected nvidia-utils-$UBUNTU_SERIES $TARGET_VERSION*, got $installed_ubuntu_ver"

# Locate kernel build / source tree when available.
invoking_home=""
if [[ -n "${SUDO_USER:-}" && "${SUDO_USER}" != root ]]; then
  invoking_home="$(getent passwd "$SUDO_USER" | cut -d: -f6 || true)"
fi
if [[ -z "$kernel_source" && -n "$invoking_home" && -d "$invoking_home/.local/state/n1x-driver-615/kernel-source" ]]; then
  kernel_source="$invoking_home/.local/state/n1x-driver-615/kernel-source"
fi
if [[ -z "$symvers_file" && -n "$invoking_home" && -f "$invoking_home/.local/state/n1x-driver-615/kernel-build/Module.symvers" ]]; then
  symvers_file="$invoking_home/.local/state/n1x-driver-615/kernel-build/Module.symvers"
fi

prepare_kbuild_for_release() {
  local rel="$1" out_dir="$2"
  if [[ -d "/lib/modules/$rel/build" && -f "/lib/modules/$rel/build/.config" && -f "/lib/modules/$rel/build/Module.symvers" ]]; then
    ln -s "/lib/modules/$rel/build" "$out_dir"
    return 0
  fi
  [[ -n "$kernel_source" && -d "$kernel_source" ]] || return 1
  [[ -n "$symvers_file" && -f "$symvers_file" ]] || return 1
  [[ -f "/boot/config-$rel" ]] || return 1
  local base_ver local_ver
  base_ver="$(make -s -C "$kernel_source" kernelversion)"
  [[ "$rel" == "$base_ver"* ]] || fail "Kernel release $rel does not match source tree version $base_ver"
  local_ver="${rel#"$base_ver"}"
  mkdir -p "$out_dir"
  cp "/boot/config-$rel" "$out_dir/.config"
  env -u CFLAGS -u CXXFLAGS -u LDFLAGS \
    make -C "$kernel_source" O="$out_dir" LOCALVERSION="$local_ver" -j"$(nproc)" olddefconfig scripts modules_prepare >/dev/null
  cp "$symvers_file" "$out_dir/Module.symvers"
  local prepared_rel
  prepared_rel="$(cat "$out_dir/include/config/kernel.release")"
  [[ "$prepared_rel" == "$rel" ]] || fail "Prepared kbuild release '$prepared_rel' != '$rel'"
  return 0
}

stage_modules_dir="$work/staged-modules/$target_kernel"
mkdir -p "$stage_modules_dir"

used_prebuilt=0
if [[ $force_source -eq 0 && ! -d "/lib/modules/$target_kernel/build" && ( -z "$kernel_source" || ! -d "$kernel_source" ) ]]; then
  if [[ -z "$prebuilt_source" && -f "$DRIVER_JSON" ]]; then
    prebuilt_source="$(python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print(d.get("prebuiltModulesUrl",""))' "$DRIVER_JSON")"
  fi
  [[ -n "$prebuilt_source" ]] || fail "No kernel headers for $target_kernel and no prebuiltModulesUrl configured; install linux-headers-$target_kernel or pass --kernel-source"
  echo "=== 2. Fetch and verify prebuilt NVIDIA $TARGET_VERSION modules for $target_kernel ==="
  archive="$work/prebuilt-archive"
  if [[ "$prebuilt_source" =~ ^https?:// ]]; then
    curl --fail --location --proto '=https' --tlsv1.2 -sS "$prebuilt_source" -o "$archive"
  else
    cp "$prebuilt_source" "$archive"
  fi
  if [[ -f "$DRIVER_JSON" ]]; then
    expected_sha="$(python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print(d.get("prebuiltModulesSha256",""))' "$DRIVER_JSON")"
    if [[ -n "$expected_sha" ]]; then
      actual_sha="$(sha256sum "$archive" | awk '{print $1}')"
      [[ "$actual_sha" == "$expected_sha" ]] || fail "Prebuilt archive SHA-256 mismatch ($actual_sha != $expected_sha)"
    fi
  fi
  mkdir -p "$work/prebuilt-extract"
  python3 - "$archive" "$work/prebuilt-extract" <<'PY'
import pathlib, sys, tarfile, zipfile
arc, out = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
if zipfile.is_zipfile(arc):
    with zipfile.ZipFile(arc) as zf:
        zf.extractall(out)
else:
    with tarfile.open(arc) as tf:
        tf.extractall(out)
PY
  [[ -d "$work/prebuilt-extract/modules/$target_kernel" ]] || fail "Prebuilt archive has no modules for $target_kernel"
  cp "$work/prebuilt-extract/modules/$target_kernel/"*.ko "$stage_modules_dir/"
  used_prebuilt=1
fi

if [[ $used_prebuilt -eq 0 ]]; then
  echo "=== 2. Compile NVIDIA $TARGET_VERSION open kernel modules with Omarchy N1X patches ==="
  nv_src="$work/open-gpu-kernel-modules"
  git clone --depth 1 --branch "$TARGET_VERSION" "$OPEN_MODULES_REPO" "$nv_src"
  for p in "$PATCH_DIR"/*.patch; do
    [[ -f "$p" ]] || continue
    echo "Applying $(basename "$p")..."
    patch -d "$nv_src" --batch -p1 < "$p"
  done

  env -u CFLAGS -u CXXFLAGS -u LDFLAGS \
    make -C "$nv_src/src/nvidia" -j"$(nproc)"
  env -u CFLAGS -u CXXFLAGS -u LDFLAGS \
    make -C "$nv_src/src/nvidia-modeset" -j"$(nproc)"

  build_kernel_open_for() {
    local rel="$1" dest="$2"
    local kb="$work/kbuild-$rel"
    prepare_kbuild_for_release "$rel" "$kb" || fail "Cannot prepare kernel build directory for $rel"
    local syssrc="$kb"
    if [[ -n "$kernel_source" && -d "$kernel_source" && ! -L "$kb" ]]; then
      syssrc="$kernel_source"
    fi
    local base_ver local_ver=""
    base_ver="$(make -s -C "$syssrc" kernelversion)"
    if [[ "$rel" == "$base_ver"* ]]; then
      local_ver="${rel#"$base_ver"}"
    fi
    rm -rf "$nv_src/kernel-open/conftest" "$nv_src/kernel-open/"*.ko "$nv_src/kernel-open/"*.o "$nv_src/kernel-open/"*.mod*
    ln -sf "$nv_src/src/nvidia/_out/Linux_aarch64/nv-kernel.o" "$nv_src/kernel-open/nvidia/nv-kernel.o_binary"
    ln -sf "$nv_src/src/nvidia-modeset/_out/Linux_aarch64/nv-modeset-kernel.o" "$nv_src/kernel-open/nvidia-modeset/nv-modeset-kernel.o_binary"
    env -u CFLAGS -u CXXFLAGS -u LDFLAGS \
      make -C "$nv_src/kernel-open" \
        SYSSRC="$syssrc" \
        SYSOUT="$kb" \
        LOCALVERSION="$local_ver" \
        IGNORE_PREEMPT_RT_PRESENCE=1 \
        -j"$(nproc)" modules
    mkdir -p "$dest"
    for mod in nvidia nvidia-modeset nvidia-drm nvidia-uvm nvidia-peermem; do
      local ko="$nv_src/kernel-open/$mod.ko"
      [[ -f "$ko" ]] || { [[ "$mod" == nvidia-peermem ]] && continue || fail "Missing built $mod.ko"; }
      [[ "$(modinfo -F vermagic "$ko" | awk '{print $1}')" == "$rel" ]] || fail "$mod.ko vermagic mismatch for $rel"
      [[ "$mod" != nvidia || "$(modinfo -F version "$ko")" == "$TARGET_VERSION" ]] || fail "nvidia.ko version mismatch"
      install -m 0644 "$ko" "$dest/$mod.ko"
      strip --strip-debug "$dest/$mod.ko"
      if [[ -f "$kb/certs/signing_key.pem" && -f "$kb/certs/signing_key.x509" && -x "$kb/scripts/sign-file" ]]; then
        local sig_hash
        sig_hash="$(sed -n 's/^CONFIG_MODULE_SIG_HASH="\(.*\)"/\1/p' "$kb/.config")"
        "$kb/scripts/sign-file" "${sig_hash:-sha512}" "$kb/certs/signing_key.pem" "$kb/certs/signing_key.x509" "$dest/$mod.ko"
      fi
    done
  }

  build_kernel_open_for "$target_kernel" "$stage_modules_dir"

  if [[ -n "$export_prebuilt" ]]; then
    bundle_root="$work/export-bundle"
    mkdir -p "$bundle_root/modules/$target_kernel"
    cp "$stage_modules_dir/"*.ko "$bundle_root/modules/$target_kernel/"
    for extra_rel in 7.0.14-2020-n1x-hibernate 7.0.14-2020-n1x-audio; do
      if [[ "$extra_rel" != "$target_kernel" && -f "/boot/config-$extra_rel" ]]; then
        echo "Building companion prebuilt modules for $extra_rel..."
        build_kernel_open_for "$extra_rel" "$bundle_root/modules/$extra_rel"
      fi
    done
    {
      printf 'version=%s\nbuilt_utc=%s\nhost=%s\n' "$TARGET_VERSION" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$(hostname -s)"
      printf 'patches:\n'
      for p in "$PATCH_DIR"/*.patch; do printf '  %s\n' "$(basename "$p")"; done
    } > "$bundle_root/BUILD-INFO"
    (cd "$bundle_root" && find modules BUILD-INFO -type f -print0 | sort -z | xargs -0 sha256sum > SHA256SUMS)
    mkdir -p "$(dirname "$export_prebuilt")"
    tar -C "$bundle_root" -czf "$export_prebuilt" modules BUILD-INFO SHA256SUMS
    [[ -z "${SUDO_USER:-}" ]] || chown "$SUDO_USER:$(id -gn "$SUDO_USER")" "$export_prebuilt" || true
    echo "Exported prebuilt module bundle: $export_prebuilt ($(sha256sum "$export_prebuilt" | awk '{print $1}'))"
  fi
fi

echo "=== 3. Verify staged modules, back up previous modules, and install for $target_kernel ==="
for mod in nvidia nvidia-modeset nvidia-drm nvidia-uvm; do
  ko="$stage_modules_dir/$mod.ko"
  [[ -f "$ko" ]] || fail "Staged module missing: $mod.ko"
  [[ "$(modinfo -F vermagic "$ko" | awk '{print $1}')" == "$target_kernel" ]] || fail "Staged $mod.ko vermagic != $target_kernel"
done
[[ "$(modinfo -F version "$stage_modules_dir/nvidia.ko")" == "$TARGET_VERSION" ]] || fail "Staged nvidia.ko version != $TARGET_VERSION"

stamp="$(date -u +%Y%m%dT%H%M%SZ)"
backup_dir="/var/backups/nvidia-modules-before-${TARGET_VERSION}-${stamp}"
install -d -m 0755 "$backup_dir"
for sub in updates/nvidia updates/goran-nix; do
  if [[ -d "/lib/modules/$target_kernel/$sub" ]]; then
    mkdir -p "$backup_dir/$sub"
    cp -a "/lib/modules/$target_kernel/$sub/." "$backup_dir/$sub/" || true
  fi
done

install -d -m 0755 "/lib/modules/$target_kernel/updates/nvidia"
install -m 0644 "$stage_modules_dir/"*.ko "/lib/modules/$target_kernel/updates/nvidia/"
if [[ -d "/lib/modules/$target_kernel/updates/goran-nix" ]]; then
  install -m 0644 "$stage_modules_dir/"*.ko "/lib/modules/$target_kernel/updates/goran-nix/"
fi
depmod -a "$target_kernel"
[[ "$(modinfo -k "$target_kernel" -F version nvidia)" == "$TARGET_VERSION" ]] || fail "depmod did not resolve nvidia $TARGET_VERSION for $target_kernel"

echo "=== 4. Configure Omarchy GB10/N1X unified-memory pool return & APT drift lock ==="
cat > /etc/modprobe.d/n1x-nvidia-unified-memory.conf <<'EOF'
# Return freed CUDA / unified LPDDR5X GPU pages immediately to Linux instead of
# trapping tens of GiB in NVIDIA driver system memory pools (Omarchy 4.6 GB10/N1X).
options nvidia NVreg_EnableSystemMemoryPools=0
EOF
chmod 0644 /etc/modprobe.d/n1x-nvidia-unified-memory.conf

cat > /etc/apt/preferences.d/n1x-nvidia <<EOF
Package: libnvidia-* nvidia-* xserver-xorg-video-nvidia* libxnvctrl*
Pin: version ${TARGET_VERSION}*
Pin-Priority: 1001
EOF
chmod 0644 /etc/apt/preferences.d/n1x-nvidia

cat > /etc/apt/apt.conf.d/52unattended-upgrades-n1x-nvidia <<'EOF'
Unattended-Upgrade::Package-Blacklist {
    "^nvidia-";
    "^libnvidia-";
    "^xserver-xorg-video-nvidia";
};
EOF
chmod 0644 /etc/apt/apt.conf.d/52unattended-upgrades-n1x-nvidia

echo "=== 5. Rebuild initrd for $target_kernel ==="
initrd="/boot/initrd.img-$target_kernel"
if [[ -f "$initrd" ]]; then
  cp -a "$initrd" "$backup_dir/initrd.img-$target_kernel.bak"
fi
if command -v dracut >/dev/null && [[ -d /etc/dracut.conf.d ]]; then
  dracut_args=(--force)
  if grep -Fqx "CONFIG_HIBERNATION=y" "/boot/config-$target_kernel"; then
    dracut_args+=(--add resume)
  fi
  dracut "${dracut_args[@]}" "$initrd" "$target_kernel"
  if grep -Fqx "CONFIG_HIBERNATION=y" "/boot/config-$target_kernel"; then
    initrd_mods="$work/initrd-modules.txt"
    lsinitrd -m "$initrd" > "$initrd_mods"
    grep -qx "resume" "$initrd_mods" || fail "Rebuilt initrd for $target_kernel lacks resume module"
  fi
else
  update-initramfs -u -k "$target_kernel"
fi

echo "NVIDIA $TARGET_VERSION staged and verified for kernel $target_kernel (backup: $backup_dir)."
live_ver="$(cat /sys/module/nvidia/version 2>/dev/null || true)"
if [[ -n "$live_ver" && "$live_ver" != "$TARGET_VERSION" ]]; then
  echo "Loaded kernel module is still $live_ver; reboot at your convenience to activate $TARGET_VERSION."
fi
