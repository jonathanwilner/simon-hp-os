#!/usr/bin/env bash
# Install additive Ubuntu N1X login, PAM, AppArmor, and NVIDIA GPU bridge integration.
set -euo pipefail
[[ $EUID == 0 ]] || { echo 'Run as root' >&2; exit 1; }
. /etc/os-release
[[ $ID == ubuntu && $(uname -m) == aarch64 ]] || exit 1
user=${1:?desktop user required}
default_session=${2:-preserve}
[[ $default_session == preserve || $default_session == hp-os ]] || exit 2
[[ $user =~ ^[a-z_][a-z0-9_-]*$ ]] || exit 1
user_home=$(getent passwd "$user" | cut -d: -f6)
[[ -x $user_home/.nix-profile/bin/hp-os-session ]] || { echo "Missing $user_home/.nix-profile/bin/hp-os-session" >&2; exit 1; }
source_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)

backup=/var/lib/hp-os-n1x/integration-$(date -u +%Y%m%dT%H%M%SZ)-$$
install -d -m0700 "$backup"
for path in /etc/apparmor.d/chrome-nix /etc/pam.d/dankshell /etc/tmpfiles.d/n1x-nix-pam.conf \
            /usr/local/bin/hp-os-n1x-login /usr/share/wayland-sessions/hp-os-n1x.desktop \
            /etc/modprobe.d/n1x-nvidia-unified-memory.conf /usr/lib/modprobe.d/n1x-nvidia-unified-memory.conf; do
  [[ ! -e $path && ! -L $path ]] || cp -a --parents "$path" "$backup/"
done

install -m0644 "$source_dir/chrome-nix.apparmor" /etc/apparmor.d/chrome-nix
apparmor_parser -r /etc/apparmor.d/chrome-nix

install -d /usr/share/wayland-sessions /usr/local/bin
cat > /usr/local/bin/hp-os-n1x-login <<'SCRIPT'
#!/bin/sh
[ ! -f /etc/profile.d/nix.sh ] || . /etc/profile.d/nix.sh
exec "$HOME/.nix-profile/bin/hp-os-session" "$@"
SCRIPT
chmod 0755 /usr/local/bin/hp-os-n1x-login

cat > /usr/share/wayland-sessions/hp-os-n1x.desktop <<'DESKTOP'
[Desktop Entry]
Name=HP-OS (N1X)
Comment=HP-OS desktop on Ubuntu ARM64 NVIDIA N1X
Exec=/usr/local/bin/hp-os-n1x-login
Type=Application
DesktopNames=HP-OS
DESKTOP

helper=/usr/sbin/unix_chkpwd
[[ -x $helper && $(stat -c %u "$helper") == 0 && ( -g $helper || -u $helper ) ]]
target=/run/wrappers/bin/unix_chkpwd
if [[ -e $target || -L $target ]]; then
  [[ -L $target && $(readlink "$target") == "$helper" ]] || exit 1
fi
printf 'd /run/wrappers 0755 root root -\nd /run/wrappers/bin 0755 root root -\nL /run/wrappers/bin/unix_chkpwd - - - - /usr/sbin/unix_chkpwd\n' > /etc/tmpfiles.d/n1x-nix-pam.conf
systemd-tmpfiles --create /etc/tmpfiles.d/n1x-nix-pam.conf

install -d -m 0755 /etc/modprobe.d /usr/lib/modprobe.d
for mp_conf in /etc/modprobe.d/n1x-nvidia-unified-memory.conf /usr/lib/modprobe.d/n1x-nvidia-unified-memory.conf; do
  cat > "$mp_conf" <<'EOF'
# Return freed CUDA / unified LPDDR5X GPU pages immediately to Linux instead of
# trapping tens of GiB in NVIDIA driver system memory pools (Omarchy 4.6 GB10/N1X).
options nvidia NVreg_EnableSystemMemoryPools=0
EOF
  chmod 0644 "$mp_conf"
done

bash "$source_dir/../hp-os-auth/install-ubuntu-system.sh" "$user"
"$user_home/.nix-profile/bin/non-nixos-gpu-setup"

if [[ $default_session == hp-os ]]; then
  account="/org/freedesktop/Accounts/User$(id -u "$user")"
  busctl call org.freedesktop.Accounts "$account" org.freedesktop.Accounts.User SetXSession s hp-os-n1x || true
  busctl call org.freedesktop.Accounts "$account" org.freedesktop.Accounts.User SetSession s hp-os-n1x || true
  busctl call org.freedesktop.Accounts "$account" org.freedesktop.Accounts.User SetSessionType s wayland || true
fi
