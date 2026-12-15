# Microphone push-to-talk

`./wrapper.sh` starts the daemon, compiling it on first use or after a source
change. Binaries live in `${XDG_CACHE_HOME:-$HOME/.cache}/mic-ptt`; they are not
managed by chezmoi and can be deleted to force a rebuild. No packages are
installed automatically. On Arch the build uses `go`, `gcc`, `pkgconf`,
`libpulse`, and `libxcb`. The user session needs read access to the configured
`/dev/input/event*` and Steam controller `/dev/hidraw*` devices.

- Glove80 F14, Steam controller R5, and controller/XTEST Insert are aggregated
  as one hold. Unrelated keyboards are not eligible. XTEST requires XWayland/X11.
- Only Discord (Phoenix or legacy Electron) and `yurios-desktop-shell` capture
  streams are muted. A deliberate release plays the cue only if the active
  Discord client's log indicates a connected voice call, not just a screen share.
  Phoenix uses `discord/phoenix/logs/discord-desktop.log`; legacy Discord uses
  `discord/logs/renderer_js.log` under `${XDG_CONFIG_HOME:-$HOME/.config}`.
  The cue is uploaded once so the audio server can play it without the daemon
  continually feeding a playback stream.
- `./wrapper.sh --check` checks PulseAudio and reports Discord call state without
  controlling audio or reading input. Don't run a second daemon alongside the
  service.

Hyprland starts `mic-push-to-mute.service`. When chezmoi changes the daemon or
unit, it prebuilds and restarts the service if it is active. Use
`journalctl --user -u mic-push-to-mute.service` for logs.
