#!/bin/sh
set -eu

cd -- "$(dirname -- "$0")"
cache=${XDG_CACHE_HOME:-"$HOME/.cache"}/mic-ptt
inputs=$(sha256sum go.mod ./*.go ./*.c ./*.h release.wav)
key=$(printf '%s\n' "$(uname -m)" "$inputs" | sha256sum)
binary=$cache/mic-ptt-${key%% *}

if [ ! -x "$binary" ]; then
    umask 077
    mkdir -p -- "$cache"
    (
        flock 9
        [ ! -x "$binary" ] || exit 0
        tmp=$(mktemp "$cache/.build.XXXXXXXX")
        trap 'rm -f -- "$tmp"' EXIT
        trap 'exit 1' HUP INT TERM
        CGO_ENABLED=1 go build -trimpath -o "$tmp" .
        chmod u+x "$tmp"
        mv -f -- "$tmp" "$binary"
    ) 9>"$cache/build.lock"
fi

[ "${1:-}" != --build-only ] || exit 0
exec "$binary" "$@"
