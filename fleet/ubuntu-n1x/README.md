# Ubuntu N1X HP-OS Desktop & NVIDIA 620.85.02 Updater

`homeModules.ubuntuN1x` and `fleet/ubuntu-n1x/` provide an online installer, browser launcher, `.deb` desktop bridge, and command-line updater for Ubuntu 26.04 ARM64 laptops powered by NVIDIA Grace + RTX Spark N1X (`GB20B`, such as the HP OmniBook Ultra 16 `8E6A`).

## Browser Update Without `curl`

1. Open **https://gmtupdates.hpconsumertests.com/** in Chrome or Firefox on Ubuntu 26.04 ARM64 and sign in with HP SSO or the access password.
2. Click **Download Installer (.deb)** (`https://gmtupdates.hpconsumertests.com/downloads/hp-os-n1x-updater_2027.01.01-1_arm64.deb`) and open `hp-os-n1x-updater_2027.01.01-1_arm64.deb` in Ubuntu App Center (or run `sudo apt install ~/Downloads/hp-os-n1x-updater_2027.01.01-1_arm64.deb` once).
   - Installs **HP-OS N1X Updater** in the Ubuntu desktop app grid (native Qt 6 QML control window showing live commit, kernel, NVIDIA driver, one-click **Check & Update Now**, Home Manager generation **Rollback** tab, and an **Automatic Updates** mode switch: `Auto` | `Stage` | `Manual`).
   - Enables **`hp-os-n1x-autoupdate.timer`** (every 6 hours, battery-aware `>= 30%`, non-disruptive background Home Manager update + rollback guard + telemetry heartbeat to `https://gmtupdates.hpconsumertests.com/api/telemetry/ingest`).
   - Registers the `hpos-updater://` protocol handler with an explicit local confirmation dialog (Qt 6 QML confirmation window or terminal `Proceed? [y/N]`) so no website can execute an unattended update.
   - Starts `hp-os-n1x-agent.service` on `127.0.0.1:47831` (`GET /v1/status`, read-only) so `https://gmtupdates.hpconsumertests.com/` displays live kernel, NVIDIA driver, auto-update timer, and UEFI Secure Boot telemetry.
3. Click **Launch Update** in the browser (or launch **HP-OS N1X Updater** from the app grid).

## Command-Line Update (Checksums Verified)

```sh
curl -fsSL https://files.thewilners.com/s/hp-os -o /tmp/simon-hp-os-updater.zip
unzip -q /tmp/simon-hp-os-updater.zip -d /tmp
cd /tmp/simon-hp-os-updater && sha256sum -c SHA256SUMS
bash ./update-hp-os.sh --development --upgrade-nvidia --attach
```

## Built-In Safety & Security Guardrails

1. **ARM64 + NVIDIA PCI (`0x10de`) Hardware Verification:** Refuses root entry, live USB sessions, non-`aarch64` CPUs, Ubuntu releases other than `26.04`, and ARM64 hosts without a physical NVIDIA PCI device (`0x10de`), while allowing local N1X laptops of any hostname to build the Nix OpenGL bridge (`client_build.py`).
2. **UEFI Secure Boot & MOK Signing Preflight:** Checks `/sys/firmware/efi/efivars/SecureBoot-*` and `mokutil --sb-state` before modifying packages or `/lib/modules`. Signs staged `.ko` modules automatically when an enrolled local MOK key exists at `/var/lib/shim-signed/mok/MOK.{priv,der}`, or aborts cleanly before modifying the system.
3. **Pre-APT Kernel Header / Prebuilt & `/boot` Space Gate:** Verifies at least `512 MiB` free on `/boot` and ensures either kernel headers (`linux-headers-$(uname -r)`), a kernel source tree, or a SHA-256-verified prebuilt module bundle (`7.0.14-2020-n1x-{hibernate,audio}`) is available before altering Ubuntu NVIDIA userspace packages.
4. **End-to-End SHA-256 Pinning & Safe Archive Extraction:** Pins the Nix `2.36.1` installer (`70747cfedea7...`), the NVIDIA `620.85.02` `.run` package (`sha256-h30YwEDEoCJG...`), and the prebuilt module archive (`d82c2a4eeb2b...`), and extracts archives with `tarfile` `filter="data"` and path-traversal checks.
5. **Omarchy N1X / GB10 Kernel & Memory Fixes + Rollback Backups:** Applies the 7 N1X/Omarchy patches (`s2idle` suspend on GB20B, eDP 1.5 OLED AUX brightness, dual-display USB4 dock, USB4 link retraining, USB-C DP HDR), enables `NVreg_EnableSystemMemoryPools=0`, locks APT (`Pin-Priority: 1001` + `unattended-upgrades` blacklist), backs up prior modules and `initrd.img` under `/var/backups/`, preserves `dracut` `resume`, and rolls back Home Manager activation automatically on failure.
