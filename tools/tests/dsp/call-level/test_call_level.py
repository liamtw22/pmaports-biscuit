#!/usr/bin/env python3
"""Level test of biscuit-call-dsp: what the call sends to the phone.

    SPEEXDSP_PREFIX=/path/to/prefix python3 -I -B tools/tests/dsp/call-level/test_call_level.py -v

Needs a Linux host with gcc and sh (WSL on the PC) and a SpeexDSP to build
against: SPEEXDSP_PREFIX is a directory with include/speex/*.h and
lib/libspeexdsp.{a,so} (see build-call-dsp.sh). Without it, or if the build
fails, every case is skipped with that reason. No device, no ALSA, no root, no
network. Temporary files go under BISCUIT_TEST_TMP when it is set.

Talker levels are dBFS at the capsule (mean power of the active frames after the
80 Hz high-pass, see call_level.py). The two that matter come from MEASURE.md:

    0.5 m   -45.6 dBFS   model: the owner's 1 m level (-51.6, measured on raw
                         captures of 2026-09-24) plus 6 dB
    2 m     -54.5 dBFS   measured 1 m (-51.6) and 4 m (-57.4) joined at the
                         room's 2.9 dB per doubling

BISCUIT_CALL_SPEECH_WAV=path uses a recording (16 kHz mono, or 48 kHz) as the
talker instead of the synthetic signal; the thresholds below were chosen for the
synthetic one and the owner's recordings together.

What is asserted, and why those numbers:

  CEILING        no output sample above 29204 (-1 dBFS), for a talker at 0.1 m
                 and for one 20 dB hotter. The limiter's promise.
  TARGET         at 0.5 m the active speech is sent within TARGET_TOL_DB of the
                 AGC target once the gain has settled.
  FAR TALKER     over a 12 s call, the active speech sent for a talker at 2 m is
                 not more than max_drop under the level sent at 0.5 m, and not
                 under TARGET - max_below (bounds below). A fixed
                 gain would lose the 8.9 dB the talker loses (6 + 2.9); an AGC
                 held by its 30 dB ceiling loses 4.5 dB. The gain moves only on
                 frames above the AGC's -55 dBFS floor, which a talker at 2 m
                 mostly is not, so how fast it may rise (rise_db) and where it
                 starts decide this.
  ECHO           with only the far end playing the AGC does not move (the echo
                 cannot pull the gain up), and the far end is attenuated by at
                 least MIN_FAR_END_LOSS_DB. The latter is a sanity bound for a
                 synthetic echo path, NOT the 40 dB of the standards: the loss
                 that was measured is in MEASURE.md and PROPOSAL.md.

The AGC arguments are the "open" profile of biscuit_call_profile.py, as the hub
passes them (call_level.profile_args). CALL_SRC=<dir> builds, and reads the
profile from, a copy of the device files (a variant under test).

The FAR TALKER bounds are those of rise_db 9, the value biscuit_call_profile.py has
(10.5 dB under the 0.5 m level, 11.5 dB under the target; 9.5 and 10.0 dB were
measured, MEASURE.md). A profile with the earlier rise_db 3 sent the 2 m talker
11.2 and 12.5 dB under, and fails this test: CALL_SRC=<a copy with rise_db 3>
shows it.

The bounds were set with libspeexdsp 1.2~rc1.2 (Ubuntu 22.04's package; MEASURE.md).
The Echo runs 1.2.1; against that the bounds may need moving by a dB or two. Every case writes the
levels it saw to standard error. The first seconds of a call are printed, not
asserted: the rise_db 9 change does not move them.
"""

import importlib.util
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[3]
DEVICE = REPO / "device" / "testing" / "device-amazon-biscuit"
VARIANT = Path(os.environ.get("CALL_SRC", DEVICE))
PROFILE = VARIANT / "biscuit_call_profile.py"
if not PROFILE.exists():
    PROFILE = DEVICE / "biscuit_call_profile.py"

TARGET_DB = -20.0           # "Open-source defaults" profile, biscuit_call_profile.py
TALKER_05M = -45.6
TALKER_2M = -54.5
TALKER_01M = -35.0          # a talker at about 0.1 m, 5 dB over the 2026-09-27 call
NOISE_DBFS = -70.0          # room noise at the capsule, measured -69.6
TARGET_TOL_DB = 3.0
# Bounds for the far talker (see the docstring).
MAX_DROP_DB, MAX_BELOW_DB = 10.5, 11.5
MIN_FAR_END_LOSS_DB = 15.0
CEILING = 29204

_STATE = {}


def _load_module():
    spec = importlib.util.spec_from_file_location("call_level", HERE / "call_level.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def build():
    """Build once per process; SkipTest with the reason when this host cannot."""
    if "binary" in _STATE:
        return _STATE["binary"]
    if "skip" in _STATE:
        raise unittest.SkipTest(_STATE["skip"])

    def skip(why):
        _STATE["skip"] = why
        raise unittest.SkipTest(why)

    if os.name == "nt":
        skip("needs gcc and sh: run it in WSL")
    if not os.environ.get("SPEEXDSP_PREFIX"):
        skip("SPEEXDSP_PREFIX is not set (a directory with include/speex and lib/libspeexdsp)")
    if shutil.which("gcc") is None or shutil.which("sh") is None:
        skip("gcc or sh not found")
    out = tempfile.mkdtemp(prefix="call-level-", dir=os.environ.get("BISCUIT_TEST_TMP"))
    env = dict(os.environ)
    r = subprocess.run(["sh", str(HERE / "build-call-dsp.sh"), out], env=env,
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    if r.returncode != 0:
        shutil.rmtree(out, ignore_errors=True)
        last = r.stdout.decode("utf-8", "replace").strip().splitlines()[-3:]
        skip("biscuit-call-dsp did not build against SPEEXDSP_PREFIX (exit %d): %s"
             % (r.returncode, " | ".join(last)))
    _STATE["binary"] = os.path.join(out, "biscuit-call-dsp")
    return _STATE["binary"]


def _speech(cl):
    path = os.environ.get("BISCUIT_CALL_SPEECH_WAV")
    return cl.read_wav_16k(path) if path else cl.synth_speech(12.0)


class CallLevel(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.binary = build()
        cls.cl = _load_module()
        cls.speech = _speech(cls.cl)
        cls.dsp_args = cls.cl.profile_args(PROFILE)
        cls.cache = {}
        cls.max_drop, cls.max_below = MAX_DROP_DB, MAX_BELOW_DB

    def measure(self, talker):
        if talker not in self.cache:
            self.cache[talker] = self.cl.measure_talker(self.binary, talker, self.speech,
                                                        NOISE_DBFS, seconds=12.0,
                                                        extra_args=self.dsp_args)
        return self.cache[talker]

    def test_gain_trace_format_and_start(self):
        r = self.measure(TALKER_05M)
        self.assertEqual(r["rows"], r["frames"], "one trace line per frame")
        src = (VARIANT / "biscuit-call-dsp.c").read_text()
        talker = float(re.search(r"#define AGC_TALKER_DBFS\s+(-?\d+(?:\.\d+)?)", src).group(1))
        start = min(max(TARGET_DB - talker, -12.0), 30.0)
        self.assertAlmostEqual(r["agc_start_db"], start, delta=0.2)
        self.assertGreaterEqual(r["agc_max_db"], r["agc_start_db"] - 0.1)
        self.assertLessEqual(r["agc_max_db"], 30.05, "the gain never passes its ceiling")

    def test_limiter_ceiling_is_never_exceeded(self):
        for talker in (TALKER_01M, TALKER_01M + 20.0):
            r = self.measure(talker)
            self.assertEqual(r["over_ceiling"], 0,
                             "talker %.0f dBFS: %d samples above %d (peak %d)"
                             % (talker, r["over_ceiling"], CEILING, r["peak_abs"]))
            self.assertLessEqual(r["peak_abs"], CEILING)

    def test_near_talker_is_sent_at_the_target(self):
        r = self.measure(TALKER_05M)
        self.assertAlmostEqual(r["sent_level_settled_dbfs"], TARGET_DB, delta=TARGET_TOL_DB,
                               msg="0.5 m, settled after %.1f s" % r["settle_s"])

    def test_far_talker_is_not_far_below_the_near_one(self):
        near, far = self.measure(TALKER_05M), self.measure(TALKER_2M)
        drop = near["sent_level_dbfs"] - far["sent_level_dbfs"]
        sys.stderr.write("[0.5 m %.1f, 2 m %.1f dBFS (first third %.1f, last third %.1f); gain %+.1f to %+.1f dB] "
                         % (near["sent_level_dbfs"], far["sent_level_dbfs"],
                            far["sent_first_third_dbfs"], far["sent_last_third_dbfs"],
                            far["agc_start_db"], far["agc_final_db"]))
        self.assertLessEqual(
            drop, self.max_drop,
            "2 m is sent %.1f dB under 0.5 m (%.1f against %.1f dBFS; gain %+.1f dB, started %+.1f)"
            % (drop, far["sent_level_dbfs"], near["sent_level_dbfs"],
               far["agc_final_db"], far["agc_start_db"]))

    def test_far_talker_level_over_the_call(self):
        far = self.measure(TALKER_2M)
        floor = TARGET_DB - self.max_below
        self.assertGreaterEqual(
            far["sent_level_dbfs"], floor,
            "2 m is sent at %.1f dBFS over the call, target %.0f (gain %+.1f dB, started %+.1f)"
            % (far["sent_level_dbfs"], TARGET_DB, far["agc_final_db"], far["agc_start_db"]))


class EchoReturn(unittest.TestCase):
    """The far end plays, the near end says nothing: the worst case for a start
    gain, because the AGC only moves on near-end speech."""

    @classmethod
    def setUpClass(cls):
        cls.binary = build()
        cls.cl = _load_module()
        cls.dsp_args = cls.cl.profile_args(PROFILE)

    def _far_end_only(self):
        cl = self.cl
        far = cl.set_talker_level(cl.synth_speech(12.0, seed=7), -14.0, NOISE_DBFS)
        n = int(12.0 * cl.RATE) // cl.FRAME * cl.FRAME
        far = (far + [0.0] * n)[:n]
        # The speaker path: a 5 ms delay, a short decaying tail and some third-order
        # distortion (the residue a canceller cannot remove), about 18.5 dB down at
        # the mic. The near end says nothing.
        delay, taps = 80, (1.0, 0.45, 0.25, 0.12, 0.06)
        echo = [0.0] * n
        for i in range(n):
            v = far[i]
            d = v + 0.5 * v * v * v / 0.05
            for k, h in enumerate(taps):
                j = i + delay + 20 * k
                if j < n:
                    echo[j] += h * d
        g = 10 ** (-18.5 / 20.0)
        noise = cl.room_noise(n, NOISE_DBFS, 3)
        mic = [g * e + z for e, z in zip(echo, noise)]
        cap = bytearray(cl.build_capture(mic, [0.0] * n, 6, 12.0, lead_s=0.0))
        # channel 7 carries the speaker reference (the pilot): write it in.
        lo, mid, hi = cl._planes(far)
        cap[7 * 3 + 0::cl.CHANNELS * 3] = lo
        cap[7 * 3 + 1::cl.CHANNELS * 3] = mid
        cap[7 * 3 + 2::cl.CHANNELS * 3] = hi
        out, rows, _ = cl.run_dsp(self.binary, bytes(cap), 6, self.dsp_args)
        return far, out, rows

    def test_far_end_alone_does_not_move_the_gain(self):
        _, _, rows = self._far_end_only()
        gains = [r[2] for r in rows]
        self.assertLessEqual(max(gains) - min(gains), 0.1,
                             "the AGC moved from %+.1f to %+.1f dB with only the far end playing"
                             % (gains[0], gains[-1]))

    def test_far_end_alone_is_attenuated(self):
        cl = self.cl
        far, out, rows = self._far_end_only()
        pr = cl.frame_powers(cl.highpass80(far))
        po = cl.frame_powers([v / 32768.0 for v in out])
        # Skip the first 2 s, in which the canceller is still converging.
        sel = [i for i in range(125, min(len(pr), len(po))) if pr[i] > 1e-5]
        self.assertGreater(len(sel), 100, "the far end must be audible for this to mean anything")
        loss = cl.db10(sum(pr[i] for i in sel) / len(sel)) - cl.db10(sum(po[i] for i in sel) / len(sel))
        sys.stderr.write("[far end alone: coupling loss %.1f dB at AGC %+.1f dB] " % (loss, rows[-1][2]))
        self.assertGreaterEqual(loss, MIN_FAR_END_LOSS_DB,
                                "coupling loss %.1f dB, AGC gain %+.1f dB" % (loss, rows[-1][2]))


if __name__ == "__main__":
    unittest.main()
