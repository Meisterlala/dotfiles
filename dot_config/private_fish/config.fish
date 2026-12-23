if status is-interactive
    # Commands to run in interactive sessions can go here
end

# Raise max open files on macOS (default 256 is too low for nvim's file watchers/swap/sockets)
if test (uname) = Darwin
    ulimit -n 32768
end

# General abbr
abbr -a .. 'cd ..'
abbr -a cc "claude"
abbr -a oc "jai -j opencode opencode"
abbr -a oca "jai -j opencode opencode --auto"
abbr -a co "codex"
abbr -a v "nvim"
abbr -a z "zellij"
abbr -a zd "zellij --layout dev"
abbr -a watch "watch -c -n 1 --"

# Initialize zoxide if installed
# Initialize zoxide and let it override cd.
if command -q zoxide
    # Work around fish 4.x + zoxide reading missing $__fish_data_dir/functions/cd.fish.
    # Define zoxide's internal "real cd" copy from fish's loaded cd function instead.
    if not functions -q __zoxide_cd_internal
        functions cd |
            string replace --regex -- '^function cd\s' 'function __zoxide_cd_internal ' |
            source
    end

    zoxide init fish --cmd cd | source
end

# Initialize carapace if installed
if command -q carapace
    carapace _carapace fish | source
end

# Aliases for eza if installed
if command -q eza
    alias ls 'eza -h --icons --grid'
    abbr -a ll 'eza -lah --icons --grid'
    abbr -a tree 'eza --tree --icons'
end

# Initialize direnv if installed
if command -q direnv
    direnv hook fish | source
end

# Greeting
set -g fish_greeting ''

# Set up fzf
set -g fzf_history_opts --with-nth=4..
# And load its key bindings
if functions -q fzf_key_bindings
    fzf_key_bindings
end

# Set up tide prompt
set -g tide_right_prompt_items status cmd_duration context jobs direnv bun node python rustc java php pulumi ruby go gcloud distrobox toolbox terraform aws nix_shell crystal elixir zig shlvl

# Catppuccin Frappé Palette
set -g ct_rosewater f2d5cf
set -g ct_flamingo eebebe
set -g ct_pink f4b8e4
set -g ct_mauve ca9ee6
set -g ct_red e78284
set -g ct_maroon ea999c
set -g ct_peach ef9f76
set -g ct_yellow e5c890
set -g ct_green a6d189
set -g ct_teal 81c8be
set -g ct_sky 99d1db
set -g ct_sapphire 85c1dc
set -g ct_blue 8caaee
set -g ct_lavender babbf1
set -g ct_text c6d0f5
set -g ct_subtext1 b5bfe2
set -g ct_subtext0 a5adce
set -g ct_overlay2 949cbb
set -g ct_overlay1 838ba7
set -g ct_overlay0 737994
set -g ct_surface2 626880
set -g ct_surface1 51576d
set -g ct_surface0 414559
set -g ct_base 303446
set -g ct_mantle 292c3c
set -g ct_crust 232634

fish_config theme choose catppuccin-frappe

# Load local Python argparse completion after the other keybindings.
if status is-interactive; and test (uname -s) = Linux; and test -x /usr/bin/python3
    source "$__fish_config_dir/pyfish/pyfish.fish"; and pyfish_enable
end
