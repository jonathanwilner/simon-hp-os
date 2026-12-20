# 128 GB HP OmniBook Ultra (NVIDIA RTX Spark N1X) Unified GPU Memory Configuration

## Summary

Factory firmware on the 128 GB HP OmniBook Ultra Laptop 16-bk0xxx (ARM64 NVIDIA Grace CPU + NVIDIA RTX Spark N1X / GB20B GPU) reserves **62.50 GiB (64,000 MiB)** of physical unified LPDDR5X RAM for the firmware display carveout (`EXPOSED_DISP_FRM`). That default leaves Linux and CUDA with only **59.40 GiB** of usable memory.

Setting `EXPOSED_DISP_FRM` to **4.00 GiB (4,096 MiB)** and rebooting increases usable Linux and CUDA unified memory to **117.83 GiB** (`123,554,128 kB`), adding **58.43 GiB** for local AI and agentic inference runtimes such as vLLM and SGLang.

## Default Factory Setup on Goran Before 18 Dec 2026

1. **Hardware architecture:** Goran is an `HP OmniBook Ultra Laptop 16-bk0xxx` (`aarch64`, ACPI `NVDA0200`, PCI `10de:2e06`) with 128 GB of physical unified LPDDR5X RAM shared by the 20-core ARM CPU and the 6,144-core Blackwell GPU.
2. **UEFI display carveout (`EXPOSED_DISP_FRM`):** N1X UEFI firmware exposes a 25-byte variable in `efivarfs`:
   `/sys/firmware/efi/efivars/EXPOSED_DISP_FRM-4b086294-0740-4f71-a7b5-85a329c7ec5f`
   - Bytes `0..3`: `07 00 00 00` (UEFI attributes `NV | BS | RT`).
   - Bytes `4..7`: `00 fa 00 00` (little-endian `uint32` `0x0000FA00` = `64,000 MiB` = `62.50 GiB`).
   - Bytes `8..23`: `00 00 00 20 00 00 00 00 00 00 00 00 01 00 00 00` (16-byte NVIDIA/OEM layout descriptor).
   - Byte `24`: `00` (apply flag).
   - Factory SHA-256 on Goran: `8be75bedc4d3a0cc99b78a6d64cf08893635a60bd6ce10b6ff8c2f216113bddb`.
3. **Kernel crash dump reservation:** Ubuntu's N1X kernel command line also reserves `4,096 MiB` (`4.00 GiB`) via `crashkernel=2G-4G:320M,4G-32G:512M,32G-64G:1024M,64G-128G:2048M,128G-:4096M`.
4. **Effect on Linux and CUDA:** OEMs ship the `62.50 GiB` carveout so Windows reports ~62.5 GiB of dedicated integrated GPU memory. On Linux, the NVIDIA driver (`nvidia-uvm`) allocates CUDA memory directly from Linux-managed system RAM. Because UEFI removed `62.50 GiB` from the memory map before booting Linux, `free -h` reported `59 GiB` `MemTotal` and CUDA `cuDeviceTotalMem_v2` reported `59.40 GiB`, even though display scanout hardware uses under `1 GiB`.

## Updated Goran Configuration (Applied 18 Dec 2026)

1. **UEFI `EXPOSED_DISP_FRM` set to `4,096 MiB` (`4.00 GiB`):**
   - Bytes `4..7` updated to `00 10 00 00` (`0x00001000` = `4,096 MiB`), preserving the 4-byte UEFI attributes and 16-byte OEM layout descriptor, with byte `24` set to `01`:
     `07 00 00 00 00 10 00 00 00 00 00 20 00 00 00 00 00 00 00 00 01 00 00 00 01`
2. **Verified post-reboot result on Goran:**
   - Linux `MemTotal`: `123,554,128 kB` (**117.83 GiB**, shown as `117Gi` in `free -h`).
   - CUDA `cuDeviceTotalMem_v2`: **117.83 GiB** (+58.43 GiB over factory default).
3. **Companion container limits for large MoE models:**
   - Resident RAM limit: `--memory 108g`
   - Total RAM + bounded swap during weight loading: `--memory-swap 136g` (108 GiB RAM + up to 28 GiB swap)
   - Static GPU memory fraction: `0.88` (`--mem-fraction-static 0.88` in SGLang or `--gpu-memory-utilization 0.88` in vLLM).

## Running on Another 128 GB HP OmniBook Ultra

### 1. Bootstrap or Update from the `omnibook-ultra-128gb-n1x` Branch

Run as the normal desktop user (without `sudo`):

```sh
git clone --branch omnibook-ultra-128gb-n1x https://github.com/jonathanwilner/simon-hp-os.git ~/src/simon-hp-os
cd ~/src/simon-hp-os
```

Or through the desktop bootstrapper:

```sh
bash update-hp-os.sh --branch omnibook-ultra-128gb-n1x --attach
```

### 2. Inspect and Apply the 4.00 GiB UEFI Configuration with `sudo`

```sh
sudo bash ~/src/simon-hp-os/scripts/configure-omnibook-ultra-128gb-gpu-memory.sh
```

The script:
1. Verifies ARM64 NVIDIA N1X hardware (`NVDA0200` / `10de:2e06`) and 128 GB total unified RAM.
2. Reads `EXPOSED_DISP_FRM`, `/proc/meminfo`, and `libcuda.so.1` (`cuDeviceTotalMem_v2`).
3. Reports whether the change is needed and prompts `[y/N]`.
4. Saves a root-protected raw binary backup under `/var/lib/hp-os-n1x-memory/`.
5. Creates a machine branch `machine/<hostname>-n1x-128gb` in `~/src/simon-hp-os`, writes the hex/binary backup manifest and `goran/installer/n1x-gpu-memory-machine.nix`, and commits them to Git as the desktop user before touching firmware.
6. Toggles `chattr -i`, writes the 25-byte `4,096 MiB` payload in a single atomic `dd` write, restores `chattr +i`, and verifies byte equality with `cmp`.

### 3. Reboot and Verify

```sh
sudo systemctl reboot
```

After reboot:

```sh
free -h
sudo bash ~/src/simon-hp-os/scripts/configure-omnibook-ultra-128gb-gpu-memory.sh --check
```

### 4. Restore Factory `62.50 GiB` Carveout (Optional Rollback)

```sh
sudo bash ~/src/simon-hp-os/scripts/configure-omnibook-ultra-128gb-gpu-memory.sh --restore
```
