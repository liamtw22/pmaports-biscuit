# Gain chain, Echo to phone (the "Echo's side" of a Bluetooth call)

> **Since the rise_db change on this branch the "open" profile's rise is 9 dB/s, not 3.** Where this file says
> "current", "now" or "rise 3", it describes the tree as it was at 9d8f024; the "rise 9" columns are what the
> branch now does. The "Stock-derived tuning" profile is not changed.

Tree read: worktree `r350-v1.1-fixes`, `device/testing/device-amazon-biscuit/`
(paths below are relative to that folder). Nothing was run on a device. Every
number is marked **code** (read from the source), **measured** (computed from a
recording or a run, how stated) or **model** (an assumption).

## The chain, capsule to SCO

| # | Stage | Gain / ceiling | Where |
|---|-------|----------------|-------|
| 1 | Capsule, then the codec's analogue PGA (4 mics, A to D) | **+20 dB** by default (code). The Home Assistant control allows 10 to 30 dB in 0.5 dB steps; an invalid value falls back to 20 | `biscuit-mic-stream.sh:55` (`PGA_DB`), `:118-150` (`set_pga`, `set_pga_db`); run before every capture `:158` |
| 2 | Raw 8-channel capture, 16 kHz S24_3LE, no beamformer | 0 dB. The call branch takes ONE capsule, `--mic` = channel 6 (physical MK7, the centre mic) by default | `biscuit-mic-stream.sh:202-210` (`run_raw`); `biscuit-mic-hub.py:434` (`BISCUIT_CALL_MIC_CHANNEL`, default 6), `:437` (args), `:448-449` (raw capture), `:264-272` (tee to both branches) |
| 3 | Per-capsule factory calibration | x0.5 to x2.0 (-6 to +6 dB), from `/run/biscuit-miccal/gains`; ignored if outside that range | `biscuit-call-dsp.c:293-303` (read), `:375` (applied) |
| 4 | S24 to S16 | `/256`: full scale stays full scale (0 dB); clamp at +-32767 counts `input_clips` | `biscuit-call-dsp.c:59-68`, `:375`, `:379` |
| 5 | High-pass 80 Hz (one-pole; the "stock" profile uses a 3-section biquad instead) | about 0 dB in the passband (code; the biquad passband gain was not measured) | `biscuit-call-dsp.c:22-26`, `:27-56`, `:377` |
| 6 | Echo canceller (SpeexDSP, tail 3840 samples = 240 ms) | 0 dB for the near end; subtracts the speaker reference. Reference = rendered-speaker history when it matches the pilot, else hardware channel 7 | `biscuit-call-dsp.c:385`, `:366-373` |
| 7 | Residual-echo suppressor (ours) | **1.0 (0 dB)** unless the far end is playing; then down to **-40 dB**. Applied AFTER the AGC, multiplied into its ramp. No reference means no suppression | `biscuit-call-dsp.c:81-148` (`res_frame`), `:390`, `:405` |
| 8 | SpeexDSP preprocessor: noise suppression and speech probability only | noise attenuated by up to **-15 dB** (`noise=-15`); its own AGC is OFF (`SET_AGC no`), dereverb off. Speech passes at about 0 dB. It also supplies `prob` | `biscuit-call-dsp.c:263` (`noise = -15`), `:311`, `:314`, `:391-393` |
| 9 | **Our AGC** (float, after the preprocessor) | start **+20 dB**, range **-12 to +30 dB**, target **-20 dBFS** for active speech; rise **3 dB/s**, fall **6 dB/s** (details below) | `biscuit-call-dsp.c:177-214` (agc), `:255` (defaults), `:278-281` (args), `:325-326` (init), `:395` (use) |
| 10 | Peak limiter (ours) | **ceiling 29204 = -1 dBFS** (`LIM_CEILING`); 1 ms look-ahead (16 samples), steps down only, release 50 ms | `biscuit-call-dsp.c:215-247`, `:408-414`. A last clamp at the ceiling counts `limited=` |
| 11 | Hub: mute | silence if `/run/biscuit-audio/muted` is not `0`; otherwise unity | `biscuit-mic-hub.py:181-196`, `:225`, `:400` |
| 12 | Feed to PipeWire: `biscuit-mic-client.py call` into `aplay -D hw:Loopback,1,0 -f S16_LE -r 16000 -c 1`; the capture side of that loopback is the PipeWire source `biscuit_mic` (S16LE, 16 kHz, mono, session priority 2000) | 0 dB (code: nothing in the package sets a source or stream volume) | `biscuit-call-pump.py:13-17`; `10-biscuit-sink.conf:30-45`; `biscuit-mic-pump.initd:7` |
| 13 | `biscuit-btcall` TX thread opens ALSA `default` (type pipewire) for capture at 16 kHz (mSBC) or 8 kHz (CVSD), S16 mono | 0 dB in our code. For CVSD, PipeWire resamples 16 to 8 kHz (model: unity) | `biscuit-btcall.c:410-411`, `:429-431` (`pcm_open(&mic, ta->micdev ...)`); `biscuit-btcall.initd:35` (`--duplex`); `biscuit-btcall.c:1081-1082` (`--duplex` = `default`); `asound.conf:44-46` |
| 14 | Encoder: mSBC (libsbc, `sbc_encode`, 3 frames of 120 samples per 22.5 ms) or CVSD (`cvsd_encode`) | no gain stage written; mSBC is a transform codec (level-preserving apart from quantisation noise); CVSD is a delta modulator (step 10 to 1280 counts, see `biscuit-cvsd.h:33-37`; its response to level was not tested) | `biscuit-btcall.c:380-400`; `biscuit-cvsd.h:149-179` |
| 15 | `snd_pcm_writei` to `btsco` (= `hw:0,3`, the BTCVSD driver) and out of the controller | none | `biscuit-btcall.c:436`, `:495`; `asound.conf:144-149` |

`--gain` in `biscuit-btcall.c` (`:961-968`, default 1.0 at `:1062`) is applied to
the RECEIVE side (`pcm_rx`, the phone's voice to the Echo's speaker) only. It has
no effect on transmit.

## The AGC, in detail (stage 9)

All **code** unless stated.

* **What it measures.** The mean power of the preprocessor's output over frames
  that count as active speech: `prob >= 50` AND no far-end audio about
  (`sup.env < RES_ACTIVE`, i.e. the reference power under -50 dBFS, with its
  800 ms tail) AND frame power at or above **`AGC_FLOOR` = -54.95 dBFS**
  (`3.2e-6` of full-scale power, `:181`, tested at `:206`). A frame under that
  floor is ignored: it neither moves the level estimate nor the gain.
* **Level estimate.** Running mean of those frame powers, averaged over the last
  `AGC_MEMORY` = 125 counted frames (1 s of counted speech) (`:182`, `:208`).
* **Target and range.** `want = target - level` (dB), clamped to
  **[-12, `max_gain_db`]** (`:195`, `:209-210`). Defaults and profile "Open-source
  defaults": target **-20 dBFS**, max **+30 dB** (`biscuit_call_profile.py:13`,
  `biscuit-call-dsp.c:255`, `:266`). The settings page also offers "Stock-derived
  tuning" (from the owner's own Fire OS 6 `AFE.cfg`: target, max gain = constant +
  max gain, rise and fall from that file, `biscuit_call_profile.py:100-103`); its
  numbers are not in this repository and were not determined. The profile that the
  11 s call used is not recorded; the default is "open" (`biscuit-mic-hub.py:422`,
  `:436`).
* **Starting gain.** `target - AGC_TALKER_DBFS` clamped to the range, with
  **`AGC_TALKER_DBFS` = -40 dBFS**, "the talker at MK7 on the 2026-09-27 call"
  (`:183`, `:198`). With the defaults that is **+20 dB**, and the log line says so
  (`:332`).
* **Slew.** `rise` 3 dB/s and `fall` 6 dB/s, as per-frame steps of 0.024 and
  0.048 dB (`:196-197`, `:211`). The gain moves ONLY on counted frames (`:206` returns
  early otherwise). So the rise is 3 dB per second of counted speech, not per
  second of call: from +20 to +30 takes 417 counted frames, 3.3 s of speech above
  the floor.
* **Applied** as a per-frame linear ramp from the previous frame's gain
  (`:403-407`), times the residual-echo gain, then the limiter.
* **Limiter** (stage 10): no sample can leave above 29204 counts (-1 dBFS).

## What the code does for a far talker and a near one

Level at the capsule means the mean power of a talker's active frames, in dBFS,
after the 80 Hz high-pass. How levels map to distance is in `MEASURE.md`; the
short version is **measured** from the owner's own raw captures of 2026-09-24
(qual-0924, raw 8-channel, MK7, codec PGA at its default): about **-51.6 dBFS at
1 m**, **-57.4 at 4 m**, **-57.7 at 8 m**, room noise **-69.6 dBFS**. The
2026-09-27 call that sets `AGC_TALKER_DBFS` had its talker at **-40 dBFS** (the
constant's comment), 11 dB louder than the owner at 1 m.

* **Near, 0.5 m (about -45.6 dBFS: model, 1 m plus 6 dB).** The AGC wants
  +25.6 dB and is allowed it (range to +30). Starts at +20, climbs about 3 dB per
  second of speech, reaches target. Active speech is sent at about -20 dBFS,
  speech peaks at about -3 dBFS (**measured**, run on the owner's 1 m recording
  raised by 6 dB): below the -1 dBFS limiter ceiling, so the limiter hardly acts.
* **Far, 2 m and beyond (-54 dBFS and lower).** Two things happen, both from the
  code:
  1. The talker is **under the AGC's own measurement floor**. The floor
     is -54.95 dBFS; the owner's speech frames at 4 m sit around -57 on average,
     and only about 8% of them (measured at the capsule: 3 to 37 of 137 to 228
     active frames per capture, 72 of 892 over five captures) reach it. So the gain barely moves from its
     starting +20 dB (measured: +20.0 to +20.6 dB after 36 s at 4 m and 8 m, with
     the proxy library, see `MEASURE.md`). The gain is then a **fixed +20 dB**,
     not the AGC's +30 ceiling and not the target.
  2. Even at the +30 dB ceiling a talker at -57 dBFS is sent at -27 dBFS, 7 dB under
     the -20 target. `want` reaches the +30 ceiling at a level of -50 dBFS, so the
     target is out of reach for any talker further than roughly 0.7 to 0.8 m
     (model: from the 1 m measurement at 3 to 6 dB per doubling). At 1 m, -51.6, it
     already wants +31.6.
* **Rise in a short call.** The gain climbs only while counted speech frames
  arrive. In an 11 s call with a few seconds of speech, at most a few dB of the
  10 dB between the start (+20) and the ceiling (+30) is traversed, and for a
  talker at 2 m or beyond fewer counted frames means a slower climb: the closer
  the talker, the faster the AGC reaches its target, which is the opposite of what
  a far talker needs.

## Is the phone's volume applied anywhere?

**No.** Searched the device folder for `VGM`, `VGS`, `mic volume`,
`microphone volume`, `--volume`, `wpctl`, `set-volume`, and read
`biscuit-btcall.c`, `biscuit-btvolume.py` and `biscuit-btaudio.sh`:

* The call audio never goes through a bluealsa PCM (the header of
  `biscuit-btcall.c`, lines 1-58: it is a CVSD or mSBC bitstream in a shared SRAM
  window, `hw:0,3`), so a bluealsa volume property would have nothing to scale.
* `biscuit-btvolume.py` bridges only A2DP sinks (`is_a2dp_sink`, `:149-151`,
  `:310`, `:341`, `:346`) to the Echo's speaker volume. It does not touch the HFP
  speaker or microphone gain.
* No code reads or sends `AT+VGM` / `AT+VGS`. A phone's call-volume slider
  therefore changes the phone's earpiece or speaker volume for what it plays of
  the Echo's voice; it cannot make the Echo's microphone louder. (That the phone
  behaves this way was not tested: it is the usual HFP meaning, from general
  knowledge, not from a record here.)

So: **nothing the listener can do on the phone compensates a quiet uplink.**

## What biscuit-dsp.c does for the call

Nothing in the uplink. It is the speaker DSP (correction, loudness push,
compressor, limiter). For a call it only holds the codec open (`dsp_call`,
`biscuit-btcall.c:791-802`; `biscuit-dsp.c:157-165`, `:1263-1295`) so that the echo
reference keeps one generation, and it publishes the rendered speaker history that
the call DSP uses as the echo reference (`biscuit-echo-reference.c`).

## What could not be determined

* **The profile and the codec PGA on the 11 s call.** Profile defaults to "open"
  (target -20, max +30, rise 3, fall 6). The PGA is 20 dB unless the Home Assistant
  control was changed. Not recorded for that call; no device access.
* **The talker's distance on that call**, and the friend's listening level and
  device (second-hand report, `v101-short/session-notes.md`).
* **Whether PipeWire applies any gain** on the way from `biscuit_mic` to
  `default`, or which source is the default during a call (the USB gadget appears
  as a second source; `biscuit_mic` has session priority 2000, `10-biscuit-sink.conf:43`).
  The package sets none; the running Echo was not read.
* **What the phone does to the received uplink** (its own noise suppression or
  AGC, mSBC decoder, the friend's speaker), and **CVSD**: the call was mSBC; the
  CVSD encoder's level response was not tested.
* **Stock-profile numbers** (they live in the owner's `AFE.cfg` on the device).
* **Results with the real libspeexdsp.** The numbers marked "proxy" in
  `MEASURE.md` come from a local SpeexDSP-family source (Rockbox's copy of Speex
  1.2rc1 with the multi-channel echo canceller and preprocessor), not from
  libspeexdsp 1.2.1. The AGC is our own code and behaves the same; the speech
  probability and the noise suppression are the library's, and the real library
  should confirm the numbers.
