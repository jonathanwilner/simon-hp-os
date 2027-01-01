#!/usr/bin/env bash
# Online installer and updater for HP-OS on Ubuntu 26.04 ARM64 NVIDIA N1X laptops.
# Run as the installed desktop user (without sudo).
set -euo pipefail

fail() { echo "hp-os-n1x-setup: $*" >&2; exit 1; }

NIX_INSTALLER_URL="https://releases.nixos.org/nix/nix-2.36.1/install"
NIX_INSTALLER_SHA256="70747cfedea7aa9306e0aed7344736d95602c7c85578a2d4b5f23e9a3f1bcd36"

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

revision=""
channel=""
build_only=false
allow_non_nvidia_build=false
upgrade_nvidia=false
attach=false

while (($#)); do
  case "$1" in
    --source-revision|--channel|--branch)
      (($# >= 2)) || fail "$1 needs a value"
      if [[ $1 == --source-revision ]]; then revision=$2; else channel=$2; fi
      shift 2 ;;
    --development) channel=main; shift ;;
    --upgrade-nvidia) upgrade_nvidia=true; shift ;;
    --build-only) build_only=true; shift ;;
    --allow-non-nvidia-build) allow_non_nvidia_build=true; shift ;;
    --attach) attach=true; shift ;;
    --no-attach) attach=false; shift ;;
    -h|--help)
      cat <<'EOF'
Usage: bootstrap.sh [--channel fleet-stable|main | --source-revision COMMIT]
                    [--upgrade-nvidia] [--build-only] [--attach]

Install or update HP-OS in the current Ubuntu 26.04 ARM64 NVIDIA N1X account.
--upgrade-nvidia upgrades Ubuntu userspace + patched open kernel modules to
NVIDIA 620.85.02 with Omarchy N1X suspend/OLED/USB4 patches, unified-memory
pool return (NVreg_EnableSystemMemoryPools=0), Secure Boot preflight, and APT
drift locking.
EOF
      exit 0 ;;
    *) fail "Unknown option: $1" ;;
  esac
done

[[ $allow_non_nvidia_build == false || $build_only == true ]] \
  || fail '--allow-non-nvidia-build is only permitted with --build-only.'
[[ ${EUID:-$(id -u)} -ne 0 ]] || fail 'Run as the installed desktop user, without sudo.'
[[ $(uname -m) == aarch64 ]] || fail 'This desktop requires Ubuntu ARM64.'
# shellcheck disable=SC1091
source /etc/os-release
[[ "${ID:-}" == ubuntu && "${VERSION_ID:-}" == 26.04 ]] || fail 'This bootstrap requires Ubuntu 26.04.'
[[ ! -d /run/casper && ! -d /rofs ]] || fail 'Boot the installed Ubuntu system before setting up HP-OS.'

if ! has_nvidia_pci; then
  if [[ $build_only == true && $allow_non_nvidia_build == true ]]; then
    echo "NOTE: No NVIDIA PCI device (0x10de) detected; continuing due to --build-only --allow-non-nvidia-build." >&2
  else
    fail 'No NVIDIA PCI GPU (vendor 0x10de) detected on this ARM64 host. This updater is strictly for NVIDIA N1X / GB10 laptops.'
  fi
fi

user=$(id -un)
[[ $user =~ ^[a-z_][a-z0-9_-]*$ && $HOME == "$(getent passwd "$user" | cut -d: -f6)" ]] \
  || fail 'Use the actual desktop login and home directory.'
[[ -z $revision || -z $channel ]] || fail 'Select a revision or channel, not both.'
[[ -z $revision || $revision =~ ^[a-f0-9]{40}$ ]] || fail 'Source revision must be a full 40-char Git commit.'
[[ -z $channel || $channel =~ ^[A-Za-z0-9._/-]+$ ]] || fail 'Invalid channel name.'

state=${XDG_STATE_HOME:-$HOME/.local/state}/hp-os-n1x
mkdir -p "$state"
exec 9>"$state/setup.lock"
flock -n 9 || fail 'Another HP-OS N1X setup or update is already running.'

auto_channel_fallback=false
if [[ -z $revision && -z $channel ]]; then
  if [[ -r $state/current/release-channel ]]; then
    channel=$(tr -d '[:space:]' < "$state/current/release-channel")
  elif [[ -r $state/current/source-revision ]]; then
    revision=$(tr -d '[:space:]' < "$state/current/source-revision")
  else
    channel=fleet-stable
    auto_channel_fallback=true
  fi
fi

if [[ $build_only == false ]]; then
  sudo -v
  sudo apt-get update -q
  sudo apt-get install -y curl git tmux rsync ca-certificates python3 dbus-daemon \
    brightnessctl xdg-desktop-portal-gnome xdg-desktop-portal-gtk apparmor-utils \
    plymouth plymouth-themes build-essential xz-utils mokutil
fi

if ! command -v nix >/dev/null && [[ ! -x /nix/var/nix/profiles/default/bin/nix ]]; then
  [[ $build_only == false ]] || fail 'Nix is not installed; run without --build-only first.'
  installer=$(mktemp)
  trap 'rm -f "$installer"' EXIT
  curl --fail --location --proto '=https' --tlsv1.2 "$NIX_INSTALLER_URL" -o "$installer"
  actual_nix_sha="$(sha256sum "$installer" | awk '{print $1}')"
  [[ "$actual_nix_sha" == "$NIX_INSTALLER_SHA256" ]] \
    || fail "Nix installer SHA-256 mismatch ($actual_nix_sha != $NIX_INSTALLER_SHA256)"
  sh "$installer" --daemon --yes
  rm -f "$installer"
  trap - EXIT
fi

export PATH="/nix/var/nix/profiles/default/bin:$HOME/.nix-profile/bin:$PATH"
export NIX_CONFIG="${NIX_CONFIG:-}
experimental-features = nix-command flakes
max-jobs = auto
min-free = 0"
command -v nix >/dev/null || fail 'Nix installation did not provide nix.'

stamp=$(date -u +%Y%m%dT%H%M%SZ)-$$
run=$state/$stamp
mkdir -p "$run"
repo=https://github.com/jonathanwilner/simon-hp-os.git
git init -q "$run/source"
git -C "$run/source" remote add origin "$repo"
git -C "$run/source" fetch --depth=1 origin "${revision:-refs/heads/$channel}"
git -C "$run/source" checkout --detach -q FETCH_HEAD

if [[ ! -f $run/source/fleet/ubuntu-n1x/prepare-profile.py && $auto_channel_fallback == true && $channel == fleet-stable ]]; then
  echo "NOTE: fleet-stable does not yet include fleet/ubuntu-n1x; tracking main until promoted." >&2
  channel=main
  git -C "$run/source" fetch --depth=1 origin "refs/heads/$channel"
  git -C "$run/source" checkout --detach -q FETCH_HEAD
fi

revision=$(git -C "$run/source" rev-parse HEAD)
[[ -f $run/source/fleet/ubuntu-n1x/prepare-profile.py ]] \
  || fail 'Selected revision does not include fleet/ubuntu-n1x; pass --channel main.'
printf '%s\n' "$revision" > "$run/source-revision"
if [[ -n $channel ]]; then
  printf '%s\n' "$channel" > "$run/release-channel"
fi

prev_rev=""
if [[ -r $state/current/source-revision ]]; then
  prev_rev="$(tr -d '[:space:]' < "$state/current/source-revision")"
fi
boot_t0="$(date +%s)"
python3 "$run/source/fleet/ubuntu-n1x/report-telemetry.py" install_start \
  --trigger bootstrap --channel "${channel:-pinned}" \
  --from-revision "$prev_rev" --to-revision "$revision" >/dev/null 2>&1 || true

if [[ $upgrade_nvidia == true && $build_only == false ]]; then
  sudo bash "$run/source/fleet/ubuntu-n1x/update-nvidia-driver.sh"
fi

driver_info="$run/source/fleet/ubuntu-n1x/driver.json"
detected_driver="$(modinfo -k "$(uname -r)" -F version nvidia 2>/dev/null || cat /sys/module/nvidia/version 2>/dev/null || true)"
read -r nv_ver nv_hash < <(python3 - "$driver_info" "$detected_driver" <<'PY'
import json, sys
d = json.load(open(sys.argv[1]))
det = (sys.argv[2] or "").strip()
drivers = d.get("supportedDrivers", {})
if det in drivers:
    print(det, drivers[det])
elif not det:
    v = d["version"]
    print(v, d["aarch64RunSha256"])
else:
    raise SystemExit(f"Unsupported NVIDIA driver '{det}'. Pass --upgrade-nvidia to upgrade to {d['version']}.")
PY
)

python3 "$run/source/fleet/ubuntu-n1x/prepare-profile.py" "$run" "$user" "$HOME" "$revision" "$nv_ver" "$nv_hash"

tracker=$run/source/pkgs/nom-dashboard/nom-tmux.sh
export NOM_DASHBOARD_ASSET_DIR=$run/source/pkgs/nom-dashboard/web
export NOM_DASHBOARD_STATE_DIR=$state/tracking
session=install-hp-os-n1x
bash "$tracker" "$session" -- bash "$run/source/fleet/ubuntu-n1x/build-profile.sh" "$run" "$build_only"
echo "HP-OS N1X is building in tmux session '$session' (NVIDIA bridge: $nv_ver)."
if [[ $attach == true && -t 0 && -t 1 ]]; then
  tmux attach -t "$session" || true
fi
"$run/source/pkgs/nom-dashboard/nom-tmux-wait.sh" "$session" --timeout 3600 --tail 25
[[ $(cat "$NOM_DASHBOARD_STATE_DIR/$session.status") == 0 ]] \
  || fail "Build or activation failed. See $NOM_DASHBOARD_STATE_DIR/$session.log"

[[ $build_only == false ]] || { echo "Built without activation: $run/candidate"; exit 0; }

root_tracking=$state/system-tracking
sudo env NOM_DASHBOARD_STATE_DIR="$root_tracking" NOM_DASHBOARD_ASSET_DIR="$NOM_DASHBOARD_ASSET_DIR" \
  bash "$tracker" install-hp-os-n1x-system -- bash "$run/source/fleet/ubuntu-n1x/install-system.sh" "$user"
while ! sudo test -f "$root_tracking/install-hp-os-n1x-system.status"; do sleep 2; done
[[ $(sudo cat "$root_tracking/install-hp-os-n1x-system.status") == 0 ]] \
  || fail "System integration failed. See $root_tracking/install-hp-os-n1x-system.log"

mkdir -p "$HOME/.local/bin" "$HOME/.local/share/applications"
python3 "$run/source/fleet/ubuntu-n1x/prepare-profile.py" --launcher "$run" "$HOME"
if command -v systemctl >/dev/null 2>&1 && [[ -S "${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/bus" ]]; then
  systemctl --user daemon-reload >/dev/null 2>&1 || true
  systemctl --user enable --now hp-os-n1x-autoupdate.timer >/dev/null 2>&1 || true
fi
ln -sfn "$run" "$state/current"
boot_dur=$(( $(date +%s) - boot_t0 ))
python3 "$run/source/fleet/ubuntu-n1x/report-telemetry.py" update_success \
  --trigger bootstrap --channel "${channel:-pinned}" \
  --from-revision "$prev_rev" --to-revision "$revision" \
  --duration-sec "$boot_dur" --exit-code 0 >/dev/null 2>&1 || true
echo "HP-OS N1X installed ($revision, NVIDIA $nv_ver)."
echo "Save your work, reboot if NVIDIA modules were upgraded, and select 'HP-OS (N1X)' at login."
echo "Run hp-os-n1x-update (or 'Update HP-OS Desktop') for future updates."
