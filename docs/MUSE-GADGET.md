# Running Meta Muse (musegadget) on biscuit

Notes from running Meta's Muse Linux gadget SDK
([facebookincubator/muse-gadget-sdk](https://github.com/facebookincubator/muse-gadget-sdk))
on an Echo Dot running this project, including its voice mode with the "Hey
Muse" wake word and the Action button. Community-tested on one unit; not an
official part of this project.

## Gotchas

- **`/opt` is only 14.4 MiB.** Don't install the SDK to its default
  `/opt/musegadget`. On the tested unit it lives in a virtualenv at
  `/var/lib/musegadget-venv` on the root filesystem.
- **Disable BlueZ's battery plugin.** Set
  `command_args="--noplugin=battery"` in `/etc/conf.d/bluetooth` and restart
  `bluetooth`.
- **Upgrade `ca-certificates-bundle`** and make sure the clock is right (see
  Known issues in the README), or TLS to the Muse service can fail.
- **Audio crackle / "playback queue full".** PipeWire resampling on the MT8163
  is bursty. Run the voice daemon with `PIPEWIRE_LATENCY=1920/48000` (40 ms at
  48 kHz), `MUSE_PA_LATENCY=0.2` and `MUSE_PLAYBACK_QUEUE_FRAMES=40`. On the
  tested unit all three are set in `/usr/local/bin/musegadget-voice-daemon.py`
  and passed to each voice call. The installed SDK doesn't read the last two,
  so the daemon runs calls through `/usr/local/bin/musegadget-voice-launch.py`,
  which applies them. The daemon also sets `XDG_RUNTIME_DIR=/run/pipewire` and
  `PULSE_RUNTIME_PATH=/run/pipewire/pulse`.

## Hardware hooks

| What | Where |
|---|---|
| Action button | `/dev/input/event0` (the `mt6779-keypad` device, `KEY_ASSISTANT`) |
| Light ring | write commands to the FIFO `/run/biscuit-ring/control`, e.g. `echo "play volume_step-05 2" > /run/biscuit-ring/control` (see `biscuit-ring.py` for the command list) |

OpenRC services: `musegadget` (pairing/commands) and `musegadget-voice`
(wake word, Action button, ring feedback; log in
`/var/log/musegadget-voice.log`). Check with
`rc-service musegadget status` and `rc-service musegadget-voice status`.
Full setup steps are in the SDK's
[Alpine / postmarketOS notes](https://github.com/facebookincubator/muse-gadget-sdk/tree/main/linux/docs).
