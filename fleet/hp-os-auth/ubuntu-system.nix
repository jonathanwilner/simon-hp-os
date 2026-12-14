{ writeShellApplication, bash, coreutils }:
writeShellApplication {
  name = "hp-os-auth-install-ubuntu-system";
  runtimeInputs = [ coreutils ];
  text = ''
    export PATH="/usr/sbin:/usr/bin:/sbin:/bin:$PATH"
    exec ${bash}/bin/bash ${./install-ubuntu-system.sh} "$@"
  '';
}
