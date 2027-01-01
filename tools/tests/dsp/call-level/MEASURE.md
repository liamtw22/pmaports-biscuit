# Measuring the level the Echo sends to the phone

> **Since the rise_db change on this branch the "open" profile's rise is 9 dB/s, not 3.** Where this file says
> "current", "now" or "rise 3", it describes the tree as it was at 9d8f024; the "rise 9" columns are what the
> branch now does. The "Stock-derived tuning" profile is not changed.

Everything here runs on the PC, with no Echo. Marks: **measured** (computed from a
recording or a run, how stated), **model** (assumption), **proxy** (run with the
SpeexDSP builds described under "What was and was not run").

## What it measures

For a given talker level at the capsule (dBFS), the harness feeds
`biscuit-call-dsp` the 8-channel capture the call branch reads, with
`BISCUIT_CALL_GAIN_TRACE` set, and reports:

* the **gain trace**, one line per 128-sample frame (8 ms): `frame,prob,agc_gain_db,res_gain_db`
  (`biscuit-call-dsp.c:347-349`, `:396-398`; `prob` is SpeexDSP's speech
  probability in percent, `agc_gain_db` our AGC's gain, `res_gain_db` the
  residual-echo suppressor's gain, 0 when nothing is suppressed);
* the **speech level sent**: mean power, in dBFS RMS, of the output over the
  *active* frames, which are the frames at least 10 dB above the room noise at
  the capsule (after the 80 Hz high-pass). The same rule sets the talker level, so
  a recorded talker and a synthetic one are comparable. Also this level over the
  first and last third of the active frames (the start of a call against its
  settled state), over the frames after the gain has settled, and per 2 s;
* the **peak** of the output, the count of samples above the limiter ceiling
  (29204, -1 dBFS; must be 0), and samples at full scale;
* the AGC's start, final and maximum gain, and how long it took to settle.

## The harness

All in the worktree, `tools/tests/dsp/call-level/` (not committed by me):

* `build-call-dsp.sh [OUTDIR]`: builds `biscuit-call-dsp.c` + `biscuit-echo-reference.c`
  with the APKBUILD's line (`APKBUILD:402-404`: `-O2 -I"$srcdir" ... -lspeexdsp -lm`) plus
  `-I$SPEEXDSP_PREFIX/include -L$SPEEXDSP_PREFIX/lib` and an rpath. Exits 3 if
  `SPEEXDSP_PREFIX` is unset. `CALL_SRC=<dir>` builds a copy of the two files
  (that is how a one-constant variant is measured without touching the tree).
* `call_level.py`: makes the capture (channel `--mic` = talker + room noise, 128-frame
  blocks, 8 channels of S24_3LE, channel 7 silent so the hardware reference is
  used and there is no far end), runs the binary, analyses. Stdlib only. Examples:

      SPEEXDSP_PREFIX=$P sh tools/tests/dsp/call-level/build-call-dsp.sh /tmp/cl
      python3 -I -B tools/tests/dsp/call-level/call_level.py --binary /tmp/cl/biscuit-call-dsp \
          --speech talker.wav --talker-dbfs -45.6 -54.5          # 0.5 m and 2 m
      python3 -I -B tools/tests/dsp/call-level/call_level.py --binary /tmp/cl/biscuit-call-dsp \
          --raw8 recording.raw --gain-db -2.9                     # a recorded 8-channel capture

  `--speech` takes a 16-bit mono WAV at 16 or 48 kHz; without it a synthetic
  speech-like signal is used (deterministic). `--dsp-args '--target-db -18'`
  passes more arguments to the binary.
* `test_call_level.py`: the unittest, skipped with a clear message unless
  `SPEEXDSP_PREFIX` is set and the build works (also skipped on Windows). It
  asserts: no sample over 29204 for talkers at 0.1 m and 20 dB hotter; the 0.5 m
  talker sent within 3 dB of the -20 target once settled; over a 12 s call the 2 m
  talker sent not more than 10.5 dB under the 0.5 m one and not under -31.5 dBFS;
  with only the far end playing, the AGC does not move and the far end is
  attenuated by at least 15 dB (a sanity bound, see below). It runs the binary
  with the arguments of the "open" profile read from `biscuit_call_profile.py` (what
  `biscuit-mic-hub.py:437-441` passes), so a change of the profile's `rise_db` is
  what it measures; `CALL_SRC=<dir>` builds and reads a variant copy of the C
  files and the profile. The first seconds of the 2 m call are printed, not
  asserted. Before the change (`rise_db` 3) the two 2 m assertions fail (-32.5 dBFS,
  11.2 dB under 0.5 m); with `rise_db` 9, the profile's value now, they pass (-30.0, 9.5 dB), as they do with a start
  gain of +23 or +26 dB (**proxy**, 12 s synthetic speech). `call_level.py
  --profile biscuit_call_profile.py` does the same on the command line.

## How 0.5 m and 2 m map to talker levels

**Measured, 1 m, 4 m and 8 m.** The owner's own voice, raw 8-channel captures of
2026-09-24 (`qual-captures/qual-0924/`: `near-quiet_*` at 100 cm, `far-quiet_*` at
400 cm, `far8-quiet_*` at 800 cm, quiet room, Echo volume 47, codec PGA at its
default). Computed here (Python/numpy, channel 6 = MK7, the call microphone,
80 Hz one-pole high-pass as in the DSP, frames of 128 samples, prompt windows
-0.5 to +1.5 s around each cue; "active" = frames 10 dB or more over the median
power outside the windows):

| distance | captures | active speech at MK7 | range | window average | room noise | peak in windows |
|---|---|---|---|---|---|---|
| 1 m | 7 | **-51.6 dBFS** | -49.5 to -53.1 | -57.7 | -69.6 | -34.0 |
| 4 m | 5 | **-57.4 dBFS** | -56.5 to -57.9 | -64.2 | -69.8 | -44.6 |
| 8 m | 5 | **-57.7 dBFS** | -56.1 to -60.8 | -63.9 | -72.2 | -43.6 |

The window averages are close to the figures the earlier work quoted (-56 to -57 at 1 m,
about -63 at 4 to 8 m: `qual-captures/sit-0927/speech_level.py`, which averages 7
mics and does not high-pass). Between 1 m and 4 m the level falls 5.8 dB over two
doublings, **2.9 dB per doubling**, half the free-field 6. From 4 m to 8 m it does
not fall: the room (reverberant field) and a talker raising their voice (the
earlier notes: "the 4 m and 8 m rows are nearly equal, and so are the raw speech
peaks") keep it up. At 4 m and 8 m the active-frame mean is also biased upward,
because frames within 10 dB of the noise are dropped.

**Model, 0.5 m.** No recording at 0.5 m. Free field, 6 dB per halving from the
measured 1 m: **-45.6 dBFS**. Near the device the direct sound dominates, so this
is a fair reading; if anything the level is higher. (Other anchors: the talker the
AGC constant was set for, "MK7 on the 2026-09-27 call", is **-40 dBFS**, about
11.6 dB louder than the owner at 1 m, which a free-field distance of about 0.3 m
would give; the 2026-09-11 note records speech "about one foot from the Echo" with
no level.)

**Model, 2 m.** No recording at 2 m. Two readings:

* **-54.5 dBFS**: the measured 1 m and 4 m joined at the measured 2.9 dB per doubling.
  This is the central figure and the one the test uses.
* **-57.6 dBFS**: the free-field rule, 6 dB per doubling from 1 m. 12 dB under the
  0.5 m figure, the number the task named. The measured 4 m level (-57.4) shows
  the room does not follow it out to 2 m, so this is the pessimistic bound.

So: 0.5 m is **-45.6**, 2 m is **-54.5** (pessimistic -57.6), 12 dB apart in the
free-field model and 8.9 dB apart in the room curve. All of this holds only for the
default codec PGA of 20 dB (`biscuit-mic-stream.sh:55`); another PGA shifts every
level by the same number of dB.

## What was and was not run

**Not run: libspeexdsp 1.2.1** (the version on the Echo): it is not on the PC and a download of it was not approved.

**Run with a real library, 1.2~rc1.2.** With the owner's approval (2026-12-18) two packages were downloaded from the
Ubuntu archive with `apt-get download` in WSL (Ubuntu 22.04, amd64), unpacked with `dpkg -x` into an empty folder, and
not installed:

| package | version | size (bytes) | sha256 |
|---|---|---|---|
| `libspeexdsp1` | 1.2~rc1.2-1.1ubuntu3 | 42488 | `88e64bffabdaed0be1040e31cb1438b6430f8ccff975da895f42f45265256ca3` |
| `libspeexdsp-dev` | 1.2~rc1.2-1.1ubuntu3 | 51568 | `d1781cae63aec1db02c797ad138520b38d0a78a913211601d67cc56c90e382a1` |

`libspeexdsp.so.1.5.0`; `speexdsp.pc` says 1.2rc1; a float build. The dev package includes `speex/speex_types.h` and does
not ship it (`libspeex-dev` does), so `build-call-dsp.sh` adds a four-typedef header from its own `shim/` folder;
the library is untouched. Every table below (levels, variants, echo, steadiness, noise, loud talkers) and the unit test
were repeated on it (`real/results-real.txt` in the work folder). **Every figure equals the proxy's to the printed
0.1 dB** (for example the 11 s call at 2 m: base -33.6, rise 9 -29.8; the echo case 45.5 to 44.2 dB). That is what two
builds of the same 1.2rc1-era sources give, so the proxy is a faithful copy of that library. It says nothing about how
1.2.1 differs: that is a newer release, and the preprocessor's speech probability and the canceller are what could
differ.

**Run instead: a proxy, and it is NOT libspeexdsp 1.2.1.** (Not Rockbox's fixed-point
build either: it is a floating-point build.) A float build of the DSP files of the
Speex 1.2rc1 tree that Rockbox carries in WSL (`/opt/rbbuild/.../libspeex`: `mdf.c`, `preprocess.c`,
`filterbank.c`, `fftwrap.c`, `kiss_fft*.c`, `smallft.c`), with the missing
control constants added by hand to a copy of its trimmed headers, in
`gain/scratch/proxy-speex/` (outside the worktree; not for the repository). It
builds `biscuit-call-dsp.c` unmodified. How far it can be trusted:

* the AGC, the limiter, the residual-echo suppressor and the frame loop are our
  code and run unchanged; what the library supplies is the echo canceller, the
  noise suppression (-15 dB) and the speech probability;
* on the recorded 2026-09-27 far-end speech (`calls-0927/scratch/speech_in.raw`:
  far end -11.1 dBFS at the speaker reference, echo -29.6 dBFS at the mic, the
  numbers `biscuit-call-dsp.c:84-86` quote) the proxy gives a coupling loss of
  **45.5 dB**; the code comment gives 46.5 dB (`:101-103`) for the real library "on
  the recorded call". Within about 1 dB, so the canceller and suppressor behave alike there;
* on the code comment's own replay (`:171-175`: near-end speech sent at -21.0,
  -22.9, -24.5, -29.9 dBFS for talkers 0, 6, 10, 15 dB under -40), the proxy
  with the owner's voice gives -21.4 at -45.6 and -28.0 at -51.6, and extrapolating
  to -50 and -55 about -26 and -32 to -34: the comment's numbers are 2 to 4 dB higher
  at the quiet end, the same direction, because speech differs (more frames above
  the floor) and possibly because of the library. Treat the **absolute** levels below
  as good to a few dB and the **differences between variants** as better than that;
* the real library should confirm all of it (`SPEEXDSP_PREFIX`).

## Results, proxy, current tree

Talkers set from the owner's recordings, shifted in level (the whole capture, noise
included, so the noise floor moves with it; the active-frame rule is unaffected).
Source: `near-quiet_032504` (1 m), `far-quiet_033046` (4 m), `far8-quiet_033627`
(8 m), 36 s each, run through the unchanged `biscuit-call-dsp.c`, default arguments
(target -20, ceiling +30, rise 3, fall 6), `--hardware-reference`. Sent levels are
dBFS, mean power over the active frames; "first third" is the first third of the
active frames of the capture.

| talker | level at capsule | sent, all | first third | last third | peak | over -1 dBFS | AGC start to end |
|---|---|---|---|---|---|---|---|
| 0.3 m class (1 m + 10 dB) | -41.6 | -19.9 | -20.7 | -20.1 | -2.1 | 0 | +20.0 to +22.5 |
| **0.5 m** (1 m + 6 dB, model) | -45.6 | **-21.4** | -23.9 | -20.9 | -2.9 | 0 | +20.0 to +25.6 |
| **1 m**, recorded | -51.6 | **-28.0** | -30.8 | -26.4 | -10.3 | 0 | +20.0 to +27.1 |
| **2 m**, 1 m - 2.9 dB (central) | -54.5 | **-32.4** | -34.4 | -31.4 | -14.8 | 0 | +20.0 to +24.8 |
| 2 m, 4 m + 2.9 dB (cross-check) | -54.3 | -34.0 | -34.2 | -34.4 | -19.7 | 0 | +20.0 to +22.5 |
| 4 m, recorded | -57.2 | -38.1 | -37.6 | -39.2 | -23.3 | 0 | +20.0 to +20.6 |
| 8 m, recorded | -58.0 | -39.2 | -38.8 | -40.1 | -25.0 | 0 | +20.0 to +20.2 |

Read: the target is -20. The AGC reaches it only for a talker at about 0.5 m or
closer. At 1 m the call is sent 8 dB low (and 11 dB low in its first third), at 2 m
12 to 14 dB low, at 4 m 18 dB low. At 4 m and 8 m the gain did not leave its start
(+20.0 to +20.6 dB after 36 s): those talkers are mostly under the AGC's
-54.95 dBFS measuring floor and are never measured (`CHAIN.md`). The limiter does
not act in any of these (peaks -2.1 dBFS and lower, nothing at the ceiling).

An 11 s call, with five different synthetic-voice (Windows TTS) phrases as the
talker and noise at -70 dBFS (**proxy**, `gain/scratch/results-11s.txt`), tells the
same: sent per 2 s bin, 0.5 m -25.3, -23.0, -21.5, -22.6, -21.3, -20.8; 1 m -31.6 to
-26.7 (climbing about 1 dB per 2 s); 2 m -34.9 to -32.4; 4 m about -38 throughout.
In the first 4 s of an 11 s call at 1 m the Echo sends 10 to 12 dB below target.

Synthetic speech and TTS speech give the same pattern (differences under 2 dB at
each level), so the finding does not hang on one speech source. Both are in
`gain/scratch/results-synthetic.txt` and `results-tts.txt`.

## Variants measured (what a change would do)

Same recordings, same procedure, with `AGC_TALKER_DBFS` changed in a scratch copy
(`CALL_SRC`): -46 (start gain +26 dB at the -20 target) and -50 (+30, the ceiling).
**Proxy**, tables in `gain/scratch/table-base-t46.txt` and `table-t50.txt`.

| talker | base (-40, start +20) | -46 (start +26) | -50 (start +30) |
|---|---|---|---|
| 0.3 m class, sent | -19.9 | -19.1 | -18.0 |
| 0.5 m, sent / first third | -21.4 / -23.9 | **-20.4 / -20.6** | -19.7 / -18.6 |
| 1 m, sent / first third | -28.0 / -30.8 | **-23.1 / -24.8** | -22.3 / -22.4 |
| 2 m (1 m - 2.9), sent | -32.4 | **-26.5** | -25.1 |
| 2 m (4 m + 2.9), sent | -34.0 | **-28.0** | -25.3 |
| 4 m, sent | -38.1 | -32.1 | -28.5 |
| 8 m, sent | -39.2 | -33.2 | -29.3 |
| samples over the -1 dBFS ceiling (every case above) | 0 | 0 | 0 |
| peak at 0.5 m / 0.3 m class | -2.9 / -2.1 | -2.9 / -2.1 | -2.3 / -1.0 (at the ceiling) |

Loud talkers, TTS speech, 11 s, proxy: at -35, -30 and -20 dBFS (0.1 m and louder)
the peak is -1.0 dBFS (the limiter's ceiling) and **0 samples above it** both on the
current tree and with -46; with -46 the first third is 3.0 to 1.1 dB hotter than now
(-15.1 against -18.1 at -35 dBFS), the gain falls from +26 at the same 6 dB/s.

Echo, with the start gain as the only difference (`gain/scratch/results-echo*.txt`,
proxy, hardware reference, far end only, near end silent):

| capture | far end (reference) / echo at mic | base | -46 | -50 |
|---|---|---|---|---|
| `speech_in.raw`, 79 s of far-end speech, the 2026-09-27 echo case | -11.1 / -29.6 dBFS | 45.5 dB | **42.5 dB** (-3.0) | 39.7 dB (-5.8) |
| first 90 s of `call_in.raw`, the recorded call (poor cancellation with the hardware reference in all variants) | -18.4 / -36.0 dBFS | 15.9 dB | 12.9 dB (-3.0) | 11.7 dB (-4.2) |
| synthetic distorted echo path (the unit test) | -14 dBFS, path -18.5 dB with a 5-tap tail | 31.7 dB | 25.7 dB (-6.0) | 21.7 dB (-10.0) |

In these far-end-only runs the AGC gain stayed at its start gain (the synthetic
test: exactly; `speech_in.raw`: at most +2.2 dB over 79 s, +20.0 to +22.2 with the
current constant, +26.0 to +26.4 with -46, +30.0 with -50), so the echo-return
cost is the start gain's, as designed: echo frames do not count towards the AGC.

## Further variants: start gain +23, faster rise (proxy, not libspeexdsp 1.2.1)

Added on the coordinator's request. Same recordings and procedure as above. "Rise 6"
and "rise 9" are the unchanged binary run with `--rise-db 6` / `--rise-db 9`; that is
the argument the hub passes from `OPEN['rise_db']` in `biscuit_call_profile.py:13`
(the C default of 3 at `biscuit-call-dsp.c:255` is only used when no argument is
given). "-43" is `AGC_TALKER_DBFS -43.f`, start gain +23 dB. Tables are sent level,
dBFS, over all active frames / over the first third of them.

**Owner's recordings, 36 s** (`gain/scratch/table-*.txt`, `results-rise.txt`,
`results-t43.txt`):

| talker | current | -43 | rise 6 | rise 9 | -46 | -50 |
|---|---|---|---|---|---|---|
| 0.5 m (-45.6, model) | -21.4 / -23.9 | -20.7 / -21.6 | -20.9 / -22.1 | -20.7 / -21.6 | -20.4 / -20.6 | -19.7 / -18.6 |
| 1 m (-51.6, recorded) | -28.0 / -30.8 | -25.0 / -27.8 | -24.5 / -29.3 | -23.5 / -27.6 | -23.1 / -24.8 | -22.3 / -22.4 |
| 2 m (-54.5, central) | -32.4 / -34.4 | -29.4 / -31.4 | -29.5 / -33.4 | -27.4 / -32.4 | -26.5 / -28.4 | -25.1 / -25.3 |
| 4 m (-57.2, recorded) | -38.1 / -37.6 | -35.1 / -34.6 | -37.7 / -37.4 | -37.4 / -37.1 | -32.1 / -31.6 | -28.5 / -27.8 |
| peak at 0.5, 1, 2, 4 m | -2.9, -10.3, -14.8, -23.3 | -2.9, -7.3, -11.8, -20.3 | -2.9, -5.9, -12.0, -23.1 | -2.9, -4.8, -9.1, -22.8 | -2.9, -4.8, -8.8, -17.3 | -2.3, -4.8, -7.7, -13.6 |
| samples over -1 dBFS, every row | 0 | 0 | 0 | 0 | 0 | 0 |
| limiter frames, every row (binary's `limiter=`) | 0 | 0 | 0 | 0 | 0 | 0 |

**An 11 s call** (the length of the call that was reported), TTS speech, noise
-70 dBFS (`results-rise.txt`, section A):

| talker | current | -43 | rise 6 | rise 9 | -46 |
|---|---|---|---|---|---|
| 0.5 m | -22.3 / -24.2 | -21.4 / -21.6 | -21.8 / -22.8 | -21.6 / -22.1 | -21.1 / -20.6 |
| 1 m | -29.3 / -31.2 | -26.3 / -28.2 | -25.9 / -30.3 | -24.6 / -29.3 | -23.6 / -25.2 |
| 2 m | -33.6 / -34.4 | -30.6 / -31.4 | -31.8 / -33.9 | -29.8 / -33.3 | -27.6 / -28.4 |
| 4 m | -37.5 / -37.6 | -34.5 / -34.6 | -37.0 / -37.4 | -36.5 / -37.2 | -31.5 / -31.6 |

Reading: a faster rise gives most of its gain after the first seconds and mostly at
1 to 2 m (rise 9: +4.7 dB at 1 m, +3.8 dB at 2 m over the 11 s call, +1.0 at 4 m,
+0.7 at 0.5 m); in the first third of the call it adds 1 to 2 dB. A higher start gain
adds the same number of dB everywhere from the first frame (-43: +3.0 dB at every
distance), which is why it is the only one that helps the first seconds and the
only one that helps at 4 m.

**Does the gain pump?** Largest change of `agc_gain_db` in a 96 ms window (12
frames), up / down, in dB, after the first 3 s of the call (`results-rise.txt`,
sections A, B, D):

| case | current | rise 6 | rise 9 |
|---|---|---|---|
| 11 s TTS 0.5 m | +0.30 / -0.40 | +0.30 / -0.60 | +0.30 / -0.60 |
| 11 s TTS 1 m | +0.30 / 0.00 | +0.60 / 0.00 | +0.90 / -0.10 |
| 11 s TTS 2 m | +0.30 / 0.00 | +0.60 / 0.00 | +0.90 / 0.00 |
| steady synthetic -45.6 | +0.30 / -0.60 | +0.30 / -0.60 | +0.30 / -0.60 |
| steady synthetic -54.5 (gain range 1.3 / 2.6 / 3.9 dB) | +0.30 / 0.00 | +0.60 / 0.00 | +0.90 / 0.00 |
| recorded 1 m capture, 36 s, 0.5 m / 1 m / 2 m | +0.30 / -0.60, +0.30 / 0.00, +0.30 / 0.00 | +0.60 / -0.60, +0.60 / -0.30, +0.60 / 0.00 | +0.90 / -0.60, +0.90 / -0.50, +0.90 / 0.00 |

The upward step is the rise rate times 0.1 s (0.3, 0.6, 0.9 dB), nothing more; the
downward step stays at most 0.6 dB (the unchanged fall rate); and where the gain is
still climbing it climbs in one direction (down 0.0 to 0.1 dB in 100 ms) and holds
between words, because it moves only on frames the AGC measures. Largest rise in
1 s: +3.4 dB (rise 9, 1 m, 11 s call), against +1.3 now. No reversal larger than 0.5
dB was seen. This is measured on steady synthetic speech, TTS phrases and the owner's
voice, not on a talker who changes level every few words.

**Loud talkers**, 11 s TTS, at the capsule -35, -30, -20 dBFS (0.1 m and nearer);
sent / peak / samples over -1 dBFS / full-scale samples / limiter frames
(`results-more.txt`, `results-rise.txt` section C):

| variant | -35 | -30 | -20 |
|---|---|---|---|
| current | -19.6 / -1.0 / 0 / 0 / 39 | -18.2 / -1.0 / 0 / 0 / 158 | -15.1 / -1.0 / 0 / 0 / 409 |
| -43 | -18.7 / -1.0 / 0 / 0 / 128 | -17.2 / -1.0 / 0 / 0 / 248 | -14.3 / -1.0 / 0 / 0 / 424 |
| rise 6, rise 9 | -19.6, -19.5 / -1.0 / 0 / 0 / 39 | -18.1 / -1.0 / 0 / 0 / 158 | -15.1 / -1.0 / 0 / 0 / 409 |
| -46 | -17.8 / -1.0 / 0 / 0 / 195 | -16.1 / -1.0 / 0 / 0 / 336 | -13.4 / -1.0 / 0 / 0 / 512 |
| -50 | -16.4 / -1.0 / 0 / 0 / 288 | -14.9 / -1.0 / 0 / 0 / 407 | -12.3 / -1.0 / 0 / 0 / 618 |

No clipping in any variant. A higher start gain makes the limiter work for more
frames in the first seconds of a loud talker's call (39 to 128 for -43, to 195 for
-46); the rise does not change the limiter at all, because it only matters when the
gain is climbing, and a loud talker's gain falls.

**Room noise only** (12 s; recorded silence from the owner's captures, -69.6 dBFS,
and synthetic low-passed noise at -64 and -57 dBFS; `results-rise.txt` section E,
`results-counts-noise.txt`): the AGC gain stays at its start gain in every variant,
so the noise sent between words is the start gain's. Level sent, last 6 s:

| room | current, rise 6, rise 9 | -43 | -46 | -50 |
|---|---|---|---|---|
| recorded silence (-69.6) | -67.4 | -64.4 | -61.4 | -57.4 |
| synthetic -64 | -60.8 | -57.8 | -54.8 | -50.8 |
| synthetic -57 | -51.5 | -48.5 | -45.5 | -41.5 |

Stationary noise cannot reproduce what `biscuit-call-dsp.c:177-180` warns about
(non-stationary room sounds that the preprocessor calls speech); no room-only
recording with such sounds exists here, so a change that could let room sounds
count, like a lower floor, is not tested against the real failure.

**Echo return**, far end only, near end silent, coupling loss in dB (change against
current), same three captures as above (`results-echo*.txt`, `results-more.txt`,
`results-echo-rise.txt`):

| capture | current | -43 | rise 6 | rise 9 | -46 | -50 |
|---|---|---|---|---|---|---|
| `speech_in.raw`, 79 s | 45.5 | 43.8 (-1.7) | 44.2 (-1.3) | 44.2 (-1.3) | 42.5 (-3.0) | 39.7 (-5.8) |
| `replay_in.raw`, 30 s | 28.1 | 28.0 (-0.1) | 28.1 (0.0) | 28.1 (0.0) | 27.7 (-0.4) | 27.1 (-1.0) |
| `call_in.raw`, first 90 s | 15.9 | 14.1 (-1.8) | 15.9 (0.0) | 15.5 (-0.4) | 12.9 (-3.0) | 11.7 (-4.2) |
| unit test, synthetic path | 31.7 | 28.7 (-3.0) | 31.7 (0.0) | 31.7 (0.0) | 25.7 (-6.0) | 21.7 (-10.0) |

The rise variants do cost some echo, and it must be said plainly: not at the start
(10 s in, the AGC gain is at its start gain in two captures and within 0.7 dB of it
in the third, `replay_in.raw`) but later, because in a long capture the gain climbs on counted near-end sounds and a
faster rise gets it there sooner (largest gain seen on `speech_in.raw`: 22.2 dB now,
23.8 with rise 6, 23.9 with rise 9; on `call_in.raw`: 23.2, 25.1, 27.2). The worst
case seen is 1.3 dB for rise 6 and rise 9 (45.5 to 44.2). A start gain costs from the
first frame and for the whole call: -43 up to 1.8 dB, -46 up to 3.0 dB.

**Other single changes tried** (`results-alt.txt`), sent level at 0.5 m / 2 m / 4 m:

| change | 0.5 m | 2 m | 4 m | verdict |
|---|---|---|---|---|
| none | -21.4 | -32.4 | -38.1 | |
| `--max-gain-db 36` | -21.4 | -32.4 | -38.1 | no effect: in a call the gain never reaches 30 dB, so the ceiling is not the limit |
| `AGC_FLOOR` 3.2e-6 to 1.0e-6 (-55 to -60 dBFS) | -20.5 | -30.1 | -36.2 | helps, and the AGC then moves on -57 dBFS stationary noise (+20.0 to +20.4 dB), the start of what the code comment documents; not tested against real room sounds; rejected |

## What this measurement cannot show

* Absolute levels with the real library (see above): good to a few dB.
* 0.5 m and 2 m are mapped, not recorded. A recording of one person at 0.5, 1, 2 m
  with the codec at its default PGA would replace the model: the harness reads any
  `--raw8` capture (`biscuit-qual-capture` style) and any WAV.
* A talker raises their voice with distance (Lombard), so a person at 4 m is
  probably louder than a fixed-level source would be; the 4 m and 8 m rows already
  contain that.
* Not modelled: the phone's own processing, mSBC and CVSD codec effects, the
  friend's speaker, PipeWire (unity by reading, not tested), the call's own noise.
* The first 4.5 s of each recording is silence before the first prompt; the "first
  third" columns are the first third of the speech frames, not of the clock.

## Final check on the committed profile (libspeexdsp 1.2~rc1.2, 2026-12-18)

The coordinator's go-ahead was: at least +3 dB sent at 1 m and at 2 m, echo coupling loss of 40 dB or more, no
clipping. Run on the profile as committed (`call_level.py --profile`, 11 s of speech, room noise -70 dBFS) against the
profile with `rise_db` 3, then the echo captures with the profile's arguments as the hub passes them
(`work/v11-fixes/real/results-final.txt`):

| talker at the capsule | rise 3, sent | rise 9, sent | change | peak, rise 9 | samples over the ceiling |
|---|---|---|---|---|---|
| 0.5 m (-45.6) | -22.2 | -21.5 | +0.7 | -3.0 dBFS | 0 |
| **1 m (-51.6)** | -29.1 | -24.4 | **+4.7** | -5.9 dBFS | 0 |
| **2 m (-54.5)** | -33.5 | -30.0 | **+3.5** | -10.6 dBFS | 0 |
| 4 m (-57.2) | -37.2 | -36.2 | +1.0 | -19.6 dBFS | 0 |

| echo capture | coupling loss, rise 3 | rise 9 |
|---|---|---|
| `speech_in.raw` (the 2026-09-27 far-end speech the code comment quotes) | 45.5 dB | **44.2 dB** |
| `replay_in.raw` | 28.1 dB | 28.1 dB |
| `call1_90s.raw` | 15.9 dB | 15.5 dB |

The 40 dB test holds on `speech_in.raw`. The other two captures were already below 40 dB before the change, and the
change moves them by 0.0 and 0.4 dB; they do not reach 40 dB with either version. At -35, -30 and -20 dBFS talkers the limiter works exactly as before (39, 158 and 409
frames, peak -1.0 dBFS).
