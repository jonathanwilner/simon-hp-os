{ writeShellApplication
, bash
, coreutils
, diffutils
, e2fsprogs
, git
, gnugrep
, gnused
, gawk
, python3
, util-linux
}:
writeShellApplication {
  name = "hp-os-n1x-gpu-memory";
  runtimeInputs = [
    bash
    coreutils
    diffutils
    e2fsprogs
    git
    gnugrep
    gnused
    gawk
    python3
    util-linux
  ];
  text = ''
    export PATH="/usr/sbin:/usr/bin:/sbin:/bin:$PATH"
    exec ${bash}/bin/bash ${../../scripts/configure-omnibook-ultra-128gb-gpu-memory.sh} "$@"
  '';
}
