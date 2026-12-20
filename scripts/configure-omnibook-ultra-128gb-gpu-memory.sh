#!/usr/bin/env bash
# Inspect, back up, and configure UEFI unified GPU/system memory reservation
# (EXPOSED_DISP_FRM) on a 128 GB HP OmniBook Ultra (NVIDIA RTX Spark N1X / GB20B),
# recording the factory backup and declarative Home Manager / Nix settings in a
# machine branch of the simon-hp-os repository.
set -euo pipefail

EFIVAR_NAME="EXPOSED_DISP_FRM-4b086294-0740-4f71-a7b5-85a329c7ec5f"
DEFAULT_TARGET_MIB=4096
DEFAULT_REPO_URL="https://github.com/jonathanwilner/simon-hp-os.git"
DEFAULT_BASE_BRANCH="omnibook-ultra-128gb-n1x"

usage() {
  cat <<'EOF'
Usage:
  sudo bash configure-omnibook-ultra-128gb-gpu-memory.sh [OPTIONS]

Inspect the NVIDIA N1X UEFI display-memory reservation (EXPOSED_DISP_FRM),
Linux MemTotal, and CUDA visible unified memory on a 128 GB HP OmniBook Ultra.
When the machine still uses the factory 62.50 GiB (64,000 MiB) Windows display
carveout, report the exact current and target values, prompt Y/N, back up the
original EFI variable in /var/lib/hp-os-n1x-memory and in a machine branch of
the simon-hp-os Git + Home Manager/Nix tree, and set EXPOSED_DISP_FRM to
4.00 GiB (4,096 MiB) so Linux and CUDA gain ~117.8 GiB after reboot.

Options:
  --check                  Inspect firmware and memory only; make no changes.
  --restore                Restore the backed-up factory EXPOSED_DISP_FRM value.
  --yes                    Confirm Y non-interactively.
  --target-mib <MiB>       Target display reservation in MiB (default: 4096).
  --checkout <PATH>        Path to the simon-hp-os Git checkout
                           (default: containing repo or ~<sudo_user>/src/simon-hp-os).
  --git-branch <BRANCH>    Machine branch name to create/use in simon-hp-os
                           (default: machine/<hostname>-n1x-128gb).
  --repo-url <URL>         Clone URL if --checkout does not exist yet
                           (default: https://github.com/jonathanwilner/simon-hp-os.git).
  --base-branch <BRANCH>   Upstream branch to clone if bootstrapping checkout
                           (default: omnibook-ultra-128gb-n1x).
  --user <USERNAME>        Non-root desktop user owning the Git/Home Manager tree
                           (default: $SUDO_USER).
  --hostname <NAME>        Override machine hostname slug used in Git backup paths.
  --allow-non-128gb        Allow execution on N1X systems with <96 GiB total RAM.
  --force-unknown-platform Allow execution when ACPI/PCI N1X markers are absent.
  --force-unknown-marker   Preserve an unrecognized 16-byte OEM layout descriptor.
  -h, --help               Show this help text.
EOF
}

fail() {
  printf 'n1x-gpu-memory: ERROR: %s\n' "$*" >&2
  exit 1
}

info() {
  printf 'n1x-gpu-memory: %s\n' "$*"
}

mode="apply"
assume_yes=false
target_mib="$DEFAULT_TARGET_MIB"
checkout_arg=""
git_branch_arg=""
repo_url="${HPOS_N1X_REPO_URL:-$DEFAULT_REPO_URL}"
base_branch="${HPOS_N1X_BASE_BRANCH:-$DEFAULT_BASE_BRANCH}"
user_arg=""
hostname_arg=""
allow_non_128gb=false
force_unknown_platform=false
force_unknown_marker=false

while (($#)); do
  case "$1" in
    --check|--status)
      mode="check"
      shift
      ;;
    --restore)
      mode="restore"
      shift
      ;;
    --yes|-y)
      assume_yes=true
      shift
      ;;
    --target-mib)
      (($# >= 2)) || fail "--target-mib requires an integer MiB value"
      target_mib="$2"
      shift 2
      ;;
    --checkout)
      (($# >= 2)) || fail "--checkout requires a path"
      checkout_arg="$2"
      shift 2
      ;;
    --git-branch)
      (($# >= 2)) || fail "--git-branch requires a branch name"
      git_branch_arg="$2"
      shift 2
      ;;
    --repo-url)
      (($# >= 2)) || fail "--repo-url requires a repository URL"
      repo_url="$2"
      shift 2
      ;;
    --base-branch)
      (($# >= 2)) || fail "--base-branch requires a branch name"
      base_branch="$2"
      shift 2
      ;;
    --user)
      (($# >= 2)) || fail "--user requires a username"
      user_arg="$2"
      shift 2
      ;;
    --hostname)
      (($# >= 2)) || fail "--hostname requires a hostname"
      hostname_arg="$2"
      shift 2
      ;;
    --allow-non-128gb)
      allow_non_128gb=true
      shift
      ;;
    --force-unknown-platform)
      force_unknown_platform=true
      shift
      ;;
    --force-unknown-marker)
      force_unknown_marker=true
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      fail "Unknown argument: $1 (run with --help for usage)"
      ;;
  esac
done

[[ "$target_mib" =~ ^[0-9]+$ ]] || fail "--target-mib must be a positive integer in MiB"
(( target_mib >= 512 && target_mib <= 65536 )) || fail "--target-mib must be between 512 and 65536 MiB"

for cmd in python3 git dd cmp; do
  command -v "$cmd" >/dev/null 2>&1 || fail "Missing required command: $cmd"
done

sysroot="${HPOS_N1X_SYSROOT:-}"
efivars_dir="${HPOS_N1X_EFIVARS_DIR:-${sysroot}/sys/firmware/efi/efivars}"
efivar_path="${efivars_dir}/${EFIVAR_NAME}"
meminfo_path="${HPOS_N1X_MEMINFO:-${sysroot}/proc/meminfo}"
cmdline_path="${HPOS_N1X_CMDLINE:-${sysroot}/proc/cmdline}"
state_root="${HPOS_N1X_STATE_DIR:-${sysroot}/var/lib/hp-os-n1x-memory}"
arch="${HPOS_N1X_ARCH:-$(uname -m)}"
is_root=false
if [[ "${HPOS_N1X_TEST_ALLOW_NONROOT:-0}" == "1" || "${EUID:-$(id -u)}" -eq 0 ]]; then
  is_root=true
fi

if [[ "$mode" != "check" && "$is_root" != "true" ]]; then
  fail "Run with sudo so efivarfs immutable flags and /var/lib/hp-os-n1x-memory backups can be managed."
fi

resolve_target_user() {
  if [[ -n "$user_arg" ]]; then
    printf '%s\n' "$user_arg"
    return 0
  fi
  if [[ -n "${SUDO_USER:-}" && "${SUDO_USER}" != "root" ]]; then
    printf '%s\n' "$SUDO_USER"
    return 0
  fi
  if [[ "${HPOS_N1X_TEST_ALLOW_NONROOT:-0}" == "1" ]]; then
    id -un
    return 0
  fi
  local logname_user
  logname_user="$(logname 2>/dev/null || true)"
  if [[ -n "$logname_user" && "$logname_user" != "root" ]]; then
    printf '%s\n' "$logname_user"
    return 0
  fi
  printf '%s\n' ""
}

target_user="$(resolve_target_user)"
if [[ "$mode" != "check" ]]; then
  [[ -n "$target_user" && "$target_user" != "root" ]] || fail "Specify the non-root desktop user via sudo (SUDO_USER) or --user <username>."
fi

resolve_user_home() {
  local uname="$1"
  if [[ -n "${HPOS_N1X_USER_HOME:-}" ]]; then
    printf '%s\n' "$HPOS_N1X_USER_HOME"
    return 0
  fi
  if [[ -z "$uname" ]]; then
    printf '%s\n' "${HOME:-/root}"
    return 0
  fi
  local entry
  entry="$(getent passwd "$uname" 2>/dev/null || true)"
  [[ -n "$entry" ]] || fail "Unknown desktop user: $uname"
  printf '%s\n' "$entry" | cut -d: -f6
}

target_home="$(resolve_user_home "$target_user")"

run_as_target_user() {
  if [[ "${HPOS_N1X_TEST_ALLOW_NONROOT:-0}" == "1" || "${EUID:-$(id -u)}" -ne 0 ]]; then
    HOME="$target_home" "$@"
  elif command -v runuser >/dev/null 2>&1; then
    runuser -u "$target_user" -- env HOME="$target_home" "$@"
  else
    sudo -u "$target_user" -H -- "$@"
  fi
}

raw_host="${hostname_arg:-$(hostname -s 2>/dev/null || uname -n)}"
host_slug="$(printf '%s' "$raw_host" | tr '[:upper:]' '[:lower:]' | sed -E 's/[^a-z0-9._-]+/-/g; s/^-+//; s/-+$//')"
[[ -n "$host_slug" ]] || host_slug="omnibook-ultra-128gb"

script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
resolve_checkout_path() {
  if [[ -n "$checkout_arg" ]]; then
    realpath -m -- "$checkout_arg"
    return 0
  fi
  local repo_top
  repo_top="$(git -C "$script_dir" rev-parse --show-toplevel 2>/dev/null || true)"
  if [[ -n "$repo_top" && -f "$repo_top/goran/installer/simon-home.nix" ]]; then
    printf '%s\n' "$repo_top"
    return 0
  fi
  printf '%s\n' "${target_home}/src/simon-hp-os"
}

checkout_path="$(resolve_checkout_path)"
machine_branch="${git_branch_arg:-machine/${host_slug}-n1x-128gb}"

[[ "$arch" == "aarch64" || "$force_unknown_platform" == "true" ]] || \
  fail "Detected CPU architecture '$arch'. This tool targets ARM64 (aarch64) NVIDIA N1X systems."

[[ -f "$meminfo_path" ]] || fail "Cannot read memory map at $meminfo_path"
[[ -e "$efivar_path" ]] || fail "UEFI variable not found: $efivar_path (ensure booted in UEFI mode on NVIDIA N1X firmware with efivarfs mounted)."
[[ -r "$efivar_path" ]] || fail "Cannot read $efivar_path (re-run with sudo)."

inspect_json="$(python3 - "$sysroot" "$efivar_path" "$meminfo_path" "$cmdline_path" "$target_mib" "${HPOS_N1X_TEST_SKIP_CUDA:-0}" "$state_root" <<'PY'
import ctypes
import glob
import hashlib
import json
import os
import re
import struct
import sys

sysroot, efivar_path, meminfo_path, cmdline_path, target_mib_s, skip_cuda, state_root = sys.argv[1:8]
target_mib = int(target_mib_s)

def read_first_line(p: str) -> str:
    try:
        with open(p, "r", encoding="utf-8", errors="replace") as fh:
            return fh.readline().strip()
    except OSError:
        return ""

dmi_base = os.path.join(sysroot or "/", "sys/class/dmi/id")
sys_vendor = read_first_line(os.path.join(dmi_base, "sys_vendor"))
product_name = read_first_line(os.path.join(dmi_base, "product_name"))
bios_version = read_first_line(os.path.join(dmi_base, "bios_version"))
bios_date = read_first_line(os.path.join(dmi_base, "bios_date"))
nvidia_version = read_first_line(os.path.join(sysroot or "/", "sys/module/nvidia/version"))

acpi_glob = glob.glob(os.path.join(sysroot or "/", "sys/bus/acpi/devices/NVDA0200*"))
has_acpi_n1x = len(acpi_glob) > 0

has_pci_n1x = False
for pdir in glob.glob(os.path.join(sysroot or "/", "sys/bus/pci/devices/*")):
    v = read_first_line(os.path.join(pdir, "vendor")).lower()
    d = read_first_line(os.path.join(pdir, "device")).lower()
    if v == "0x10de" and d == "0x2e06":
        has_pci_n1x = True
        break

is_omnibook = "omnibook" in product_name.lower()

mem_kb = {}
with open(meminfo_path, "r", encoding="utf-8", errors="replace") as fh:
    for line in fh:
        m = re.match(r"^([A-Za-z0-9_()]+):\s+(\d+)\s*kB", line)
        if m:
            mem_kb[m.group(1)] = int(m.group(2))

mem_total_kb = mem_kb.get("MemTotal", 0)
mem_avail_kb = mem_kb.get("MemAvailable", 0)
swap_total_kb = mem_kb.get("SwapTotal", 0)
mem_total_gib = mem_total_kb / (1024.0 * 1024.0)
mem_avail_gib = mem_avail_kb / (1024.0 * 1024.0)
swap_total_gib = swap_total_kb / (1024.0 * 1024.0)

cmdline = read_first_line(cmdline_path)
crashkernel = ""
for tok in cmdline.split():
    if tok.startswith("crashkernel="):
        crashkernel = tok.split("=", 1)[1]
        break

with open(efivar_path, "rb") as fh:
    raw = fh.read()

if len(raw) != 25:
    raise SystemExit(f"Expected 25-byte EXPOSED_DISP_FRM variable, read {len(raw)} bytes")

attrs_le = struct.unpack("<I", raw[0:4])[0]
current_mib = struct.unpack("<I", raw[4:8])[0]
layout_marker = raw[8:24]
apply_flag = raw[24]
raw_sha256 = hashlib.sha256(raw).hexdigest()
raw_hex = " ".join(f"{b:02x}" for b in raw)

known_marker = (
    layout_marker[0:3] == b"\x00\x00\x00"
    and layout_marker[3] in (0x20, 0x40)
    and layout_marker[4:12] == b"\x00" * 8
    and layout_marker[12:16] == b"\x01\x00\x00\x00"
)

current_gib = current_mib / 1024.0
target_gib = target_mib / 1024.0
factory_backup_gib = 0.0
factory_backup_path = os.path.join(state_root, "factory-original.efivar")
if os.path.isfile(factory_backup_path):
    try:
        fb = open(factory_backup_path, "rb").read()
        if len(fb) == 25:
            factory_backup_gib = struct.unpack("<I", fb[4:8])[0] / 1024.0
    except OSError:
        pass
staged_128gb_gib = 62.5 if (current_mib == target_mib and apply_flag == 1 and mem_total_gib >= 50.0) else 0.0
estimated_total_physical_gib = mem_total_gib + max(current_gib, factory_backup_gib, staged_128gb_gib)

cuda_mem_bytes = None
cuda_error = None
if skip_cuda != "1" and not sysroot:
    try:
        libcuda = ctypes.CDLL("libcuda.so.1")
        if libcuda.cuInit(0) == 0:
            dev = ctypes.c_int(0)
            if libcuda.cuDeviceGet(ctypes.byref(dev), 0) == 0:
                total = ctypes.c_size_t(0)
                fn = getattr(libcuda, "cuDeviceTotalMem_v2", None) or getattr(libcuda, "cuDeviceTotalMem")
                if fn(ctypes.byref(total), dev.value) == 0:
                    cuda_mem_bytes = int(total.value)
    except OSError:
        cuda_error = "libcuda.so.1 not loaded"
    except Exception as exc:
        cuda_error = str(exc)

projected_linux_gib = max(0.0, mem_total_gib + (current_gib - target_gib))

if current_mib == target_mib:
    if mem_total_gib >= 110.0:
        state = "already_active"
    else:
        state = "staged_pending_reboot"
else:
    state = "needs_change"

print(json.dumps({
    "sys_vendor": sys_vendor,
    "product_name": product_name,
    "bios_version": bios_version,
    "bios_date": bios_date,
    "nvidia_version": nvidia_version,
    "has_acpi_n1x": has_acpi_n1x,
    "has_pci_n1x": has_pci_n1x,
    "is_omnibook": is_omnibook,
    "mem_total_kb": mem_total_kb,
    "mem_total_gib": round(mem_total_gib, 2),
    "mem_avail_gib": round(mem_avail_gib, 2),
    "swap_total_gib": round(swap_total_gib, 2),
    "crashkernel": crashkernel,
    "attrs_le": attrs_le,
    "current_mib": current_mib,
    "current_gib": round(current_gib, 2),
    "target_mib": target_mib,
    "target_gib": round(target_gib, 2),
    "apply_flag": apply_flag,
    "known_marker": known_marker,
    "marker_variant_hex": f"0x{layout_marker[3]:02x}",
    "raw_sha256": raw_sha256,
    "raw_hex": raw_hex,
    "estimated_total_physical_gib": round(estimated_total_physical_gib, 2),
    "projected_linux_gib": round(projected_linux_gib, 2),
    "cuda_mem_gib": round(cuda_mem_bytes / (1024.0 ** 3), 2) if cuda_mem_bytes is not None else None,
    "cuda_error": cuda_error,
    "state": state,
}))
PY
)"

eval "$(python3 - "$inspect_json" <<'PY'
import json, shlex, sys
d = json.loads(sys.argv[1])
for k, v in d.items():
    if isinstance(v, bool):
        val = "true" if v else "false"
    elif v is None:
        val = ""
    else:
        val = str(v)
    print(f"insp_{k}={shlex.quote(val)}")
PY
)"

printf '\n=== HP OmniBook Ultra 128 GB (NVIDIA N1X) Firmware & Unified Memory Audit ===\n'
printf '  Host / User         : %s (desktop user: %s)\n' "$raw_host" "${target_user:-n/a}"
printf '  DMI System          : %s %s\n' "${insp_sys_vendor:-Unknown}" "${insp_product_name:-Unknown}"
printf '  BIOS Version / Date : %s (%s)\n' "${insp_bios_version:-Unknown}" "${insp_bios_date:-Unknown}"
printf '  N1X Platform Match  : ACPI NVDA0200=%s | PCI 10de:2e06=%s\n' "$insp_has_acpi_n1x" "$insp_has_pci_n1x"
printf '  NVIDIA Kernel Driver: %s\n' "${insp_nvidia_version:-not loaded}"
printf '  UEFI Variable       : %s\n' "$efivar_path"
printf '  Current Reservation : %s MiB (%s GiB) [marker=%s, flag=0x%02x]\n' \
  "$insp_current_mib" "$insp_current_gib" "$insp_marker_variant_hex" "$insp_apply_flag"
printf '  Current EFI Hex     : %s\n' "$insp_raw_hex"
printf '  Current EFI SHA-256 : %s\n' "$insp_raw_sha256"
printf '  Linux MemTotal      : %s GiB (%s kB, MemAvailable=%s GiB, Swap=%s GiB)\n' \
  "$insp_mem_total_gib" "$insp_mem_total_kb" "$insp_mem_avail_gib" "$insp_swap_total_gib"
if [[ -n "$insp_cuda_mem_gib" ]]; then
  printf '  CUDA Visible Memory : %s GiB (cuDeviceTotalMem_v2)\n' "$insp_cuda_mem_gib"
else
  printf '  CUDA Visible Memory : unavailable (%s)\n' "${insp_cuda_error:-skipped}"
fi
if [[ -n "$insp_crashkernel" ]]; then
  printf '  Kernel crashkernel  : %s\n' "$insp_crashkernel"
fi
printf '  Target Reservation  : %s MiB (%s GiB)\n' "$insp_target_mib" "$insp_target_gib"
printf '  Git Checkout / Br.  : %s (branch: %s)\n\n' "$checkout_path" "$machine_branch"

if [[ "$insp_has_acpi_n1x" != "true" && "$insp_has_pci_n1x" != "true" && "$force_unknown_platform" != "true" ]]; then
  fail "NVIDIA N1X hardware markers (ACPI NVDA0200 / PCI 10de:2e06) were not detected. Refusing to touch UEFI variables."
fi

if [[ "$insp_attrs_le" != "7" ]]; then
  fail "Unexpected UEFI attribute header ($insp_attrs_le, expected 7 = NV|BS|RT). Refusing to modify EXPOSED_DISP_FRM."
fi

if [[ "$insp_known_marker" != "true" && "$force_unknown_marker" != "true" ]]; then
  fail "Unrecognized 16-byte OEM layout descriptor in EXPOSED_DISP_FRM. Pass --force-unknown-marker only after manual verification."
fi

is_128gb_class="$(python3 -c 'import sys; print("true" if float(sys.argv[1]) >= 96.0 else "false")' "$insp_estimated_total_physical_gib")"
if [[ "$is_128gb_class" != "true" && "$allow_non_128gb" != "true" ]]; then
  fail "Estimated physical unified RAM is ${insp_estimated_total_physical_gib} GiB (< 96 GiB). This configuration targets 128 GB OmniBook Ultra units (pass --allow-non-128gb to override)."
fi

write_efivar_atomic() {
  local payload_file="$1"
  local rollback_file="$2"
  local had_immutable=false

  if command -v lsattr >/dev/null 2>&1 && lsattr "$efivar_path" 2>/dev/null | awk '{print $1}' | grep -q 'i'; then
    had_immutable=true
  fi
  if command -v chattr >/dev/null 2>&1; then
    chattr -i "$efivar_path" 2>/dev/null || true
  fi

  if ! dd if="$payload_file" of="$efivar_path" bs=25 count=1 conv=notrunc status=none; then
    if [[ -n "$rollback_file" && -f "$rollback_file" ]]; then
      dd if="$rollback_file" of="$efivar_path" bs=25 count=1 conv=notrunc status=none || true
    fi
    if [[ "$had_immutable" == "true" ]] && command -v chattr >/dev/null 2>&1; then
      chattr +i "$efivar_path" 2>/dev/null || true
    fi
    fail "Atomic 25-byte write to $efivar_path failed (is efivarfs mounted read-write?)."
  fi

  if command -v chattr >/dev/null 2>&1; then
    chattr +i "$efivar_path" 2>/dev/null || true
  fi

  if ! cmp -s "$payload_file" "$efivar_path"; then
    if [[ -n "$rollback_file" && -f "$rollback_file" ]]; then
      command -v chattr >/dev/null 2>&1 && chattr -i "$efivar_path" 2>/dev/null || true
      dd if="$rollback_file" of="$efivar_path" bs=25 count=1 conv=notrunc status=none || true
      command -v chattr >/dev/null 2>&1 && chattr +i "$efivar_path" 2>/dev/null || true
    fi
    fail "Post-write verification (cmp) failed on $efivar_path; original bytes were restored."
  fi
}

ensure_simon_checkout_and_branch() {
  if [[ ! -d "$checkout_path/.git" && ! -f "$checkout_path/.git" ]]; then
    info "Bootstrapping simon-hp-os checkout at $checkout_path from $repo_url (branch: $base_branch)..."
    run_as_target_user mkdir -p "$(dirname -- "$checkout_path")"
    if ! run_as_target_user git clone --branch "$base_branch" -- "$repo_url" "$checkout_path"; then
      info "Branch '$base_branch' not yet fetched directly; cloning default branch from $repo_url..."
      run_as_target_user git clone -- "$repo_url" "$checkout_path"
    fi
  fi

  local top
  top="$(run_as_target_user git -C "$checkout_path" rev-parse --show-toplevel 2>/dev/null || true)"
  [[ "$top" == "$checkout_path" ]] || fail "Path $checkout_path is not a Git repository root."

  local cur_branch
  cur_branch="$(run_as_target_user git -C "$checkout_path" symbolic-ref --short -q HEAD || true)"
  if [[ "$cur_branch" != "$machine_branch" ]]; then
    if run_as_target_user git -C "$checkout_path" show-ref --verify --quiet "refs/heads/$machine_branch"; then
      run_as_target_user git -C "$checkout_path" switch "$machine_branch"
    else
      run_as_target_user git -C "$checkout_path" switch -c "$machine_branch"
    fi
  fi
}

commit_git_changes() {
  local commit_msg="$1"
  shift
  run_as_target_user git -C "$checkout_path" add -- "$@"
  if run_as_target_user git -C "$checkout_path" diff --cached --quiet; then
    info "Git tree already matches target backup and Nix configuration."
    return 0
  fi
  local git_name git_email
  git_name="$(run_as_target_user git -C "$checkout_path" config user.name || true)"
  git_email="$(run_as_target_user git -C "$checkout_path" config user.email || true)"
  [[ -n "$git_name" ]] || git_name="${target_user} (${raw_host})"
  [[ -n "$git_email" ]] || git_email="${target_user}@${host_slug}.local"
  run_as_target_user git -C "$checkout_path" \
    -c user.name="$git_name" \
    -c user.email="$git_email" \
    -c commit.gpgsign=false \
    commit -m "$commit_msg"
}

if [[ "$mode" == "restore" ]]; then
  factory_backup="${state_root}/factory-original.efivar"
  repo_backup="${checkout_path}/goran/installer/backups/${host_slug}/original-EXPOSED_DISP_FRM.efivar"
  restore_src=""
  if [[ -f "$factory_backup" ]]; then
    restore_src="$factory_backup"
  elif [[ -f "$repo_backup" ]]; then
    restore_src="$repo_backup"
  else
    fail "No factory backup found at $factory_backup or $repo_backup."
  fi

  restore_info="$(python3 - "$restore_src" <<'PY'
import hashlib, struct, sys
raw = open(sys.argv[1], "rb").read()
if len(raw) != 25:
    raise SystemExit(f"Invalid backup length {len(raw)}")
mib = struct.unpack("<I", raw[4:8])[0]
print(f"{mib}|{mib/1024.0:.2f}|{hashlib.sha256(raw).hexdigest()}")
PY
)"
  IFS='|' read -r restore_mib restore_gib restore_sha <<<"$restore_info"

  printf 'STATUS: Factory backup found (%s MiB / %s GiB, sha256=%s).\n' "$restore_mib" "$restore_gib" "$restore_sha"
  if [[ "$assume_yes" != "true" ]]; then
    read -r -p "Restore EXPOSED_DISP_FRM to ${restore_mib} MiB (${restore_gib} GiB) and commit rollback in Git? [y/N]: " reply
    case "$reply" in
      y|Y|yes|YES) ;;
      *) info "Aborted by user. No changes were made."; exit 0 ;;
    esac
  fi

  tmp_pre_restore="$(mktemp)"
  trap 'rm -f -- "$tmp_pre_restore"' EXIT
  cp -- "$efivar_path" "$tmp_pre_restore"

  if [[ -d "$checkout_path/.git" || -f "$checkout_path/.git" ]]; then
    ensure_simon_checkout_and_branch
    machine_nix_rel="goran/installer/n1x-gpu-memory-machine.nix"
    run_as_target_user tee "${checkout_path}/${machine_nix_rel}" >/dev/null <<EOF
# Managed by scripts/configure-omnibook-ultra-128gb-gpu-memory.sh (--restore)
# Host: ${raw_host} (${insp_product_name:-HP OmniBook Ultra})
{
  programs.hp-os-n1x-memory = {
    enable = false;
    targetDisplayReservationMiB = ${restore_mib};
    firmwareBackupSha256 = "${restore_sha}";
  };
}
EOF
    commit_git_changes "Revert ${raw_host} N1X EXPOSED_DISP_FRM to ${restore_mib} MiB factory backup" "$machine_nix_rel"
  fi

  write_efivar_atomic "$restore_src" "$tmp_pre_restore"
  rm -f -- "$tmp_pre_restore"
  trap - EXIT
  printf '\nSUCCESS: Restored EXPOSED_DISP_FRM to %s MiB (%s GiB). Reboot to apply.\n' "$restore_mib" "$restore_gib"
  exit 0
fi

if [[ "$insp_state" == "already_active" ]]; then
  printf 'RESULT: NO CHANGE NEEDED.\n'
  printf 'Firmware EXPOSED_DISP_FRM is already set to %s MiB (%s GiB), and Linux MemTotal is %s GiB.\n' \
    "$insp_current_mib" "$insp_current_gib" "$insp_mem_total_gib"
  exit 0
fi

if [[ "$insp_state" == "staged_pending_reboot" ]]; then
  printf 'RESULT: FIRMWARE ALREADY CONFIGURED (REBOOT PENDING).\n'
  printf 'UEFI EXPOSED_DISP_FRM is already set to %s MiB (%s GiB), while the running kernel still sees %s GiB.\n' \
    "$insp_current_mib" "$insp_current_gib" "$insp_mem_total_gib"
  printf 'Reboot this OmniBook Ultra to activate ~%s GiB of unified memory for Linux and CUDA.\n' \
    "$(python3 -c 'import sys; print(f"{float(sys.argv[1]) + (62.5 - float(sys.argv[2])):.1f}")' "$insp_mem_total_gib" "$insp_target_gib")"
  exit 0
fi

printf 'RESULT: CONFIGURATION CHANGE REQUIRED.\n'
printf '  - Current UEFI EXPOSED_DISP_FRM : %s MiB (%s GiB) — Windows-oriented display carveout\n' \
  "$insp_current_mib" "$insp_current_gib"
printf '  - Current Linux / CUDA RAM      : %s GiB visible out of ~128 GB physical unified LPDDR5X\n' \
  "$insp_mem_total_gib"
printf '  - Proposed UEFI EXPOSED_DISP_FRM: %s MiB (%s GiB) — Goran 128 GB Linux AI configuration\n' \
  "$insp_target_mib" "$insp_target_gib"
printf '  - Projected Linux / CUDA RAM    : ~%s GiB usable unified memory after reboot\n\n' \
  "$insp_projected_linux_gib"

if [[ "$mode" == "check" ]]; then
  printf 'Check-only mode (--check): exiting without modifying firmware or Git.\n'
  exit 0
fi

printf 'When confirmed, this tool will:\n'
printf '  1. Back up the current 25-byte EXPOSED_DISP_FRM variable to %s\n' "$state_root"
printf '  2. Record the backup + Home Manager/Nix config on branch "%s" in %s\n' "$machine_branch" "$checkout_path"
printf '  3. Atomically update EXPOSED_DISP_FRM to %s MiB (%s GiB) and verify bytes with cmp\n\n' \
  "$insp_target_mib" "$insp_target_gib"

if [[ "$assume_yes" != "true" ]]; then
  read -r -p "Apply the ${insp_target_gib} GiB (${insp_target_mib} MiB) configuration now? [y/N]: " confirm
  case "$confirm" in
    y|Y|yes|YES) ;;
    *)
      info "Cancelled by user. Firmware, Git, and Home Manager files remain untouched."
      exit 0
      ;;
  esac
fi

stamp="$(date -u +%Y%m%dT%H%M%SZ)"
backup_dir="${state_root}/backups/${stamp}"
install -d -m 0700 "${state_root}" "${state_root}/backups" "$backup_dir"

orig_bin="${backup_dir}/original.efivar"
target_bin="${backup_dir}/target-${target_mib}MiB.efivar"
cp -- "$efivar_path" "$orig_bin"
chmod 0600 "$orig_bin"

if [[ ! -f "${state_root}/factory-original.efivar" ]]; then
  cp -- "$orig_bin" "${state_root}/factory-original.efivar"
  chmod 0600 "${state_root}/factory-original.efivar"
fi

target_meta="$(python3 - "$orig_bin" "$target_bin" "$target_mib" <<'PY'
import hashlib, json, struct, sys

orig_path, target_path, target_mib_s = sys.argv[1:4]
target_mib = int(target_mib_s)
orig = open(orig_path, "rb").read()
if len(orig) != 25:
    raise SystemExit("Unexpected original efivar length")

target = orig[0:4] + struct.pack("<I", target_mib) + orig[8:24] + b"\x01"
assert len(target) == 25
with open(target_path, "wb") as fh:
    fh.write(target)

print(json.dumps({
    "target_sha256": hashlib.sha256(target).hexdigest(),
    "target_hex": " ".join(f"{b:02x}" for b in target),
}))
PY
)"
chmod 0600 "$target_bin"

target_sha256="$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["target_sha256"])' "$target_meta")"
target_hex="$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["target_hex"])' "$target_meta")"

python3 - "$inspect_json" "${backup_dir}/manifest.json" "$stamp" "$raw_host" "$orig_bin" "$target_bin" "$target_sha256" "$target_hex" <<'PY'
import json, sys
insp = json.loads(sys.argv[1])
out_path, stamp, host, orig_bin, target_bin, target_sha256, target_hex = sys.argv[2:9]
doc = {
    "timestamp_utc": stamp,
    "hostname": host,
    "efivar_name": "EXPOSED_DISP_FRM-4b086294-0740-4f71-a7b5-85a329c7ec5f",
    "system": {
        "vendor": insp["sys_vendor"],
        "product_name": insp["product_name"],
        "bios_version": insp["bios_version"],
        "bios_date": insp["bios_date"],
        "nvidia_driver": insp["nvidia_version"],
        "mem_total_kb_before": insp["mem_total_kb"],
        "mem_total_gib_before": insp["mem_total_gib"],
        "cuda_mem_gib_before": insp["cuda_mem_gib"],
    },
    "original": {
        "reservation_mib": insp["current_mib"],
        "reservation_gib": insp["current_gib"],
        "sha256": insp["raw_sha256"],
        "hex_25b": insp["raw_hex"],
        "root_backup_path": orig_bin,
    },
    "applied": {
        "reservation_mib": insp["target_mib"],
        "reservation_gib": insp["target_gib"],
        "sha256": target_sha256,
        "hex_25b": target_hex,
        "root_payload_path": target_bin,
    },
}
with open(out_path, "w", encoding="utf-8") as fh:
    json.dump(doc, fh, indent=2)
    fh.write("\n")
PY
chmod 0600 "${backup_dir}/manifest.json"

ensure_simon_checkout_and_branch

repo_backup_dir_rel="goran/installer/backups/${host_slug}"
repo_orig_bin_rel="${repo_backup_dir_rel}/original-EXPOSED_DISP_FRM.efivar"
repo_orig_hex_rel="${repo_backup_dir_rel}/original-EXPOSED_DISP_FRM.hex"
repo_manifest_rel="${repo_backup_dir_rel}/manifest.json"
machine_nix_rel="goran/installer/n1x-gpu-memory-machine.nix"

run_as_target_user mkdir -p "${checkout_path}/${repo_backup_dir_rel}" "${checkout_path}/goran/installer"

if [[ ! -f "${checkout_path}/${repo_orig_bin_rel}" ]]; then
  run_as_target_user tee "${checkout_path}/${repo_orig_bin_rel}" >/dev/null < "$orig_bin"
fi

run_as_target_user tee "${checkout_path}/${repo_orig_hex_rel}" >/dev/null <<EOF
# Factory UEFI EXPOSED_DISP_FRM-4b086294-0740-4f71-a7b5-85a329c7ec5f backup
# Host: ${raw_host} (${insp_sys_vendor:-HP} ${insp_product_name:-OmniBook Ultra})
# BIOS: ${insp_bios_version:-unknown} (${insp_bios_date:-unknown})
# Captured UTC: ${stamp}
# Reservation: ${insp_current_mib} MiB (${insp_current_gib} GiB)
# SHA-256: ${insp_raw_sha256}
${insp_raw_hex}
EOF

run_as_target_user tee "${checkout_path}/${repo_manifest_rel}" >/dev/null < "${backup_dir}/manifest.json"

run_as_target_user tee "${checkout_path}/${machine_nix_rel}" >/dev/null <<EOF
# Declarative 128 GB HP OmniBook Ultra (NVIDIA N1X) unified memory configuration.
# Generated by scripts/configure-omnibook-ultra-128gb-gpu-memory.sh on ${stamp}.
{
  programs.hp-os-n1x-memory = {
    enable = true;
    machineHostName = "${raw_host}";
    targetDisplayReservationMiB = ${insp_target_mib};
    originalDisplayReservationMiB = ${insp_current_mib};
    expectedUsableMinGiB = 110;
    containerMemoryLimit = "108g";
    containerMemorySwapLimit = "136g";
    sglangMemFractionStatic = "0.88";
    firmwareBackupSha256 = "${insp_raw_sha256}";
    firmwareBackupHexFile = "./backups/${host_slug}/original-EXPOSED_DISP_FRM.hex";
  };
}
EOF

commit_git_changes \
  "Configure ${raw_host} N1X unified GPU memory (${insp_current_mib} -> ${insp_target_mib} MiB) with EFI backup" \
  "$repo_orig_bin_rel" "$repo_orig_hex_rel" "$repo_manifest_rel" "$machine_nix_rel"

git_commit_rev="$(run_as_target_user git -C "$checkout_path" rev-parse --short HEAD)"

info "Git backup and Home Manager/Nix config committed on branch '$machine_branch' ($git_commit_rev)."
info "Writing 25-byte EXPOSED_DISP_FRM update (${insp_target_mib} MiB / ${insp_target_gib} GiB) to efivarfs..."

write_efivar_atomic "$target_bin" "$orig_bin"

printf '\n=== SUCCESS: UEFI Unified Memory Reservation Updated ===\n'
printf '  Updated EXPOSED_DISP_FRM : %s MiB (%s GiB) -> %s MiB (%s GiB)\n' \
  "$insp_current_mib" "$insp_current_gib" "$insp_target_mib" "$insp_target_gib"
printf '  Verified EFI Hex         : %s\n' "$target_hex"
printf '  Verified EFI SHA-256     : %s\n' "$target_sha256"
printf '  Root Binary Backup       : %s\n' "$orig_bin"
printf '  Git Branch & Commit      : %s @ %s (%s)\n' "$machine_branch" "$git_commit_rev" "$checkout_path"
printf '  Declarative Nix Module   : %s/%s\n\n' "$checkout_path" "$machine_nix_rel"
printf 'Next steps:\n'
printf '  1. Reboot the machine so UEFI applies the 4.00 GiB display carveout:\n'
printf '       sudo systemctl reboot\n'
printf '  2. After reboot, verify ~117.8 GiB usable unified RAM in Linux and CUDA:\n'
printf '       free -h\n'
printf '       sudo bash %s/scripts/configure-omnibook-ultra-128gb-gpu-memory.sh --check\n' "$checkout_path"
printf '  3. Activate the updated Home Manager desktop profile as %s (without sudo):\n' "$target_user"
printf '       cd %s && bash goran/installer/update-desktop.sh --branch %s --attach\n' "$checkout_path" "$base_branch"
printf '  4. To revert to the factory %s GiB setting at any time:\n' "$insp_current_gib"
printf '       sudo bash %s/scripts/configure-omnibook-ultra-128gb-gpu-memory.sh --restore\n' "$checkout_path"
