#!/usr/bin/env bash
# Idempotently configure non-PAM Ubuntu device/group rules for Passless UHID
# FIDO2 and HP-OS TPM 2.0 Owner wallet auto-unlock. Never edits /etc/pam.d/*.
set -euo pipefail

sysroot="${HPOS_AUTH_SYSROOT:-}"

if [[ "${HPOS_AUTH_TEST_ALLOW_NONROOT:-0}" != "1" && "${EUID:-$(id -u)}" -ne 0 ]]; then
  echo "hp-os-auth-install-ubuntu-system: run as root (for example: sudo hp-os-auth-install-ubuntu-system \$USER)" >&2
  exit 1
fi

user_name="${1:-${SUDO_USER:-}}"
if [[ -z "$user_name" || "$user_name" == "root" || ! "$user_name" =~ ^[a-z_][a-z0-9_-]*[$]?$ ]]; then
  echo "hp-os-auth-install-ubuntu-system: specify a valid non-root desktop user" >&2
  exit 2
fi

if ! getent passwd "$user_name" >/dev/null 2>&1; then
  echo "hp-os-auth-install-ubuntu-system: unknown desktop user: $user_name" >&2
  exit 2
fi

for group_name in passless tss; do
  if ! getent group "$group_name" >/dev/null 2>&1; then
    groupadd --system "$group_name"
  fi
done
usermod -aG passless,tss "$user_name"

install -d -m 0755 "${sysroot}/etc/modules-load.d" "${sysroot}/etc/udev/rules.d" "${sysroot}/etc/tmpfiles.d"

printf 'uhid\n' > "${sysroot}/etc/modules-load.d/passless.conf"
chmod 0644 "${sysroot}/etc/modules-load.d/passless.conf"
if ! modprobe uhid 2>/dev/null; then
  echo "hp-os-auth-install-ubuntu-system: warning: modprobe uhid did not load module (uhid may be built-in or unavailable in container)" >&2
fi

cat > "${sysroot}/etc/udev/rules.d/90-passless.rules" <<'RULES'
KERNEL=="uhid", SUBSYSTEM=="misc", GROUP="passless", MODE="0660", TAG+="uaccess"
RULES
chmod 0644 "${sysroot}/etc/udev/rules.d/90-passless.rules"

cat > "${sysroot}/etc/udev/rules.d/70-passless-hidraw.rules" <<'RULES'
# Passless virtual UHID FIDO2 authenticator (15d9:0a37) and YubiKey FIDO profile (1050:0402)
SUBSYSTEM=="hidraw", KERNELS=="*:15D9:0A37.*", TAG+="uaccess"
SUBSYSTEM=="hidraw", KERNELS=="*:1050:0402.*", TAG+="uaccess"
KERNEL=="hidraw*", SUBSYSTEM=="hidraw", ATTRS{idVendor}=="15d9", ATTRS{idProduct}=="0a37", TAG+="uaccess"
KERNEL=="hidraw*", SUBSYSTEM=="hidraw", ATTRS{idVendor}=="1050", ATTRS{idProduct}=="0402", TAG+="uaccess"
RULES
chmod 0644 "${sysroot}/etc/udev/rules.d/70-passless-hidraw.rules"

cat > "${sysroot}/etc/udev/rules.d/90-hpos-auth-tpm.rules" <<'RULES'
KERNEL=="tpmrm0", MODE="0660", GROUP="tss", TAG+="uaccess"
RULES
chmod 0644 "${sysroot}/etc/udev/rules.d/90-hpos-auth-tpm.rules"

cat > "${sysroot}/etc/tmpfiles.d/hpos-auth.conf" <<'TMPFILES'
d /var/lib/hpos-auth 0755 root root -
TMPFILES
chmod 0644 "${sysroot}/etc/tmpfiles.d/hpos-auth.conf"

if [[ -z "$sysroot" ]]; then
  systemd-tmpfiles --create /etc/tmpfiles.d/hpos-auth.conf 2>/dev/null || mkdir -p -m 0755 /var/lib/hpos-auth
else
  mkdir -p -m 0755 "${sysroot}/var/lib/hpos-auth"
fi

udevadm control --reload-rules || true
if [[ -e "${sysroot}/dev/uhid" ]]; then
  udevadm trigger --subsystem-match=misc --sysname-match=uhid || true
fi
if compgen -G "${sysroot}/dev/hidraw*" >/dev/null 2>&1; then
  udevadm trigger --subsystem-match=hidraw || true
fi
if [[ -e "${sysroot}/dev/tpmrm0" ]]; then
  udevadm trigger --sysname-match=tpmrm0 || true
fi
