{ config, lib, pkgs, ... }:
let
  cfg = config.programs.hp-os-n1x-memory;
  toolPkg = pkgs.callPackage ./package.nix { };
  jsonFormat = pkgs.formats.json { };
in
{
  options.programs.hp-os-n1x-memory = {
    enable = lib.mkEnableOption "128 GB HP OmniBook Ultra (NVIDIA N1X) unified memory configuration and audit tools";

    machineHostName = lib.mkOption {
      type = lib.types.nullOr lib.types.str;
      default = null;
      description = "Recorded hostname of the 128 GB HP OmniBook Ultra machine.";
    };

    targetDisplayReservationMiB = lib.mkOption {
      type = lib.types.ints.between 512 65536;
      default = 4096;
      description = "Target UEFI EXPOSED_DISP_FRM display carveout in MiB (4096 MiB = 4.00 GiB unlocks ~117.8 GiB for Linux and CUDA).";
    };

    originalDisplayReservationMiB = lib.mkOption {
      type = lib.types.nullOr (lib.types.ints.between 512 65536);
      default = null;
      description = "Recorded factory UEFI EXPOSED_DISP_FRM display carveout in MiB prior to tuning (typically 64000 MiB = 62.50 GiB).";
    };

    expectedUsableMinGiB = lib.mkOption {
      type = lib.types.ints.positive;
      default = 110;
      description = "Minimum expected Linux MemTotal in GiB after the 4 GiB UEFI display reservation takes effect.";
    };

    containerMemoryLimit = lib.mkOption {
      type = lib.types.str;
      default = "108g";
      description = "Resident container RAM limit (--memory) for local MoE / LLM inference runtimes on 128 GB N1X.";
    };

    containerMemorySwapLimit = lib.mkOption {
      type = lib.types.str;
      default = "136g";
      description = "Total container RAM + bounded swap limit (--memory-swap) during safetensors weight loading (108 GiB RAM + 28 GiB swap).";
    };

    sglangMemFractionStatic = lib.mkOption {
      type = lib.types.str;
      default = "0.88";
      description = "Static GPU unified-memory fraction (--mem-fraction-static / --gpu-memory-utilization) for SGLang or vLLM.";
    };

    firmwareBackupSha256 = lib.mkOption {
      type = lib.types.nullOr lib.types.str;
      default = null;
      description = "SHA-256 checksum of the backed-up 25-byte factory EXPOSED_DISP_FRM UEFI variable.";
    };

    firmwareBackupHexFile = lib.mkOption {
      type = lib.types.nullOr lib.types.str;
      default = null;
      description = "Relative path inside goran/installer/ to the recorded factory EXPOSED_DISP_FRM hex dump.";
    };

    package = lib.mkOption {
      type = lib.types.package;
      default = toolPkg;
      description = "The hp-os-n1x-gpu-memory diagnostic and configuration CLI package.";
    };
  };

  config = lib.mkIf cfg.enable {
    home.packages = [ cfg.package ];

    xdg.configFile."hp-os/n1x-gpu-memory.env".text = ''
      # Declarative 128 GB HP OmniBook Ultra (NVIDIA RTX Spark N1X) unified memory profile
      export HPOS_N1X_TARGET_DISPLAY_MIB=${toString cfg.targetDisplayReservationMiB}
      export HPOS_N1X_EXPECTED_MIN_GIB=${toString cfg.expectedUsableMinGiB}
      export HPOS_N1X_CONTAINER_MEMORY=${lib.escapeShellArg cfg.containerMemoryLimit}
      export HPOS_N1X_CONTAINER_MEMORY_SWAP=${lib.escapeShellArg cfg.containerMemorySwapLimit}
      export HPOS_N1X_MEM_FRACTION_STATIC=${lib.escapeShellArg cfg.sglangMemFractionStatic}
      ${lib.optionalString (cfg.firmwareBackupSha256 != null) "export HPOS_N1X_FACTORY_EFIVAR_SHA256=${lib.escapeShellArg cfg.firmwareBackupSha256}"}
    '';

    xdg.configFile."hp-os/n1x-gpu-memory.json".source = jsonFormat.generate "n1x-gpu-memory.json" {
      inherit (cfg)
        machineHostName
        targetDisplayReservationMiB
        originalDisplayReservationMiB
        expectedUsableMinGiB
        containerMemoryLimit
        containerMemorySwapLimit
        sglangMemFractionStatic
        firmwareBackupSha256
        firmwareBackupHexFile
        ;
    };

    home.activation.verifyN1xUnifiedMemory = lib.hm.dag.entryAfter [ "writeBoundary" ] ''
      if [ -r /sys/firmware/efi/efivars/EXPOSED_DISP_FRM-4b086294-0740-4f71-a7b5-85a329c7ec5f ] && [ -r /proc/meminfo ]; then
        ${pkgs.python3}/bin/python3 - "${toString cfg.targetDisplayReservationMiB}" "${toString cfg.expectedUsableMinGiB}" <<'PY' || true
import struct, sys
target_mib = int(sys.argv[1])
min_gib = float(sys.argv[2])
efivar = "/sys/firmware/efi/efivars/EXPOSED_DISP_FRM-4b086294-0740-4f71-a7b5-85a329c7ec5f"
raw = open(efivar, "rb").read()
if len(raw) == 25:
    cur_mib = struct.unpack("<I", raw[4:8])[0]
    mem_kb = 0
    for line in open("/proc/meminfo"):
        if line.startswith("MemTotal:"):
            mem_kb = int(line.split()[1])
            break
    mem_gib = mem_kb / (1024.0 * 1024.0)
    if cur_mib != target_mib:
        print(
            f"hp-os-n1x-memory: UEFI EXPOSED_DISP_FRM is {cur_mib} MiB ({cur_mib/1024.0:.2f} GiB); "
            f"Linux sees {mem_gib:.2f} GiB. Run 'sudo hp-os-n1x-gpu-memory' to back up firmware and unlock ~117.8 GiB.",
            file=sys.stderr,
        )
    elif mem_gib < min_gib:
        print(
            f"hp-os-n1x-memory: UEFI EXPOSED_DISP_FRM is staged at {cur_mib} MiB ({cur_mib/1024.0:.2f} GiB); "
            f"reboot to expand Linux MemTotal from {mem_gib:.2f} GiB to ~117.8 GiB.",
            file=sys.stderr,
        )
PY
      fi
    '';
  };
}
