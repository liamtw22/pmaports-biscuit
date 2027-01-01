#!/usr/bin/env python3
"""Host test of biscuit-dsp.c in its file mode (-f), through a stub ALSA.

    wsl -e sh tools/tests/dsp/build.sh      (optional: the test builds by itself)
    wsl -e python3 -I -B tools/tests/dsp/test_dsp.py -v

Needs a Linux host with gcc and sh (WSL on the PC); on Windows every case is
skipped with that reason. No device, no ALSA library, no root, no network.

build.sh builds biscuit-dsp.c and biscuit-echo-reference.c against the stub
header in tools/tests/dsp/alsa, with a synthetic speaker curve from
make_curve.py (the owner's own curve is never in this repository) and the
synthetic clip of make_clip.py. The file mode runs the same chain as the
daemon without any sound card: stereo S16 in on stdin, stereo S16 out on
stdout, with the volume from BISCUIT_DSP_VOL.

The LoopTests (CS8) run the daemon loop itself: alsa_loop_stub.c reads a file
a period at a time instead of a sound card, appends what is written to another
file and counts opens and closes, and the clock is a fake one (-DNOW_HOOK), so
a 40 s silence takes a second and the 2 s rules are checked exactly. The paths
under /run/biscuit-dsp and /etc/biscuit are moved into a temporary tree by a
text replacement in a copy of biscuit-dsp.c.

DSP_SRC=<dir> builds another copy of the two C files (for example a checkout of
an older tree, to see which cases fail there). Temporary files go under
BISCUIT_TEST_TMP when it is set (in WSL: a folder under /dev/shm). Prints counts
and levels only.
"""

import array
import math
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
DEVICE = REPO / "device" / "testing" / "device-amazon-biscuit"
RATE = 48000
BURST_FRAMES = int(0.6 * RATE)
CLIP_FRAMES = BURST_FRAMES + 5 * RATE
_STATE = {}


def dbfs(x):
    """Level of a sample magnitude (0..32768) in dBFS; zero reads as -200."""
    return 20.0 * math.log10(x / 32768.0) if x > 0 else -200.0


def build():
    """Build once per process; SkipTest when this host cannot build."""
    if "dir" in _STATE:
        return _STATE["dir"]
    if "skip" in _STATE:
        raise unittest.SkipTest(_STATE["skip"])
    if os.name == "nt":
        _STATE["skip"] = "needs gcc and sh: run it in WSL"
        raise unittest.SkipTest(_STATE["skip"])
    if shutil.which("gcc") is None or shutil.which("sh") is None:
        _STATE["skip"] = "gcc or sh not found"
        raise unittest.SkipTest(_STATE["skip"])
    out = tempfile.mkdtemp(prefix="dsp-", dir=os.environ.get("BISCUIT_TEST_TMP"))
    r = subprocess.run(["sh", str(HERE / "build.sh"), out],
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    if r.returncode != 0:
        shutil.rmtree(out, ignore_errors=True)
        raise AssertionError("build.sh failed:\n" + r.stdout.decode("utf-8", "replace")[-2000:])
    _STATE["dir"] = out
    return out


def cleanup():
    if "dir" in _STATE:
        shutil.rmtree(_STATE.pop("dir"), ignore_errors=True)


def build_variant(name, *defines):
    """A second build in OUT/name with extra -D flags; return its directory."""
    out = os.path.join(build(), name)
    env = dict(os.environ, EXTRA=" ".join(defines))
    r = subprocess.run(["sh", str(HERE / "build.sh"), out], env=env,
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    if r.returncode != 0:
        raise AssertionError("build.sh (%s) failed:\n%s"
                             % (name, r.stdout.decode("utf-8", "replace")[-1500:]))
    return out


def run_dsp(raw, volume=100, extra_env=None, extra_args=(), bindir=None):
    """Run `dsp -f` over raw stereo S16 bytes; return the left channel."""
    out = bindir or build()
    env = dict(os.environ, BISCUIT_DSP_VOL=str(volume))
    env.update(extra_env or {})
    r = subprocess.run([os.path.join(out, "dsp"), "-f", *extra_args], input=raw,
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
    if r.returncode != 0:
        raise AssertionError("dsp exited %d" % r.returncode)
    samples = array.array("h")
    samples.frombytes(r.stdout)
    if sys.byteorder != "little":
        samples.byteswap()
    return samples[0::2]


def load_clip():
    raw = Path(build(), "clip.raw").read_bytes()
    samples = array.array("h")
    samples.frombytes(raw)
    if sys.byteorder != "little":
        samples.byteswap()
    return raw, samples[0::2]


def peak_dbfs(samples):
    return dbfs(max((abs(v) for v in samples), default=0))


def step_dbfs(samples):
    """Largest sample-to-sample step, in dBFS."""
    return dbfs(max((abs(samples[i] - samples[i - 1]) for i in range(1, len(samples))),
                    default=0))


def build_probe(*defines):
    """Build probe.c (see there) with the given -D flags; return its path."""
    out = build()
    env = dict(os.environ, EXTRA=" ".join(defines))
    r = subprocess.run(["sh", str(HERE / "build.sh"), out, "probe"], env=env,
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    if r.returncode != 0:
        raise AssertionError("probe does not build on this tree:\n"
                             + r.stdout.decode("utf-8", "replace")[-1500:])
    return os.path.join(out, "probe")


def probe_values(*defines):
    """Run the probe's file mode on empty input; return its name=value lines."""
    r = subprocess.run([build_probe(*defines), "-f"], input=b"",
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if r.returncode != 0:
        raise AssertionError("probe exited %d" % r.returncode)
    vals = {}
    for ln in r.stdout.decode().splitlines():
        k, _, v = ln.partition("=")
        vals[k] = float(v)
    return vals


def tearDownModule():
    cleanup()


class HarnessTests(unittest.TestCase):
    def test_curve_file_format_and_shape(self):
        lines = Path(build(), "curve.cfg").read_text().split("\n")
        self.assertEqual(lines[-1], "")
        lines = lines[:-1]
        self.assertEqual(len(lines), 1024)
        for ln in lines:
            self.assertRegex(ln, r"^-?\d\.\d{6}e[+-]\d{2},$")
        taps = [float(ln[:-1]) for ln in lines]

        def gain_db(f):
            # zero phase: tap 0 is the centre, tap 1024-m is tap m mirrored
            w = 2 * math.pi * f / RATE
            a = taps[0] + taps[512] * math.cos(w * 512)
            a += 2.0 * sum(taps[m] * math.cos(w * m) for m in range(1, 512))
            return 20 * math.log10(abs(a))

        g170, g1k = gain_db(170.0), gain_db(1000.0)
        print("curve: %+.1f dB at 170 Hz, %+.1f dB at 1 kHz" % (g170, g1k))
        self.assertAlmostEqual(g170, 24.3, delta=0.3)
        self.assertAlmostEqual(g1k, 0.0, delta=0.5)

    def test_clip_is_what_make_clip_says(self):
        raw, left = load_clip()
        self.assertEqual(len(raw), CLIP_FRAMES * 4)
        self.assertAlmostEqual(peak_dbfs(left[:BURST_FRAMES]), -12.0, delta=0.2)
        self.assertTrue(all(v == 0 for v in left[BURST_FRAMES:]))
        self.assertEqual(left[BURST_FRAMES - 1], 0)       # the fade reached zero

    def test_file_mode_keeps_length_and_stays_under_full_scale(self):
        raw, _ = load_clip()
        out = run_dsp(raw)
        self.assertEqual(len(out), CLIP_FRAMES)
        p = peak_dbfs(out)
        print("file mode peak: %.1f dBFS" % p)
        self.assertGreater(p, -20.0)       # the burst comes out, not silence
        self.assertLess(p, 0.0)            # and under the limiter ceiling

    def test_file_mode_is_repeatable(self):
        raw, _ = load_clip()
        self.assertEqual(run_dsp(raw), run_dsp(raw))

    def test_zero_input_gives_zero_output(self):
        out = run_dsp(bytes(4 * RATE))
        self.assertEqual(len(out), RATE)
        self.assertTrue(all(v == 0 for v in out))


class DynamicsResetTests(unittest.TestCase):
    """CS2: the dynamics reset waits until the chain has gone quiet."""

    def test_no_burst_after_the_input_ends(self):
        """With the +24 dB curve still ringing after the clip, the old reset
        (10 ms after the input) raised band 1's gain on that tail and zeroed
        the look-ahead lines mid-signal: a step of -6.1 dBFS in the tail. The
        new reset waits for the bands to fall below -100 dBFS; the tail then
        has no step above -20 dBFS (-34.5 dBFS with the fix, measured with
        the curve of make_curve.py)."""
        raw, _ = load_clip()
        out = run_dsp(raw)
        tail = out[BURST_FRAMES:]
        step = step_dbfs(tail)
        print("largest step in the tail: %.1f dBFS" % step)
        self.assertLess(step, -20.0)

    def test_second_burst_after_a_gap_is_unchanged(self):
        """The reset still happens: after the gap, a second copy of the burst
        comes out the same as the first (the earcon rule of DYN_RESET_SAMPLES)
        to within 0.5 dB of peak."""
        raw, left = load_clip()
        burst = raw[:BURST_FRAMES * 4]
        gap = bytes(4 * 4 * RATE)
        out = run_dsp(burst + gap + burst)
        second = out[BURST_FRAMES + 4 * RATE:BURST_FRAMES * 2 + 4 * RATE]
        first = out[:BURST_FRAMES]
        print("peaks: first %.1f, second %.1f dBFS" % (peak_dbfs(first), peak_dbfs(second)))
        self.assertAlmostEqual(peak_dbfs(first), peak_dbfs(second), delta=0.5)



class VolumeSlewTests(unittest.TestCase):
    """CS6: the volume taper has its own 20 ms ramp."""

    def test_taper_slew_is_20_ms(self):
        want = 1.0 - math.exp(-1.0 / (RATE * 0.020))
        got = probe_values("-DPROBE_VOL_SLEW")["vol_slew"]
        print("vol_slew %.6g, wanted %.6g" % (got, want))
        self.assertAlmostEqual(got / want, 1.0, delta=1e-3)   # float32

    def test_push_slew_keeps_120_ms(self):
        want = 1.0 - math.exp(-1.0 / (RATE * 0.120))
        got = probe_values()["push_slew"]
        self.assertAlmostEqual(got / want, 1.0, delta=1e-3)   # float32



class LevelTests(unittest.TestCase):
    """CS7: /etc/biscuit/level.conf lowers the output after the limiter."""

    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp(prefix="level-", dir=os.environ.get("BISCUIT_TEST_TMP"))
        cls.conf = os.path.join(cls.dir, "level.conf")
        cls.bindir = build_variant("level", '-DLEVEL_CONF="%s"' % cls.conf)
        cls.raw, _ = load_clip()
        cls.burst = cls.raw[:BURST_FRAMES * 4]

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.dir, ignore_errors=True)

    def setUp(self):
        if os.path.exists(self.conf):
            os.remove(self.conf)

    def peak_with(self, text, volume=100):
        if text is not None:
            Path(self.conf).write_text(text)
        elif os.path.exists(self.conf):
            os.remove(self.conf)
        return peak_dbfs(run_dsp(self.burst, volume=volume, bindir=self.bindir))

    def test_minus_six_lowers_the_output_by_six_db(self):
        base = self.peak_with(None)
        low = self.peak_with("level_db = -6\n")
        print("peak: %.2f dBFS, with -6 dB: %.2f dBFS" % (base, low))
        self.assertAlmostEqual(base - low, 6.0, delta=0.1)

    def test_it_is_a_plain_gain_after_the_limiter(self):
        """Every loud sample moves by the same factor, so no stage saw it."""
        base = run_dsp(self.burst, bindir=self.bindir)
        Path(self.conf).write_text("# a comment\nlevel_db = -12.0\n")
        low = run_dsp(self.burst, bindir=self.bindir)
        loud = [(a, b) for a, b in zip(base, low) if abs(a) > 4000]
        self.assertGreater(len(loud), 1000)
        for a, b in loud:
            self.assertAlmostEqual(b / a, 10 ** (-12.0 / 20.0), delta=0.002)

    def test_the_value_is_clamped_to_minus_forty_and_zero(self):
        base = self.peak_with(None)
        self.assertAlmostEqual(base - self.peak_with("level_db = -80\n"), 40.0, delta=0.2)
        self.assertAlmostEqual(base - self.peak_with("level_db = 6\n"), 0.0, delta=0.05)

    def test_no_file_and_unusable_files_mean_zero_db(self):
        base = self.peak_with(None)
        for junk in ("", "level_db = abc\n", "level_db = nan\n", "level_db = inf\n",
                     "level_db = -inf\n", "volume = -6\n"):
            self.assertAlmostEqual(self.peak_with(junk), base, delta=0.05, msg=junk)

    def test_the_level_follows_the_volume_taper(self):
        """At a lower volume the Level still subtracts the same 6 dB."""
        base = self.peak_with(None, volume=50)
        low = self.peak_with("level_db = -6\n", volume=50)
        self.assertAlmostEqual(base - low, 6.0, delta=0.1)


# ---------------------------------------------------------------- CS8 loop

def loop_source_dir():
    """A copy of the two C files for the daemon loop, with the paths under
    /run/biscuit-dsp and /etc/biscuit moved into a temporary tree (the
    "sed" of the harness). DSP_SRC picks another tree to copy from."""
    if "loop_src" in _STATE:
        return _STATE["loop_src"]
    root = tempfile.mkdtemp(prefix="loop-", dir=os.environ.get("BISCUIT_TEST_TMP"))
    _STATE["loop_root"] = root
    for sub in ("src", "run", "etc"):
        os.mkdir(os.path.join(root, sub))
    src = Path(os.environ.get("DSP_SRC") or DEVICE)
    for name in ("biscuit-echo-reference.c", "biscuit-echo-reference.h"):
        shutil.copy(src / name, os.path.join(root, "src", name))
    text = (src / "biscuit-dsp.c").read_text()
    text = text.replace("/run/biscuit-dsp", root + "/run")
    text = text.replace("/etc/biscuit/", root + "/etc/")
    Path(root, "src", "biscuit-dsp.c").write_text(text)
    _STATE["loop_src"] = os.path.join(root, "src")
    return _STATE["loop_src"]


def build_loop(name, *defines):
    """Build the daemon against alsa_loop_stub.c with a fake clock; return the
    binary. NOW_HOOK is set whatever `defines` say."""
    build()                                   # skip here when there is no gcc
    out = os.path.join(_STATE["loop_root"] if "loop_root" in _STATE else build(), "b-" + name)
    if os.path.exists(os.path.join(out, "dsp")):
        return os.path.join(out, "dsp")
    env = dict(os.environ, DSP_SRC=loop_source_dir(),
               STUB_C=str(HERE / "alsa_loop_stub.c"),
               EXTRA=" ".join(("-DNOW_HOOK=loop_now",) + defines))
    r = subprocess.run(["sh", str(HERE / "build.sh"), out], env=env,
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    if r.returncode != 0:
        raise AssertionError("loop build (%s) failed:\n%s"
                             % (name, r.stdout.decode("utf-8", "replace")[-1500:]))
    return os.path.join(out, "dsp")


def run_loop(binary, raw, conf=None, cmds=None, eio=None, open_fail=None):
    """Run the daemon over raw (stereo S16 bytes) until the stub's file ends.

    conf     text of mbcl.conf, or None for no file
    cmds     LOOP_CMDS, e.g. "100:hold;3000:release"
    eio      (a, b): writes fail while periods a..b-1 are being read
    open_fail  seconds of fake time during which opening the codec fails
    Returns (output bytes, stats dict, CPU seconds of the process)."""
    import resource
    root = _STATE["loop_root"]
    work = tempfile.mkdtemp(prefix="run-", dir=root)
    try:
        conf_path = os.path.join(root, "etc", "mbcl.conf")
        if os.path.exists(conf_path):
            os.remove(conf_path)
        if conf is not None:
            Path(conf_path).write_text(conf)
        Path(work, "in.raw").write_bytes(raw)
        env = dict(os.environ, BISCUIT_DSP_VOL="100",
                   LOOP_IN=os.path.join(work, "in.raw"),
                   LOOP_OUT=os.path.join(work, "out.raw"),
                   LOOP_STATS=os.path.join(work, "stats"),
                   LOOP_FIFO=os.path.join(root, "run", "control"),
                   BISCUIT_ECHO_REFERENCE_PATH=os.path.join(work, "echo-ref"))
        for k in ("LOOP_CMDS", "LOOP_EIO", "LOOP_OPEN_FAIL"):
            env.pop(k, None)
        # the daemon starts at volume 0, so the first thing it is told is 100
        env["LOOP_CMDS"] = "0:volume 100;" + (cmds or "")
        if eio:
            env["LOOP_EIO"] = "%d:%d" % eio
        if open_fail:
            env["LOOP_OPEN_FAIL"] = str(open_fail)
        before = resource.getrusage(resource.RUSAGE_CHILDREN)
        r = subprocess.run([binary, "-i", "x", "-o", "y"], env=env, timeout=300,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        after = resource.getrusage(resource.RUSAGE_CHILDREN)
        if r.returncode != 0:
            raise AssertionError("dsp exited %d: %s" % (r.returncode, r.stderr.decode()[-500:]))
        cpu = (after.ru_utime + after.ru_stime) - (before.ru_utime + before.ru_stime)
        stats = {"open_at": [], "close_at": []}
        for ln in Path(work, "stats").read_text().splitlines():
            k, v = ln.split()
            if k in ("open_at", "close_at"):
                stats[k].append(float(v))
            else:
                stats[k] = int(v)
        out = Path(work, "out.raw").read_bytes() if os.path.exists(os.path.join(work, "out.raw")) else b""
        return out, stats, cpu
    finally:
        shutil.rmtree(work, ignore_errors=True)


def zeros(seconds):
    return bytes(int(seconds * RATE) * 4)


def loop_tearDown():
    root = _STATE.pop("loop_root", None)
    _STATE.pop("loop_src", None)
    if root:
        shutil.rmtree(root, ignore_errors=True)


class LoopTests(unittest.TestCase):
    """CS8: the codec's idle release, hold and retry rules, run through the
    daemon loop with a file for a sound card and a fake clock."""

    @classmethod
    def setUpClass(cls):
        build()
        loop_source_dir()
        cls.burst = Path(build(), "clip.raw").read_bytes()[:BURST_FRAMES * 4]
        cls.dsp = build_loop("default")
        cls.dsp_noskip = build_loop("noskip", "-DSILENCE_SKIP_PERIODS=0")

    @classmethod
    def tearDownClass(cls):
        loop_tearDown()

    def two_bursts(self, gap_s, tail_s=3):
        return self.burst + zeros(gap_s) + self.burst + zeros(tail_s)

    # --- the silence fast path
    def test_fast_path_is_bit_identical_with_the_codec_held(self):
        """Held open (idle_release_s = 0) the 40 s of zeros go through the
        chain without the shortcut and past it with it: same bytes."""
        raw = self.two_bursts(40)
        conf = "idle_release_s = 0\n"
        a, sa, _ = run_loop(self.dsp_noskip, raw, conf)
        b, sb, _ = run_loop(self.dsp, raw, conf)
        print("output %d bytes, identical: %s" % (len(a), a == b))
        self.assertEqual(len(a), len(b))
        self.assertTrue(a == b)
        # not vacuous: both bursts are in the output, loud, and the gap is zero
        s = array.array("h"); s.frombytes(a)
        left = s[0::2]
        gap = left[BURST_FRAMES + 2 * RATE:BURST_FRAMES + 38 * RATE]
        self.assertGreater(peak_dbfs(left[:BURST_FRAMES]), -20.0)
        self.assertGreater(peak_dbfs(left[BURST_FRAMES + 40 * RATE:BURST_FRAMES * 2 + 40 * RATE]), -20.0)
        self.assertTrue(all(v == 0 for v in gap))

    def test_fast_path_is_bit_identical_at_the_default_release_too(self):
        raw = self.two_bursts(40)
        a, _, _ = run_loop(self.dsp_noskip, raw)
        b, _, _ = run_loop(self.dsp, raw)
        self.assertTrue(a == b)

    def test_fast_path_after_a_volume_change_in_the_silence(self):
        """The gains keep slewing through the skipped periods. The command is
        at period 700 (3.7 s), inside the skipped stretch, which starts at
        period 375 of the silence (about 2.6 s); the second burst is at 5.6 s."""
        raw = self.burst + zeros(5) + self.burst + zeros(2)
        conf = "idle_release_s = 0\n"
        a, _, _ = run_loop(self.dsp_noskip, raw, conf, cmds="700:volume 40;")
        b, _, _ = run_loop(self.dsp, raw, conf, cmds="700:volume 40;")
        self.assertEqual(len(a), len(b))
        sa = array.array("h"); sa.frombytes(a)
        sb = array.array("h"); sb.frombytes(b)
        second = sa[2 * int(5.6 * RATE):2 * int(6.3 * RATE)]
        self.assertGreater(peak_dbfs(second), -40.0)       # the second burst is there
        worst = max(abs(x - y) for x, y in zip(sa, sb))
        print("largest sample difference after a volume change: %d" % worst)
        self.assertEqual(worst, 0)

    def test_fast_path_is_bit_identical_with_the_compressors_bypassed(self):
        # with the compressors bypassed only the push gain slews, and it only
        # moves with the volume when the taper is before the limiter
        raw = self.two_bursts(10)
        conf = "idle_release_s = 0\nbypass = 1\nvolume_after_limiter = 0\n"
        a, _, _ = run_loop(self.dsp_noskip, raw, conf, cmds="700:volume 40;")
        b, _, _ = run_loop(self.dsp, raw, conf, cmds="700:volume 40;")
        self.assertEqual(len(a), len(b))
        self.assertTrue(a == b)

    def same_but_for_the_stale_tail(self, raw, conf, **kw):
        """Run with and without the shortcut. When the codec was down while the
        silence began, the chain was never run on that silence, so without the
        shortcut it still holds the last sound and plays its tail (some 40 ms of
        it) the moment the codec is back; the shortcut starts from a cleared
        chain and writes zeros there. That tail is the only difference allowed:
        a cluster of at most 4096 frames, all zero in the shortcut's output.
        Everything else, the second sound included, is the same bytes."""
        a, sa, _ = run_loop(self.dsp_noskip, raw, conf, **kw)
        b, sb, _ = run_loop(self.dsp, raw, conf, **kw)
        s1 = array.array("h"); s1.frombytes(a)
        s2 = array.array("h"); s2.frombytes(b)
        idx = [i for i, (x, y) in enumerate(zip(s1, s2)) if x != y]
        span = (idx[-1] - idx[0]) // 2 if idx else 0
        print("%d bytes, opens %d/%d, samples differing %d, spread %d frames"
              % (len(a), sa["opens"], sb["opens"], len(idx), span))
        self.assertEqual(len(a), len(b))
        self.assertLessEqual(span, 4096)
        self.assertTrue(all(s2[i] == 0 for i in idx))
        # not vacuous: the second sound is in the output, loud
        self.assertGreater(peak_dbfs(s2[len(s2) // 2:][0::2]), -20.0)
        return sb

    def test_fast_path_after_an_open_that_failed_through_the_first_two_seconds(self):
        """Held codec that could not be opened until 6 s: the burst went through
        process() but the periods of silence after it did not (nothing to write
        them to), so the chain was still full of the burst when the codec came
        up 5.4 s into the silence, past the 2 s of the shortcut. The shortcut
        must start from a cleared chain, so the second burst is the same bytes
        as without it."""
        raw = self.burst + zeros(10) + self.burst + zeros(2)
        st = self.same_but_for_the_stale_tail(
            raw, "idle_release_s = 0\n", open_fail=5)
        self.assertEqual(st["opens"], 1)
        self.assertGreater(st["open_at"][0], 5.0)

    def test_fast_path_after_a_write_error_in_the_first_two_seconds(self):
        """The codec is closed by one write error just after the burst; it is
        open again before the silence has lasted 2 s or after, depending on the
        reopen rule, and the shortcut must not start from the burst's state
        either way."""
        raw = self.burst + zeros(10) + self.burst + zeros(2)
        self.same_but_for_the_stale_tail(
            raw, "idle_release_s = 0\n", eio=(113, 114))

    def test_fast_path_after_a_write_error_that_lasts_past_the_first_two_seconds(self):
        """The same with errors for the first 3.2 s of the silence, so the
        codec comes back with the silence counter already past the 375."""
        raw = self.burst + zeros(10) + self.burst + zeros(2)
        self.same_but_for_the_stale_tail(
            raw, "idle_release_s = 0\n", eio=(113, 800))

    def test_cpu_time_on_40_s_of_zeros_falls(self):
        raw = zeros(40)
        conf = "idle_release_s = 0\n"
        _, _, slow = run_loop(self.dsp_noskip, raw, conf)
        _, _, fast = run_loop(self.dsp, raw, conf)
        print("CPU for 40 s of zeros, held: %.3f s without the fast path, %.3f s with it"
              % (slow, fast))
        self.assertLess(fast, 0.25 * slow)
        # at the default, today's release already stops the work after 10 s
        _, _, slow10 = run_loop(self.dsp_noskip, self.burst + raw)
        _, _, fast10 = run_loop(self.dsp, self.burst + raw)
        print("CPU for a burst and 40 s of zeros, default: %.3f s before, %.3f s now"
              % (slow10, fast10))
        self.assertLess(fast10, slow10)

    # --- open and close counts
    def test_default_releases_after_ten_seconds(self):
        raw = self.two_bursts(40)
        for conf in (None, "idle_release_s = 10\n"):
            _, st, _ = run_loop(self.dsp, raw, conf)
            print("default: opens %d closes %d, closes at %s"
                  % (st["opens"], st["closes"], st["close_at"]))
            self.assertEqual((st["opens"], st["closes"]), (2, 2))
            # the first burst ends at 0.6 s; the release follows 10 s later
            self.assertAlmostEqual(st["close_at"][0], 10.6, delta=0.3)
            self.assertGreater(st["open_at"][1], 40.0)

    def test_idle_release_zero_holds_the_codec(self):
        raw = self.two_bursts(40)
        _, st, _ = run_loop(self.dsp, raw, "idle_release_s = 0\n")
        print("held: opens %d closes %d, first open at %.3f s" % (
            st["opens"], st["closes"], st["open_at"][0]))
        self.assertEqual((st["opens"], st["closes"]), (1, 1))
        self.assertLess(st["open_at"][0], 0.1)               # before the first sound
        self.assertGreater(st["close_at"][0], 40.0)          # only at the end

    def test_idle_release_s_values(self):
        raw = self.burst + zeros(15)
        for text, lo, hi in (("3", 3.3, 3.9), ("10", 10.3, 10.9), ("-1", 10.3, 10.9),
                             ("abc", 10.3, 10.9), ("nan", 10.3, 10.9),
                             ("0.001", 0.5, 1.0)):
            _, st, _ = run_loop(self.dsp, raw, "idle_release_s = %s\n" % text)
            print("idle_release_s = %s: first close at %.2f s" % (text, st["close_at"][0]))
            self.assertEqual(st["opens"], 1, text)
            self.assertTrue(lo <= st["close_at"][0] <= hi, (text, st["close_at"]))

    def test_wake_still_opens_the_codec_for_ten_seconds(self):
        _, st, _ = run_loop(self.dsp, zeros(30), cmds="100:wake")
        self.assertEqual((st["opens"], st["closes"]), (1, 1))
        self.assertAlmostEqual(st["open_at"][0], 0.55, delta=0.1)
        self.assertAlmostEqual(st["close_at"][0], 10.6, delta=0.3)

    # --- the verbs
    def test_hold_keeps_the_codec_open_and_release_lets_it_go(self):
        _, st, _ = run_loop(self.dsp, zeros(30))
        self.assertEqual(st["opens"], 0)                     # nothing plays, nothing opens
        _, st, _ = run_loop(self.dsp, zeros(30), cmds="100:hold")
        print("hold: open at %.2f s, close at %.2f s" % (st["open_at"][0], st["close_at"][0]))
        self.assertEqual((st["opens"], st["closes"]), (1, 1))
        self.assertAlmostEqual(st["open_at"][0], 0.55, delta=0.1)
        self.assertGreater(st["close_at"][0], 29.0)          # not at ten seconds
        _, st, _ = run_loop(self.dsp, zeros(30), cmds="100:hold;3000:release")
        print("hold then release: open at %.2f s, close at %.2f s"
              % (st["open_at"][0], st["close_at"][0]))
        self.assertAlmostEqual(st["close_at"][0], 3000 * 256 / 48000.0, delta=0.2)

    def test_release_does_not_override_idle_release_zero(self):
        _, st, _ = run_loop(self.dsp, zeros(30), "idle_release_s = 0\n", cmds="100:release")
        self.assertEqual((st["opens"], st["closes"]), (1, 1))
        self.assertGreater(st["close_at"][0], 29.0)

    # --- the retry rules
    def test_a_write_error_reopens_at_most_once_per_two_seconds(self):
        """-EIO on every write for 8.5 s with the codec held: one open per
        two seconds, never one per period."""
        _, st, _ = run_loop(self.dsp, zeros(20), "idle_release_s = 0\n", eio=(400, 1990))
        gaps = [b - a for a, b in zip(st["open_at"], st["open_at"][1:])]
        print("held, EIO for 8.5 s: %d opens, smallest gap %.2f s" % (st["opens"], min(gaps)))
        self.assertGreaterEqual(min(gaps), 2.0 - 0.01)
        self.assertLessEqual(st["opens"], 7)
        self.assertGreater(st["opens"], 2)
        # and the codec is open again once the errors stop
        self.assertEqual(st["opens"], st["closes"])
        self.assertGreater(st["close_at"][-1], 19.0)

    def test_a_write_error_under_a_playing_stream_waits_and_recovers(self):
        tone = (self.burst * 40)                     # 24 s of sound
        out, st, _ = run_loop(self.dsp, tone, eio=(200, 1200))
        gaps = [b - a for a, b in zip(st["open_at"], st["open_at"][1:])]
        print("playing, EIO for 5.3 s: %d opens, smallest gap %.2f s"
              % (st["opens"], min(gaps)))
        self.assertGreaterEqual(min(gaps), 2.0 - 0.01)
        self.assertLessEqual(st["opens"], 5)
        # after the errors the stream plays again: sound reaches the codec
        s = array.array("h"); s.frombytes(out)
        left = s[0::2]
        late = left[-5 * RATE:]
        self.assertGreater(peak_dbfs(late), -20.0)

    def test_one_transient_error_after_a_long_open_is_reopened_at_once(self):
        """The two seconds count from the last successful open: a codec that
        had been open for 6 s and fails one write is opened again within a
        period, and the stream loses that one period, not two seconds."""
        period = 256 / RATE
        tone = self.burst * 40                       # 24 s of sound
        clean, _, _ = run_loop(self.dsp, tone)
        out, st, _ = run_loop(self.dsp, tone, eio=(1200, 1201))
        # every open writes six periods of silence first (the stub's prefill)
        lost = (len(clean) - len(out)) // 4 + 6 * 256
        print("one -EIO at 6.4 s, playing: reopened %.3f s later, %d frames lost"
              % (st["open_at"][1] - 1200 * period, lost))
        self.assertEqual(st["opens"], 2)
        self.assertLess(st["open_at"][1] - 1200 * period, 3 * period)
        self.assertLessEqual(lost, 2 * 256)

    def test_one_transient_error_with_the_codec_held_is_reopened_at_once(self):
        period = 256 / RATE
        _, st, _ = run_loop(self.dsp, zeros(20), "idle_release_s = 0\n", eio=(1000, 1001))
        print("held, one -EIO at %.2f s: reopened %.3f s later"
              % (1000 * period, st["open_at"][1] - 1000 * period))
        self.assertEqual(st["opens"], 2)
        self.assertLess(st["open_at"][1] - 1000 * period, 3 * period)

    def test_a_second_error_within_two_seconds_of_opening_waits(self):
        """Two bad writes in a row: the first close is followed by an open at
        once (the codec was old), that open fails too, and the next one waits
        until two seconds after it."""
        period = 256 / RATE
        _, st, _ = run_loop(self.dsp, zeros(20), "idle_release_s = 0\n", eio=(1000, 1003))
        gaps = [b - a for a, b in zip(st["open_at"], st["open_at"][1:])]
        print("held, -EIO for 3 periods at %.2f s: opens at %s, gaps %s"
              % (1000 * period, ["%.3f" % t for t in st["open_at"][1:4]],
                 ["%.3f" % g for g in gaps]))
        self.assertLess(st["open_at"][1] - 1000 * period, 3 * period)
        self.assertGreaterEqual(gaps[1], 2.0 - 0.01)
        self.assertLess(gaps[1], 2.0 + 0.05)

    def test_the_retry_limit_is_what_stops_the_storm(self):
        """The same run with the limit set to 0 opens once per period; this is
        the case that fails on a tree without the rule."""
        storm = build_loop("noretry", "-DHOLD_RETRY_S=0.0")
        _, st, _ = run_loop(storm, zeros(20), "idle_release_s = 0\n", eio=(400, 1990))
        print("without the limit: %d opens" % st["opens"])
        self.assertGreater(st["opens"], 500)

    def test_a_failed_open_is_retried_every_two_seconds(self):
        _, st, _ = run_loop(self.dsp, zeros(20), "idle_release_s = 0\n", open_fail=7)
        print("open refused for 7 s: %d attempts, opened at %.2f s" % (st["attempts"], st["open_at"][0]))
        self.assertEqual(st["opens"], 1)
        self.assertTrue(7.0 <= st["open_at"][0] <= 9.1)
        self.assertLessEqual(st["attempts"], 6)

    def test_the_first_sound_after_an_idle_release_does_not_wait(self):
        """The release moves the retry time, but a sound opens the codec at
        once: the second burst's open is within a period of its start."""
        raw = self.two_bursts(11)           # the sound starts 1 s after the release
        _, st, _ = run_loop(self.dsp, raw)
        self.assertEqual(st["opens"], 2)
        second_start = 0.6 + 11
        self.assertLess(st["open_at"][1] - second_start, 0.02)


if __name__ == "__main__":
    unittest.main()
