# Source this file, then run pyfish_enable in an interactive Fish shell.
set -g __pyfish_helper (path resolve -- (status dirname)/argparse_candidates.py)
set -g __pyfish_cache "$__fish_config_dir/pyfish-cache"

# Populate caller-owned context via stdout: completion key, script, import mode, args.
function __pyfish_context
    set -l words (commandline -pcx)
    set -q words[1]; or return 1
    set -l key (path basename -- "$words[1]")
    set -l script "$words[1]"
    set -l argstart 2
    set -l imports siblings
    if string match -qr '^python(3(\.[0-9]+)?)?$' -- "$key"
        set -l index 2
        for token in $words[2..]
            if test "$token" = --
                set index (math $index + 1)
                break
            else if not string match -qr '^-(B|E|I|O|OO|P|s|S|u|q|b|bb)$' -- "$token"
                break
            end
            if contains -- "$token" -I -P
                set imports isolated
            end
            set index (math $index + 1)
        end
        set -q words[$index]; or return 1
        set script "$words[$index]"
        string match -q -- '-*' "$script"; and return 1
        set argstart (math $index + 1)
    else
        string match -q '*.py' -- "$script"; or return 1
        if not string match -q '*/*' -- "$script"
            set script (command -s -- "$script"); or return 1
        end
        test -x "$script"; or return 1
    end
    string match -q '*.py' -- "$script"; or return 1
    test -f "$script"; or return 1
    # Keep the original .py pathname, including a possible symlink.
    if not string match -q '/*' -- "$script"
        set script "$PWD/$script"
    end
    printf '%s\0' "$key" "$script" "$imports" $words[$argstart..]
end

function __pyfish_collect
    set -g __pyfish_result
    set -l context (__pyfish_context | string split0); or return 1
    set -l current (commandline -ct | string collect -a)
    # Both registrations share this condition, which Fish evaluates once per
    # completion. A fixed, isolated interpreter reads the target as data only.
    set -g __pyfish_result (command /usr/bin/python3 -I -S -- "$__pyfish_helper" "$__pyfish_cache" "$context[2]" "$context[3]" "$current" $context[4..])
    set -q __pyfish_result[1]
end

function __pyfish_candidates
    printf '%s\n' $__pyfish_result[2..]
end

function __pyfish_choices_only
    test "$__pyfish_result[1]" = choices
end

function __pyfish_register
    set -l key "$argv[1]"
    if not contains -- "$key" $__pyfish_registered
        # No eval, and no completion definitions generated from source text.
        complete -c "$key" -n __pyfish_collect -a '(__pyfish_candidates)'
        complete -c "$key" -n __pyfish_collect -n __pyfish_choices_only -f
        set -ga __pyfish_registered "$key"
    end
end

function __pyfish_tab
    if not commandline -P; and not commandline -S
        set -l context (__pyfish_context | string split0)
        if set -q context[1]
            __pyfish_register "$context[1]"
        end
    end
    commandline -f complete
end

function pyfish_enable --description 'Enable Tab completion from Python argparse source'
    status is-interactive; or return 1
    test -x /usr/bin/python3; and test -f "$__pyfish_helper"; or return 1
    for mode in default insert
        if bind --user -M $mode \t >/dev/null 2>&1
            if not bind --user -M $mode \t | string match -q '* __pyfish_tab'
                printf 'pyfish: keeping your existing Tab binding in %s mode\n' "$mode" >&2
                return 1
            end
        end
    end
    for mode in default insert
        bind -M $mode \t __pyfish_tab
    end
end
