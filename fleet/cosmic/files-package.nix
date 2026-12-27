{ lib, cosmic-files, gvfs, glib, coreutils, symlinkJoin, makeWrapper ? null, runtimeShell, runCommand, runCommandCC, python3, patch, rustc }:
let
  # Patch the already pinned vendor tree, keeping the upstream source and lock
  # hashes unchanged. Only the trash crate is writable; other crates stay links.
  patchedVendor = runCommand "${cosmic-files.name}-vendor-remote-trash" {
    nativeBuildInputs = [ python3 patch ];
  } ''
    mkdir -p "$out"
    cp -rs ${cosmic-files.cargoDeps}/. "$out/"
    find "$out" -type d -exec chmod u+w {} +
    python3 ${./patch-trash-vendor.py} "$out" ${./trash-network-discovery.patch} ${./remote-trash-mount.rs}
  '';
  # Idempotently patch GVFS shortcut/mountable target-uri resolution across
  # cosmic-files 1.0.x..1.11.x, skipping cleanly if a host overlay already applied it.
  patchedFiles = cosmic-files.overrideAttrs (old: {
    cargoDeps = patchedVendor;
    postPatch = (old.postPatch or "") + ''
      ${python3}/bin/python3 ${./patch-gvfs-mountable.py} src/mounter/gvfs.rs
    '';
  });
  discoveryTest = runCommandCC "cosmic-files-remote-trash-discovery-test" {
    nativeBuildInputs = [ rustc ];
  } ''
    rustc --edition=2021 --test ${./remote-trash-mount.rs} -o remote-trash-tests
    ./remote-trash-tests
    touch "$out"
  '';
  gvfsMountableTest = runCommand "cosmic-files-gvfs-mountable-test" {
    nativeBuildInputs = [ python3 ];
  } ''
    mkdir -p work
    cp ${./patch-gvfs-mountable.py} work/patch-gvfs-mountable.py
    cp ${./cosmic-files-wrapper.sh.in} work/cosmic-files-wrapper.sh.in
    cp ${./test_gvfs_smb.py} work/test_gvfs_smb.py
    TEST_RUNTIME_SHELL="${runtimeShell}" TEST_TR_BIN="${coreutils}/bin/tr" python3 work/test_gvfs_smb.py -v
    touch "$out"
  '';
in symlinkJoin {
  name = "cosmic-files-gvfs";
  paths = [ patchedFiles ];
  # Join the shared systemd user bus only when gvfsd/gvfsd-fuse is already active
  # there (or COSMIC_FILES_USE_USER_BUS=1), preserving HP-OS's private session bus
  # when standalone NixOS HP-OS owns gvfsd on its private bus.
  postBuild = ''
    rm -f "$out/bin/cosmic-files"
    substitute ${./cosmic-files-wrapper.sh.in} "$out/bin/cosmic-files" \
      --subst-var-by runtimeShell "${runtimeShell}" \
      --subst-var-by gvfsModules "${gvfs}/lib/gio/modules" \
      --subst-var-by gdbusBin "${glib.bin}/bin/gdbus" \
      --subst-var-by trBin "${coreutils}/bin/tr" \
      --subst-var-by cosmicFilesBin "${patchedFiles}/bin/cosmic-files"
    chmod +x "$out/bin/cosmic-files"
  '';
  passthru = {
    unwrapped = patchedFiles;
    tests = {
      remoteTrashDiscovery = discoveryTest;
      gvfsMountablePatch = gvfsMountableTest;
    };
  };
  meta = cosmic-files.meta;
}
