# Keep the standard GTK portal wrappers and service layout. Pass the unmodified
# package explicitly so an overlay cannot accidentally recurse into itself.
# Override gtk3 across portalGtk, gnome-desktop, and wrapGAppsHook3 solely for
# this portal binary so GVFS mountable and shortcut entries (such as SMB shares
# enumerated under smb://host/) resolve their standard::target-uri instead of
# failing with G_IO_ERROR_NOT_DIRECTORY on the virtual smb://host/._share URI.
{ lib, portalGtk, gtk3, gnome-desktop, wrapGAppsHook3, gvfs, adwaita-icon-theme }:
let
  gtk3WithMountableTargetUri = gtk3.overrideAttrs (old: {
    patches = (old.patches or [ ]) ++ [ ./gtk3-mountable-target-uri.patch ];
  });
  gnomeDesktopWithMountableTargetUri = gnome-desktop.override {
    gtk3 = gtk3WithMountableTargetUri;
  };
  wrapGAppsHook3WithMountableTargetUri = wrapGAppsHook3.override {
    gtk3 = gtk3WithMountableTargetUri;
  };
  portalOverrides = builtins.intersectAttrs (lib.functionArgs portalGtk.override) {
    gtk3 = gtk3WithMountableTargetUri;
    gnome-desktop = gnomeDesktopWithMountableTargetUri;
    wrapGAppsHook3 = wrapGAppsHook3WithMountableTargetUri;
    wrapGAppsHook = wrapGAppsHook3WithMountableTargetUri;
  };
in
(portalGtk.override portalOverrides).overrideAttrs (old: {
  patches = (old.patches or [ ]) ++ [ ./network-file-chooser.patch ];
  preFixup = (old.preFixup or "") + ''
    gappsWrapperArgs+=(
      --prefix GIO_EXTRA_MODULES : "${gvfs}/lib/gio/modules"
      --prefix XDG_DATA_DIRS : "${adwaita-icon-theme}/share"
    )
  '';
})
