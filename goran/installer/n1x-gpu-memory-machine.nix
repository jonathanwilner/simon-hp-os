# Default machine-level override for 128 GB HP OmniBook Ultra (NVIDIA N1X).
# Running `sudo bash scripts/configure-omnibook-ultra-128gb-gpu-memory.sh`
# records this machine's exact factory EXPOSED_DISP_FRM backup checksum and
# commits the updated module on a dedicated machine branch.
{ lib, ... }:
{
  programs.hp-os-n1x-memory.enable = lib.mkDefault true;
}
