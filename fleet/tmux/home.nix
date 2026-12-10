# Shared tmux server defaults tuned for Eternal Terminal (et), tmux -CC,
# inline graphics (Kitty/Sixel), OSC 52 clipboard, and desktop notifications.
{ config, lib, ... }:
{
  config = lib.mkIf config.programs.hp-os-fleet.enable {
    programs.tmux = {
      enable = lib.mkDefault true;
      terminal = lib.mkDefault "tmux-256color";
      extraConfig = lib.mkBefore ''
        set -g default-terminal "tmux-256color"
        set -g allow-passthrough on
        set -g set-clipboard on
        set -g mouse on
        set -g history-limit 50000
        set -sg escape-time 10
        set -g focus-events on
        set -s extended-keys on
        set -as terminal-features "xterm*:extkeys:clipboard:hyperlinks,xterm-256color:RGB:sixel:extkeys:clipboard:mouse:hyperlinks,tmux-256color:RGB:sixel:extkeys:clipboard:hyperlinks,xterm-ghostty:RGB:extkeys:clipboard:hyperlinks,xterm-kitty:RGB:extkeys:clipboard:hyperlinks,wezterm:RGB:sixel:extkeys:clipboard:hyperlinks"
        set -g window-size latest
        setw -g aggressive-resize on
        set -g detach-on-destroy off
        set -ga update-environment " COLORTERM TERM_PROGRAM"
      '';
    };
  };
}
