> **Status on the r350-v1.1-fixes branch: APPLIED** (the coordinator's go-ahead, 2026-12-18, on these tests: at least
> +3 dB sent at 1 m and at 2 m, echo coupling loss of 40 dB or more, no clipping). On libspeexdsp 1.2~rc1.2 it gives
> +4.7 dB at 1 m and +3.5 dB at 2 m (11 s call, `call_level.py --profile` on the committed profile; the table
> below, from another script, gives +3.8), no sample over the limiter ceiling, and 44.2 dB of echo coupling loss
> on `speech_in.raw` (45.5 before). The other two echo captures never reached 40 dB, with or without it (28.1 and 15.9
> before; 28.1 and 15.5 after). The Echo has 1.2.1, not 1.2~rc1.2 (see below). One number in `biscuit_call_profile.py`;
> its APKBUILD sum is in the hand-over script. To take it back out: revert that one line and the test's bounds.

# Proposal: the Echo's side of a call, a little quiet

**Library, stated plainly.** The numbers were first produced with a floating-point build of the Speex 1.2rc1 DSP
sources that Rockbox carries on the PC (the "proxy"), then repeated, with the owner's approval, against a real library:
**Ubuntu 22.04's `libspeexdsp1` and `libspeexdsp-dev` 1.2~rc1.2-1.1ubuntu3** (downloaded with `apt-get download`,
unpacked with `dpkg -x`, not installed; sha256 in `MEASURE.md`). Every figure in the tables came out the same to the
printed 0.1 dB, which is what two builds of the same 1.2rc1-era code should give: it confirms the proxy, not more.
**Neither is libspeexdsp 1.2.1, which the Echo runs** (Alpine's package); 1.2.1 was not available. Our AGC, limiter and
echo suppressor are our own code and ran unchanged; the echo canceller, noise suppression and speech probability come
from the library. Talker levels at 0.5 m and 2 m are mapped, not recorded (`MEASURE.md`).

## Is there a problem

Yes, a modest one, and it is in the chain, not in a missing phone-side volume
(none is applied; nothing there can make up for it: `CHAIN.md`).

* The call is meant to be sent at -20 dBFS (`target_db`). The AGC starts at +20 dB
  (`biscuit-call-dsp.c:183, 198`: the talker of the 2026-09-27 call, -40 dBFS at
  the capsule) and moves only on frames above -55 dBFS at its measuring point, at
  `rise_db` 3 dB/s.
* The owner at 1 m is 11.6 dB under that call's talker (-51.6 dBFS, **measured** on
  raw captures of 2026-09-24); at 2 m a talker is about -54.5 (**model** from the
  measured 1 m and 4 m); most of their frames are under the AGC's floor, so the
  gain barely leaves +20 dB.
* An 11 s call, proxy, TTS speech, current build: **0.5 m is sent at -22.3 dBFS,
  1 m at -29.3, 2 m at -33.6, 4 m at -37.5** against -20. (36 s owner recordings:
  -21.4, -28.0, -32.4, -38.1.) A friend hearing 2 m or 4 m "a little quiet" fits
  this; 0.5 m would not. The friend's distance is not known.
* No clipping is involved: peak at 0.5 m is -2.9 dBFS, and no sample is over the
  limiter ceiling in any case run.

## The one change: `rise_db` 3 to 9 in the open call profile

`device/testing/device-amazon-biscuit/biscuit_call_profile.py:19` (this is the change as applied):

    -OPEN = dict(tail=3840, target_db=-20.0, max_gain_db=30, rise_db=3, fall_db=6,
    +OPEN = dict(tail=3840, target_db=-20.0, max_gain_db=30, rise_db=9, fall_db=6,

plus a six-line comment saying why. No C change, no new constant: the hub already
passes `--rise-db` from this dictionary (`biscuit-mic-hub.py:437-441`), the
argument is bounded 1 to 12 (`biscuit_call_profile.py:65`, `biscuit-call-dsp.c:280`).
The "Stock-derived tuning" profile has its own rise (`biscuit_call_profile.py:102`)
and is not touched. No test or document under `tools/` or in the markdown files names `rise_db`.

### Effect, sent level in dBFS (active speech); the stand-in and the real 1.2~rc1.2 agree

| talker | current | rise 9 | change |
|---|---|---|---|
| 0.5 m, 11 s call | -22.3 | -21.6 | +0.7 |
| 1 m, 11 s call | -29.3 | -24.6 | +4.7 |
| **2 m, 11 s call** | **-33.6** | **-29.8** | **+3.8** |
| 4 m, 11 s call | -37.5 | -36.5 | +1.0 |
| 0.5 m, owner's recording, 36 s | -21.4 | -20.7 | +0.7 |
| 1 m, recorded | -28.0 | -23.5 | +4.5 |
| **2 m, central model** | **-32.4** | **-27.4** | **+5.0** |
| 4 m, recorded | -38.1 | -37.4 | +0.7 |

At 0.5 m the gain was already about right; at 1 to 2 m the call is sent 4 to 5 dB
louder. The gap between the 0.5 m and the 2 m call shrinks from 11.3 dB (-22.3 and
-33.6) to 8.2 dB (-21.6 and -29.8); the talker is 8.9 dB quieter at 2 m in the room
model, so what is left is about the talker, not the gain. Peak at 0.5, 1, 2, 4 m:
-2.9, -4.8, -9.1, -22.8 dBFS (recorded, rise 9).

### No clipping, no limiter work added

* Samples over the -1 dBFS ceiling: **0** in every case (0.5 m, 1 m, 2 m, 4 m, 8 m,
  recorded and TTS) and at -35, -30, -20 dBFS (0.1 m and nearer).
* Limiter frames (the binary's `limiter=` count): 0 at every distance as now; for
  the loud talkers **39, 158, 409, the same as the current build** (rise only
  matters while the gain is climbing). The full-scale count is 0.

### Pumping

Largest change of `agc_gain_db` in 96 ms: **+0.9 dB up** (the rise rate times
0.1 s), **-0.6 dB down** (fall unchanged, as now). In a steady talker the gain
climbs one way and holds between words (down moves 0.0 to -0.1 dB in 100 ms while
climbing). Steady synthetic talker at 0.5 m: +0.3 / -0.6, exactly as now.

### Echo: it costs some, plainly

Coupling loss with the far end only (proxy, three recorded captures):

| capture | current | rise 9 | change |
|---|---|---|---|
| `speech_in.raw`, 79 s (the 2026-09-27 echo case) | 45.5 dB | 44.2 dB | **-1.3** |
| `replay_in.raw`, 30 s | 28.1 | 28.1 | 0.0 |
| `call_in.raw`, first 90 s (poor cancellation in every variant) | 15.9 | 15.5 | -0.4 |
| synthetic echo path in the unit test | 31.7 | 31.7 | 0.0 |

Not zero. It does not show at the start (10 s in, the gain is at its start gain of
+20.0 dB in two captures and within 0.7 dB of it in the third); it appears later, as
the gain climbs on near-end sounds the AGC measures and a faster rise gets it there
sooner (largest gain seen 23.9 against 22.2 dB). The worst loss is 1.3 dB, ending
at 44.2 dB. (On 2026-09-27 the real library gave 46.5 dB on that capture; the proxy
gives 45.5 for the current build.) If any loss at all is a regression, the answer
is "no change".

Room noise only (recorded silence at -69.6 dBFS, synthetic -64 and -57): the gain
does not move at all and the noise sent is identical to now (-67.4, -60.8,
-51.5 dBFS). Stationary noise only: non-stationary room sounds that the
preprocessor calls speech were not available to test, and that is what a rise
change could affect (frames above the floor that are not speech would raise the
gain 3 times faster; the fall rate and the floor are unchanged).

## What this does not fix

* **The first 3 to 4 s of a call.** First third at 1 m: -31.2 to -29.3; at 2 m:
  -34.4 to -33.3. A call that only lasts 11 s therefore gains less than the table's
  whole-call figure at its start.
* **Talkers beyond about 3 m**: +0.7 to +1.0 dB; their frames are almost all under
  the floor and the gain never gets to climb.
* At 1 to 2 m the call is still 5 to 10 dB under the -20 target.

## Why not the others (numbers in `MEASURE.md`)

| variant | 1 m / 2 m, 11 s call | echo, worst of 3 | verdict |
|---|---|---|---|
| **rise 9** | +4.7 / +3.8 | -1.3 (none in the first 10 s) | recommended |
| rise 6 | +3.4 / +1.8 | -1.3 | less benefit for the same cost; fails the 2 m unit assertion by 0.03 dB |
| `AGC_TALKER_DBFS -43` (start +23) | +3.0 / +3.0 | -1.8, from the first frame | helps the first seconds and 4 m; 3 dB more noise between words; loud-talker limiter frames 39 to 128 |
| `AGC_TALKER_DBFS -46` (start +26), `gain/alternative-start-gain-46.diff` | +5.7 / +6.0 | -3.0 | the one that fixes the start, at 3 dB of echo: a regression by the constraint given |
| `--max-gain-db 36` | 0 | 0 | no effect; the gain never gets to 30 |
| `AGC_FLOOR` -60 dBFS | +2.3 at 2 m | not measured | the AGC then moves on -57 dBFS stationary noise; the code comment records the real regression; not accepted without a room-only recording with real room sounds |

The code comment above `AGC_FLOOR` (`biscuit-call-dsp.c:177-180`) already says that
a quiet room's own sounds reach -57 to -64 dBFS before gain and that at -65 they set
the gain to its ceiling before the call began, so a lower floor has a documented
regression; I did not edit it (the C files are read-only for this work).

## Check in the owner's hands-on pass

1. A real call at 1 to 2 m, 30 s or more, a friend listening; compare with
   `rise_db` 3 (reverting is one number; the hub reads the profile when a call starts,
   `biscuit-mic-hub.py:436`; no C rebuild).
2. The far-end-first echo check (a long far-end passage, near end silent, then the
   near end speaks) on a call longer than 30 s, since that is where the 1.3 dB
   showed.
3. The same with libspeexdsp 1.2.1 (Alpine's package, or the 1.2.1 source) on the PC, which needs another
   download: `SPEEXDSP_PREFIX=<prefix> python3 -I -B tools/tests/dsp/call-level/test_call_level.py -v`
   in WSL. On 1.2~rc1.2 it passes on the tree as it is (2 m at -30.0 dBFS, 9.5 dB under 0.5 m) and fails on a copy
   with `rise_db` 3 (-32.5, 11.2 dB); the bounds were set on that library and may need moving by a dB.

If the first seconds matter more than the cost, the next step is a start gain
(`AGC_TALKER_DBFS`), measured above, not a bigger rise.
