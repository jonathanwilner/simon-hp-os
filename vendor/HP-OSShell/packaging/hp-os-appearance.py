#!@python@
"""Publish HP-OS appearance to desktop applications across session buses."""
import configparser
import os
from pathlib import Path
import subprocess
import sys

from hp_os_theme import atomic_write, set_kde_color_scheme, apply_files_palette


def apply(mode):
    if mode not in ('light', 'dark'):
        raise ValueError('appearance must be light or dark')
    dark = mode == 'dark'
    config = Path(os.environ.get('XDG_CONFIG_HOME', str(Path.home() / '.config')))
    state = Path(os.environ.get('XDG_STATE_HOME', str(Path.home() / '.local/state')))
    # KDE and COSMIC applications keep native preferences separate from GTK's
    # portal preference. Publish all three from the same HP-OS choice.
    set_kde_color_scheme(config / 'kdeglobals', 'BreezeDark' if dark else 'BreezeLight')
    atomic_write(config / 'cosmic/com.system76.CosmicTheme.Mode/v1/is_dark',
                 'true\n' if dark else 'false\n')
    files_profile = Path(os.environ.get('INIR_CONFIG_DIR', str(config / 'hp-os'))) / 'apps/files/kdeglobals'
    if files_profile.exists():
        assets = Path('@filesAssets@')
        if not assets.is_dir():  # source-tree tests
            assets = Path(__file__).with_name('files')
        apply_files_palette(files_profile, assets, mode)
    # GTK3/GTK4 applications also need the preference in settings.ini and, when
    # dank-colors.css is imported by gtk.css, matching HarmonyOS 7 color definitions.
    gtk_theme = 'Adwaita-dark' if dark else 'Adwaita'
    gtk_dank_css = (
        '/* HP-OS HarmonyOS 7 GTK Colors */\n'
        + (
            '@define-color destructive_bg_color #e84026;\n'
            '@define-color destructive_fg_color #ffffff;\n'
            '@define-color error_bg_color #e84026;\n'
            '@define-color error_fg_color #ffffff;\n'
            '@define-color accent_color #5291ff;\n'
            '@define-color accent_fg_color #071936;\n'
            '@define-color accent_bg_color #5291ff;\n'
            '@define-color window_bg_color #18191c;\n'
            '@define-color window_fg_color #f1f3f5;\n'
            '@define-color view_bg_color #202226;\n'
            '@define-color view_fg_color #f1f3f5;\n'
            '@define-color headerbar_bg_color #24262c;\n'
            '@define-color headerbar_fg_color #f1f3f5;\n'
            '@define-color sidebar_bg_color #202226;\n'
            '@define-color sidebar_fg_color #f1f3f5;\n'
            '@define-color secondary_sidebar_bg_color #18191c;\n'
            '@define-color secondary_sidebar_fg_color #f1f3f5;\n'
            '@define-color card_bg_color #24262c;\n'
            '@define-color card_fg_color #f1f3f5;\n'
            '@define-color overview_bg_color #18191c;\n'
            '@define-color overview_fg_color #f1f3f5;\n'
            '@define-color popover_bg_color #24262c;\n'
            '@define-color popover_fg_color #f1f3f5;\n'
            '@define-color dialog_bg_color #24262c;\n'
            '@define-color dialog_fg_color #f1f3f5;\n'
            if dark else
            '@define-color destructive_bg_color #fa2a2d;\n'
            '@define-color destructive_fg_color #ffffff;\n'
            '@define-color error_bg_color #fa2a2d;\n'
            '@define-color error_fg_color #ffffff;\n'
            '@define-color accent_color #0a59f7;\n'
            '@define-color accent_fg_color #ffffff;\n'
            '@define-color accent_bg_color #0a59f7;\n'
            '@define-color window_bg_color #ffffff;\n'
            '@define-color window_fg_color #18212b;\n'
            '@define-color view_bg_color #ffffff;\n'
            '@define-color view_fg_color #18212b;\n'
            '@define-color headerbar_bg_color #ffffff;\n'
            '@define-color headerbar_fg_color #18212b;\n'
            '@define-color sidebar_bg_color #f1f3f5;\n'
            '@define-color sidebar_fg_color #18212b;\n'
            '@define-color secondary_sidebar_bg_color #ffffff;\n'
            '@define-color secondary_sidebar_fg_color #18212b;\n'
            '@define-color card_bg_color #f1f3f5;\n'
            '@define-color card_fg_color #18212b;\n'
            '@define-color overview_bg_color #f1f3f5;\n'
            '@define-color overview_fg_color #18212b;\n'
            '@define-color popover_bg_color #ffffff;\n'
            '@define-color popover_fg_color #18212b;\n'
            '@define-color dialog_bg_color #ffffff;\n'
            '@define-color dialog_fg_color #18212b;\n'
        )
        + '@define-color headerbar_backdrop_color @window_bg_color;\n'
        + '@define-color sidebar_backdrop_color @sidebar_bg_color;\n'
    )
    for version in ('gtk-3.0', 'gtk-4.0'):
        ver_dir = config / version
        path = ver_dir / 'settings.ini'
        parser = configparser.ConfigParser(interpolation=None)
        parser.optionxform = str
        if path.exists():
            parser.read(path)
        if 'Settings' not in parser:
            parser['Settings'] = {}
        settings = parser['Settings']
        settings['gtk-application-prefer-dark-theme'] = '1' if dark else '0'
        cur_gtk_theme = settings.get('gtk-theme-name', 'Adwaita')
        if cur_gtk_theme in ('Adwaita', 'Adwaita-dark'):
            settings['gtk-theme-name'] = 'Adwaita-dark' if dark else 'Adwaita'
        elif cur_gtk_theme in ('adw-gtk3', 'adw-gtk3-dark'):
            settings['gtk-theme-name'] = 'adw-gtk3-dark' if dark else 'adw-gtk3'
        if version == 'gtk-3.0':
            gtk_theme = settings.get('gtk-theme-name', gtk_theme)
        from io import StringIO
        output = StringIO()
        parser.write(output, space_around_delimiters=False)
        atomic_write(path, output.getvalue())
        dank_css = ver_dir / 'dank-colors.css'
        gtk_css = ver_dir / 'gtk.css'
        if dank_css.exists() or (gtk_css.exists() and 'dank-colors.css' in gtk_css.read_text(errors='ignore')):
            atomic_write(dank_css, gtk_dank_css)
    # Keep Ghostty and Alacritty HarmonyOS / HP-OS palettes synchronized with HP-OS mode.
    for prefix, target_name in (('harmonyos', 'harmonyos.toml'), ('hp-os', 'hp-os.toml')):
        alacritty_variant = config / 'alacritty' / 'themes' / f'{prefix}-{mode}.toml'
        if alacritty_variant.is_file():
            atomic_write(config / 'alacritty' / target_name, alacritty_variant.read_text())
    ghostty_variant = config / 'ghostty' / 'themes' / f'harmonyos-{mode}'
    if ghostty_variant.is_file():
        atomic_write(config / 'ghostty' / 'dms-theme.conf', f'theme = harmonyos-{mode}\n')
        try:
            subprocess.run(['pkill', '-USR2', 'ghostty'], check=False,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
        except (OSError, subprocess.SubprocessError):
            pass
    env = dict(os.environ)
    env['GSETTINGS_SCHEMA_DIR'] = '@schemas@'
    # Nix GLib otherwise falls back to a private keyfile when the host's dconf
    # module is unavailable. Portals and GTK apps read dconf, so use the module
    # built with our GLib rather than relying on the launching session's setup.
    env['GSETTINGS_BACKEND'] = 'dconf'
    env['GIO_EXTRA_MODULES'] = '@dconfModules@'
    buses = {env.get('DBUS_SESSION_BUS_ADDRESS', ''),
             'unix:path=' + env.get('XDG_RUNTIME_DIR', f'/run/user/{os.getuid()}') + '/bus'}
    for bus in sorted(buses - {''}):
        env['DBUS_SESSION_BUS_ADDRESS'] = bus
        for key, value in [('color-scheme', 'prefer-' + mode),
                           ('gtk-theme', gtk_theme)]:
            subprocess.run(['@gsettings@', 'set', 'org.gnome.desktop.interface', key, value],
                           env=env, check=True, timeout=10)
    atomic_write(state / 'hp-os/appearance-owner', str(os.getppid()) + '\n')
    atomic_write(state / 'hp-os/appearance-mode', mode + '\n')


if __name__ == '__main__':
    apply(sys.argv[1] if len(sys.argv) == 2 else '')
