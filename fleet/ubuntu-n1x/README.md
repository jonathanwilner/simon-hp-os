# Ubuntu N1X HP-OS Desktop & NVIDIA 620.85.02 Updater

`homeModules.ubuntuN1x` and `fleet/ubuntu-n1x/` provide a single-command online installer and updater for Ubuntu 26.04 ARM64 laptops powered by NVIDIA Grace + RTX Spark N1X (`GB20B`, such as the HP OmniBook Ultra 16 `8E6A`).

## One-Command Online Update (Any N1X User or Simon)

Download the packaged updater from **https://files.thewilners.com/s/hp-os** or run directly from GitHub as your normal desktop user (without `sudo`):

```sh
curl --fail --location --output /tmp/update-hp-os.sh \
  https://raw.githubusercontent.com/jonathanwilner/simon-hp-os/main/update-hp-os.sh
bash /tmp/update-hp-os.sh --development --upgrade-nvidia --attach
```

- On `simon`'s machine (`/home/simon`), `update-hp-os.sh` preserves local repository and configuration changes and runs `simon-desktop-update`.
- On any other user's HP N1X Ubuntu 26.04 ARM64 installation, `update-hp-os.sh` delegates automatically to `fleet/ubuntu-n1x/bootstrap.sh`, generating a pure per-user Home Manager consumer around `homeModules.ubuntuN1x`.

## What `--upgrade-nvidia` Updates

`sudo bash fleet/ubuntu-n1x/update-nvidia-driver.sh` reconciles the Ubuntu host driver stack to **NVIDIA `620.85.02`**:

1. **Ubuntu 620 userspace & firmware (`620.85.02`):** Aligns `nvidia-utils-620`, `libnvidia-gl-620`, `libnvidia-compute-620`, `nvidia-firmware-620-620.85.02`, and companion libraries cleanly (including upgrades from `615.78.08`).
2. **Patched NVIDIA `620.85.02` open kernel modules:** Applies the 7 N1X / Omarchy patches in `patches/`:
   - `0001-allow-suspend-gb20b.patch`: Restores `s2idle` system suspend/resume on RTX Spark N1X (`GB20B`, `omarchy-pkgs#3898`).
   - `0003-set-oled-edp-brightness-over-aux.patch`: eDP 1.5 OLED brightness control over DP AUX.
   - `0004`–`0007`, `0009`: Dual external displays over a single N1X USB4 dock port, USB4 tunnel link retraining, and USB-C DisplayPort HDR/colorspace properties.
   - Uses local kernel headers/source when present, or verifies the SHA-256-pinned prebuilt `7.0.14-2020-n1x-{hibernate,audio}` module bundle from `https://files.thewilners.com/s/hp-os-n1x-nvidia-620`.
3. **Omarchy 4.6 unified-memory pool return:** Installs `/etc/modprobe.d/n1x-nvidia-unified-memory.conf` (`options nvidia NVreg_EnableSystemMemoryPools=0`) so freed CUDA / unified LPDDR5X pages return immediately to Linux instead of remaining pinned in driver memory pools.
4. **APT & `unattended-upgrades` drift lock:** Pins `nvidia-*` / `libnvidia-*` at `Pin-Priority: 1001` in `/etc/apt/preferences.d/n1x-nvidia` and blacklists automatic unattended driver upgrades in `/etc/apt/apt.conf.d/52unattended-upgrades-n1x-nvidia` so Ubuntu never drifts out of sync with the kernel module and Nix OpenGL bridge.

## Optional 128 GB Unified Memory UEFI Carveout Fix

On 128 GB HP OmniBook Ultra 16 units where factory UEFI reserves 62.5 GiB for `EXPOSED_DISP_FRM`, see the `omnibook-ultra-128gb-n1x` branch (`docs/omnibook-ultra-128gb-gpu-memory.md`) to reclaim +58.4 GiB of usable Linux and CUDA unified memory.
