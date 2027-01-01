#!/usr/bin/env bash
# Upgrade or reconcile NVIDIA 620.85.02 open kernel modules, Ubuntu 620 userspace,
# Omarchy N1X/GB10 unified-memory settings (NVreg_EnableSystemMemoryPools=0),
# Secure Boot / MOK signing preflight, and APT drift protection on HP OmniBook
# Ultra 16 / NVIDIA RTX Spark N1X (ARM64).
set -euo pipefail

export PATH="/usr/sbin:/usr/bin:/sbin:/bin:${PATH:-}" LC_ALL=C
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PATCH_DIR="$SCRIPT_DIR/patches"
DRIVER_JSON="$SCRIPT_DIR/driver.json"

TARGET_VERSION="620.85.02"
UBUNTU_SERIES="620"
MIN_BOOT_FREE_KIB=524288
OPEN_MODULES_REPO="https://github.com/NVIDIA/open-gpu-kernel-modules.git"

fail() { echo "hp-os-n1x-nvidia: ERROR: $*" >&2; exit 1; }

usage() {
  cat <<'EOF'
Usage: sudo bash update-nvidia-driver.sh [options]

Options:
  --kernel RELEASE          Target kernel release (default: running uname -r)
  --kernel-source DIR       Linux source tree when /lib/modules/RELEASE/build is absent
  --symvers FILE            Module.symvers file when /lib/modules/RELEASE/build is absent
  --prebuilt-tar FILE|URL   Use or fallback to a SHA-256-verified prebuilt module archive (https:// or local path)
  --prebuilt-sha256 HEX     Expected SHA-256 digest when --prebuilt-tar overrides driver.json
  --export-prebuilt FILE    Also build 7.0.14-2020-n1x-{hibernate,audio} bundle to FILE
  --build-from-source       Force source compilation instead of prebuilt archive
  --check                   Verify hardware, Secure Boot, installed userspace, kernel modules, modprobe, and APT lock
  -h, --help                Show this help text
EOF
}

has_nvidia_pci() {
  local v
  for v in /sys/bus/pci/devices/*/vendor; do
    [[ -r "$v" ]] || continue
    if [[ "$(tr '[:upper:]' '[:lower:]' < "$v" | tr -d '[:space:]')" == "0x10de" ]]; then
      return 0
    fi
  done
  return 1
}

is_secure_boot_enabled() {
  local efivar last_byte
  for efivar in /sys/firmware/efi/efivars/SecureBoot-*; do
    [[ -r "$efivar" ]] || continue
    last_byte="$(od -An -t u1 "$efivar" 2>/dev/null | awk '{print $NF}')"
    if [[ "$last_byte" == "1" ]]; then
      return 0
    fi
    if [[ "$last_byte" == "0" ]]; then
      return 1
    fi
  done
  if command -v mokutil >/dev/null 2>&1; then
    if mokutil --sb-state 2>/dev/null | grep -qi "SecureBoot enabled"; then
      return 0
    fi
  fi
  return 1
}

is_mok_enrolled() {
  local der="${1:-/var/lib/shim-signed/mok/MOK.der}"
  [[ -r "$der" ]] || return 1
  command -v mokutil >/dev/null 2>&1 || return 1
  mokutil --test-key "$der" 2>&1 | grep -qi "is already enrolled"
}

find_module_signer() {
  local rel="$1" kb="${2:-}"
  if command -v kmodsign >/dev/null 2>&1; then
    printf 'kmodsign:%s\n' "$(command -v kmodsign)"
    return 0
  fi
  local cand
  for cand in \
    "${kb:+$kb/scripts/sign-file}" \
    "/lib/modules/$rel/build/scripts/sign-file" \
    "/usr/src/linux-headers-$rel/scripts/sign-file"; do
    [[ -n "$cand" && -x "$cand" ]] || continue
    printf 'sign-file:%s\n' "$cand"
    return 0
  done
  return 1
}

sign_module_with_key() {
  local signer_spec="$1" hash_alg="$2" priv="$3" pub="$4" ko="$5"
  local kind="${signer_spec%%:*}" bin="${signer_spec#*:}"
  if [[ "$kind" == "kmodsign" ]]; then
    "$bin" "$hash_alg" "$priv" "$pub" "$ko"
  else
    "$bin" "$hash_alg" "$priv" "$pub" "$ko"
  fi
}

target_kernel="$(uname -r)"
kernel_source="${N1X_KERNEL_SOURCE:-}"
symvers_file="${N1X_KERNEL_SYMVERS:-}"
prebuilt_source="${N1X_PREBUILT_TAR:-}"
prebuilt_sha256="${N1X_PREBUILT_SHA256:-}"
export_prebuilt=""
force_source=0
check_only=0

while (($#)); do
  case "$1" in
    --kernel) target_kernel="${2:?}"; shift 2 ;;
    --kernel-source) kernel_source="${2:?}"; shift 2 ;;
    --symvers) symvers_file="${2:?}"; shift 2 ;;
    --prebuilt-tar) prebuilt_source="${2:?}"; shift 2 ;;
    --prebuilt-sha256) prebuilt_sha256="${2:?}"; shift 2 ;;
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
has_nvidia_pci || fail "No NVIDIA PCI GPU (vendor 0x10de) detected on this ARM64 host."

sb_state="disabled"
if is_secure_boot_enabled; then
  sb_state="enabled"
fi

if [[ $check_only -eq 1 ]]; then
  mod_ver="$(modinfo -k "$target_kernel" -F version nvidia 2>/dev/null || true)"
  pkg_ver="$(dpkg-query -W -f='${Version}' "nvidia-utils-$UBUNTU_SERIES" 2>/dev/null || true)"
  live_ver="$(cat /sys/module/nvidia/version 2>/dev/null || true)"
  printf 'kernel=%s\nnvidia_pci=0x10de\nsecure_boot=%s\nmodule_on_disk=%s\nrunning_module=%s\nubuntu_userspace=%s\n' \
    "$target_kernel" "$sb_state" "${mod_ver:-missing}" "${live_ver:-unloaded}" "${pkg_ver:-missing}"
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

echo "=== 0. Preflight hardware, /boot free space, UEFI Secure Boot, and kernel build/prebuilt availability ==="
boot_free_kib="$(df -Pk /boot 2>/dev/null | awk 'NR==2 {print $4}')"
[[ "${boot_free_kib:-0}" =~ ^[0-9]+$ && "$boot_free_kib" -ge "$MIN_BOOT_FREE_KIB" ]] \
  || fail "/boot has only ${boot_free_kib:-0} KiB free; at least $((MIN_BOOT_FREE_KIB / 1024)) MiB is required before rebuilding initrd."

mok_priv="/var/lib/shim-signed/mok/MOK.priv"
mok_der="/var/lib/shim-signed/mok/MOK.der"
require_mok_signing=0
if [[ "$sb_state" == "enabled" ]]; then
  if [[ -r "$mok_priv" && -r "$mok_der" ]] && is_mok_enrolled "$mok_der"; then
    require_mok_signing=1
    echo "UEFI Secure Boot is enabled; enrolled MOK key at $mok_der will sign staged NVIDIA modules."
  else
    fail "UEFI Secure Boot is enabled, and no enrolled local MOK signing key was found at $mok_der. Disable Secure Boot validation ('sudo mokutil --disable-validation') or enroll a MOK key before upgrading kernel modules."
  fi
fi

# Locate kernel build / source tree when available before touching any NVIDIA APT package.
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

if [[ -n "$prebuilt_source" && "$prebuilt_source" =~ ^http:// ]]; then
  fail "Plain HTTP --prebuilt-tar URLs are prohibited; use https:// or a local file path."
fi

default_prebuilt_url=""
default_prebuilt_sha=""
prebuilt_supports_kernel=0
if [[ -f "$DRIVER_JSON" ]]; then
  read -r default_prebuilt_url default_prebuilt_sha prebuilt_supports_kernel < <(python3 - "$DRIVER_JSON" "$target_kernel" <<'PY'
import json, sys
d = json.load(open(sys.argv[1]))
kern = sys.argv[2]
url = d.get("prebuiltModulesUrl", "")
sha = d.get("prebuiltModulesSha256", "")
sup = "1" if kern in (d.get("supportedKernels") or []) else "0"
print(url, sha, sup)
PY
  )
fi

have_local_kbuild=0
if [[ -d "/lib/modules/$target_kernel/build" && -f "/lib/modules/$target_kernel/build/.config" && -f "/lib/modules/$target_kernel/build/Module.symvers" ]]; then
  have_local_kbuild=1
elif [[ -n "$kernel_source" && -d "$kernel_source" && -n "$symvers_file" && -f "$symvers_file" ]]; then
  have_local_kbuild=1
fi

can_use_prebuilt=0
if [[ $force_source -eq 0 && $have_local_kbuild -eq 0 ]]; then
  if [[ -n "$prebuilt_source" ]]; then
    if [[ "$prebuilt_source" =~ ^https:// ]]; then
      if [[ "$prebuilt_source" == "$default_prebuilt_url" && -z "$prebuilt_sha256" ]]; then
        prebuilt_sha256="$default_prebuilt_sha"
      fi
      [[ "$prebuilt_sha256" =~ ^[a-f0-9]{64}$ ]] \
        || fail "Custom https:// --prebuilt-tar requires a 64-hex-char --prebuilt-sha256 digest."
    else
      [[ -f "$prebuilt_source" ]] || fail "--prebuilt-tar file does not exist: $prebuilt_source"
    fi
    can_use_prebuilt=1
  elif [[ $prebuilt_supports_kernel -eq 1 && -n "$default_prebuilt_url" && "$default_prebuilt_sha" =~ ^[a-f0-9]{64}$ ]]; then
    prebuilt_source="$default_prebuilt_url"
    prebuilt_sha256="$default_prebuilt_sha"
    can_use_prebuilt=1
  fi
fi

apt_updated=0
if [[ $have_local_kbuild -eq 0 && $can_use_prebuilt -eq 0 ]]; then
  echo "No local kernel headers or prebuilt bundle for $target_kernel; checking APT for linux-headers-$target_kernel..."
  apt-get update -q
  apt_updated=1
  if apt-cache show "linux-headers-$target_kernel" >/dev/null 2>&1; then
    DEBIAN_FRONTEND=noninteractive apt-get install -y "linux-headers-$target_kernel"
  fi
  if [[ -d "/lib/modules/$target_kernel/build" && -f "/lib/modules/$target_kernel/build/.config" && -f "/lib/modules/$target_kernel/build/Module.symvers" ]]; then
    have_local_kbuild=1
  else
    fail "Cannot build or fetch NVIDIA $TARGET_VERSION modules for kernel '$target_kernel': linux-headers-$target_kernel is unavailable and no prebuilt bundle matches '$target_kernel'. Aborting before modifying Ubuntu NVIDIA packages."
  fi
fi

if [[ $require_mok_signing -eq 1 ]]; then
  find_module_signer "$target_kernel" >/dev/null \
    || fail "UEFI Secure Boot is enabled, and neither 'kmodsign' nor 'sign-file' is installed (install sbsigntool/kmodsign or linux-headers-$target_kernel)."
fi

work="$(mktemp -d /tmp/hp-os-n1x-nv620.XXXXXX)"
trap 'rm -rf "$work"' EXIT

echo "=== 1. Ensure Ubuntu NVIDIA $TARGET_VERSION userspace & firmware packages ==="
rm -f /etc/apt/preferences.d/n1x-nvidia
held_pkgs="$(apt-mark showhold 2>/dev/null | grep -E '^(libnvidia|nvidia|xserver-xorg-video-nvidia|libxnvctrl|n1x-nvidia)' || true)"
if [[ -n "$held_pkgs" ]]; then
  # shellcheck disable=SC2086
  apt-mark unhold $held_pkgs >/dev/null || true
fi

pkg_ver="$(dpkg-query -W -f='${Version}' "nvidia-utils-$UBUNTU_SERIES" 2>/dev/null || true)"
if [[ "$pkg_ver" != "$TARGET_VERSION"* ]]; then
  [[ $apt_updated -eq 1 ]] || apt-get update -q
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
if [[ $can_use_prebuilt -eq 1 ]]; then
  echo "=== 2. Fetch and verify prebuilt NVIDIA $TARGET_VERSION modules for $target_kernel ==="
  archive="$work/prebuilt-archive"
  if [[ "$prebuilt_source" =~ ^https:// ]]; then
    curl --fail --location --proto '=https' --tlsv1.2 -sS "$prebuilt_source" -o "$archive"
  else
    cp "$prebuilt_source" "$archive"
  fi
  if [[ -n "$prebuilt_sha256" ]]; then
    actual_sha="$(sha256sum "$archive" | awk '{print $1}')"
    [[ "$actual_sha" == "$prebuilt_sha256" ]] || fail "Prebuilt archive SHA-256 mismatch ($actual_sha != $prebuilt_sha256)"
  fi
  mkdir -p "$work/prebuilt-extract"
  python3 - "$archive" "$work/prebuilt-extract" <<'PY'
import pathlib, stat, sys, tarfile, zipfile

arc = pathlib.Path(sys.argv[1])
out = pathlib.Path(sys.argv[2]).resolve()

if zipfile.is_zipfile(arc):
    with zipfile.ZipFile(arc) as zf:
        for info in zf.infolist():
            rel = pathlib.PurePosixPath(info.filename)
            if rel.is_absolute() or ".." in rel.parts:
                raise SystemExit(f"Unsafe zip member path: {info.filename}")
            mode = (info.external_attr >> 16) & 0xFFFF
            if mode and stat.S_ISLNK(mode):
                raise SystemExit(f"Symlink zip member rejected: {info.filename}")
            dest = (out / pathlib.Path(*rel.parts)).resolve()
            if dest != out and out not in dest.parents:
                raise SystemExit(f"Zip path traversal rejected: {info.filename}")
        zf.extractall(out)
else:
    with tarfile.open(arc) as tf:
        tf.extractall(out, filter="data")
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
      if [[ $require_mok_signing -eq 0 && -f "$kb/certs/signing_key.pem" && -f "$kb/certs/signing_key.x509" && -x "$kb/scripts/sign-file" ]]; then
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

if [[ $require_mok_signing -eq 1 ]]; then
  signer_spec="$(find_module_signer "$target_kernel" "$work/kbuild-$target_kernel")"
  sig_hash="$(sed -n 's/^CONFIG_MODULE_SIG_HASH="\(.*\)"/\1/p' "/boot/config-$target_kernel")"
  for ko in "$stage_modules_dir/"*.ko; do
    [[ -f "$ko" ]] || continue
    sign_module_with_key "$signer_spec" "${sig_hash:-sha512}" "$mok_priv" "$mok_der" "$ko"
  done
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
install -d -m 0755 /etc/modprobe.d /usr/lib/modprobe.d
for mp_conf in /etc/modprobe.d/n1x-nvidia-unified-memory.conf /usr/lib/modprobe.d/n1x-nvidia-unified-memory.conf; do
  cat > "$mp_conf" <<'EOF'
# Return freed CUDA / unified LPDDR5X GPU pages immediately to Linux instead of
# trapping tens of GiB in NVIDIA driver system memory pools (Omarchy 4.6 GB10/N1X).
options nvidia NVreg_EnableSystemMemoryPools=0
EOF
  chmod 0644 "$mp_conf"
done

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
