#!/usr/bin/env python3
"""The Sendspin player patches (device-amazon-biscuit sendspin-*.diff), on the
PC with no Echo: every diff applies in build order, the numpy fades give the
same bytes as the per-sample loops they replace, the device volume is
reported back without the hook and the watcher driving each other, and a
starved player keeps the last frame it output.

Run from the repository root, with Python 3 and numpy 2.x, where patch(1) is
on PATH (Git Bash or WSL):

    python3 -I tools/tests/sendspin/test_sendspin_patches.py -v [Class[.test]]

(Run as a script: with -I, "-m unittest PATH" cannot import the file. Where
numpy is installed in the user's site-packages, -I hides it: use -E -P then.)

Temp files go under BISCUIT_TEST_TMP (also set TMPDIR, TEMP and TMP to the
same folder).

WHAT THE TREE IS MADE FROM. With SENDSPIN_UPSTREAM=DIR (a folder holding
cli-new/ = sendspin-cli 9.1.0 and aio-new/ = aiosendspin 10.2.2, as exported
by the parity work) the pure-Python files of cli-new/sendspin and
aio-new/aiosendspin are copied: the check that the diffs apply to what the
build will install, before there is a bundle. Without it, only the
pure-Python files of sendspin/ and aiosendspin/ are taken out of
biscuit-sendspin-venv.tar.gz, never the whole tarball: the check on the
built bundle (until the bundle is rebuilt for 9.1.0 it is the old one, and
the diffs rightly do not apply to it). In both cases biscuit_sendspin_viz.py
is put beside the two packages, as package() installs it.

The tree is built the way package() in the APKBUILD builds it: the order of
the sendspin-*.diff files is read from package(), and each is applied with
"patch -p1 --fuzz=0". SENDSPIN_BASE=DIR builds it from another device
directory instead (its APKBUILD and its sendspin-*.diff files; its venv
tarball when it has one, else this tree's): the old-copy run, for example
on the files of an earlier release.

Cases:
  T1  the extract, and its refusal of a member that leaves the temp dir;
  T2  the diffs in package() order, each applied at fuzz 0;
  T3  _fade_in, _decay_frames and their constants lifted from the patched
      sendspin/audio.py by AST (no numpy in the lifted namespace: on the
      device the C volume extension is there and audio.py has no global np);
  T4  the lifted functions against the fork's per-sample loops (copied
      below), byte for byte, at 16, 24 and 32 bits, 1 and 2 channels; the
      time of both versions on 1024 frames is printed, not asserted;
  T5  the patched sendspin/hook_volume.py, loaded by file path under a test
      name with stub modules sendspin (an empty package) and
      sendspin.volume_controller (VolumeChangeCallback); a fake settings
      object, a fake hook process that exits 0, a fake clock for the
      module's time, _STATE_POLL_S = 0 (each poll is one turn of the loop);
  T6  _read_input_frames_bulk of the patched sendspin/audio.py, loaded the
      same way with stubs for what it imports at the top: sounddevice
      (CallbackFlags), aiosendspin, aiosendspin.client,
      aiosendspin.client.time_sync (SendspinTimeFilter), sendspin.audio_devices
      (SOUNDDEVICE_DTYPE_MAP, AudioDevice) and sendspin._volume (apply_volume,
      never called: the C extension the unit has, so the numpy fallback
      import does not run). The fake format also has bit_depth, which the
      fade out on the padding reads, and the player a _tail_silent event,
      which the patched function sets.
  T8  the patched sendspin/cli.py, by AST: both parsers take
      --hook-volume-state, and its value is the third argument of the one
      HookVolumeController call;
  T9  set_format and clear of the patched sendspin/audio.py, on an
      AudioPlayer made by its own constructor, with the stubs of T6 plus a
      fake sounddevice.RawOutputStream, a SOUNDDEVICE_DTYPE_MAP with the
      three bit depths and SendspinTimeFilter.reset: set_format keeps a
      saved frame of the new frame size and drops one of another size;
      clear keeps the saved frame, and with sound in it runs the tail wait
      (_wait_for_tail reads the stream's latency) before the stream's stop;
      with a silent frame it stops at once;
  T10 the visualiser wiring of the patched sendspin/daemon/daemon.py, by AST
      against the constructor of aiosendspin's SendspinClient: roles, the
      hello support object with the buffer only, the client/state object
      with the five types and 12 mel bins, the attach in both modes, and
      attach() against a client with exactly the listener methods of 10.2.2;
  T11 the visualiser data layout: frames packed by aiosendspin's own
      pack_visualizer_frame, parsed by the client's own parser (both lifted
      by AST), then handed to biscuit_sendspin_viz, whose 36-byte ring frame
      and state are checked;
  T12 what the dropped sendspin-media-commands.diff added is in the tree.
  T13 the recipe, the pins and the loopback test agree (text only): aiosendspin
      10.2.2 and the sendspin commit the diffs are written for, av 19.1.0
      built --no-binary against ffmpeg-dev (FFmpeg 9), no multidict in the venv.

tools/tests/sendspin/loopback_chroot.py is the other half: it runs a real
aiosendspin server and the daemon's client declarations on the loopback
interface, against the BUILT bundle, in the aarch64 chroot.

The drop path's one-line change in the audio callback is checked by reading,
not here.
"""

import __future__

import ast
import asyncio
import atexit
import importlib.util
import inspect
import io
import os
import queue
import random
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import types
import unittest
from collections.abc import Callable
from pathlib import Path
from typing import Final
from unittest import mock

import numpy  # noqa: F401 - loaded once here, before any stub is in place

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
DEV = REPO / "device" / "testing" / "device-amazon-biscuit"
BASE = Path(os.environ["SENDSPIN_BASE"]) if os.environ.get("SENDSPIN_BASE") else DEV
UPSTREAM = Path(os.environ["SENDSPIN_UPSTREAM"]) if os.environ.get("SENDSPIN_UPSTREAM") else None
TARBALL_NAME = "biscuit-sendspin-venv.tar.gz"
SITE = "sendspin/lib/python3.15/site-packages/"
PACKAGES = ("sendspin/", "aiosendspin/")
TMP = os.environ.get("BISCUIT_TEST_TMP")

# The build order: the visualizer, then the fork's three. (A
# sendspin-media-commands.diff stood second until aiosendspin 6.1.0 gained
# what it added.)
ORDER = (
    "sendspin-visualizer-roles.diff",
    "sendspin-client-visualizer.diff",
    "sendspin-starved-silence.diff",
    "sendspin-volume-feedback.diff",
    "sendspin-stop-fade.diff",
)
# The files the six diffs change: all must be in the tree that is extracted.
CHANGED = (
    "sendspin/audio.py",
    "sendspin/cli.py",
    "sendspin/daemon/daemon.py",
    "sendspin/hook_volume.py",
)


def mkdtemp(prefix):
    path = Path(tempfile.mkdtemp(prefix=prefix, dir=TMP))
    atexit.register(shutil.rmtree, path, True)
    return path


# ---------------------------------------------------------------------------
# T1, T2: the extract and the build order
# ---------------------------------------------------------------------------

def extract_python(tar_path, root):
    """Write the .py members under site-packages/sendspin/ and aiosendspin/
    into root, laid out as site-packages. Refuse a member that leaves root
    or is not a regular file. Returns the number of files written."""
    root = Path(root).resolve()
    count = 0
    with tarfile.open(tar_path) as tar:
        for member in tar:
            if not member.name.startswith(SITE):
                continue
            rel = member.name[len(SITE):]
            if not rel.startswith(PACKAGES) or not rel.endswith(".py"):
                continue
            dest = (root / rel).resolve()
            if dest == root or not dest.is_relative_to(root):
                raise ValueError("member leaves the temp dir: %s" % member.name)
            if not member.isfile():
                raise ValueError("not a regular file: %s" % member.name)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(tar.extractfile(member).read())
            count += 1
    return count


def copy_upstream(upstream, root):
    """Copy the .py files of cli-new/sendspin and aio-new/aiosendspin into
    root, laid out as site-packages. Returns the number of files copied."""
    root = Path(root)
    count = 0
    for src_dir, name in ((Path(upstream) / "cli-new" / "sendspin", "sendspin"),
                          (Path(upstream) / "aio-new" / "aiosendspin", "aiosendspin")):
        if not src_dir.is_dir():
            raise AssertionError("no %s" % src_dir)
        for path in sorted(src_dir.rglob("*.py")):
            dest = root / name / path.relative_to(src_dir)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(path.read_bytes())
            count += 1
    return count


def package_body(apkbuild):
    match = re.search(r"^package\(\) \{\n(.*?)^\}", apkbuild, re.S | re.M)
    if match is None:
        raise AssertionError("no package() in the APKBUILD")
    return match.group(1)


def package_order(apkbuild):
    """The sendspin-*.diff files package() applies, in its order."""
    order = []
    for line in package_body(apkbuild).splitlines():
        if line.strip().startswith("#"):
            continue
        order += re.findall(r'patch -p1 --fuzz=0 < "\$srcdir"/(sendspin-[A-Za-z0-9._-]+\.diff)', line)
    return order


def source_entries(apkbuild):
    match = re.search(r'^source="(.*?)"', apkbuild, re.S | re.M)
    if match is None:
        raise AssertionError("no source= in the APKBUILD")
    return match.group(1).split()


def tarball():
    own = BASE / TARBALL_NAME
    return own if own.exists() else DEV / TARBALL_NAME


_TREE = None


def build_tree():
    """Extract, then apply the diffs in package() order, stopping at the
    first that does not apply (as the build would). Built once per run."""
    global _TREE
    if _TREE is None:
        root = mkdtemp("sendspin-tree-")
        if UPSTREAM is not None:
            files = copy_upstream(UPSTREAM, root)
        else:
            files = extract_python(tarball(), root)
        (root / "biscuit_sendspin_viz.py").write_bytes((BASE / "biscuit_sendspin_viz.py").read_bytes()
                                                       if (BASE / "biscuit_sendspin_viz.py").exists()
                                                       else (DEV / "biscuit_sendspin_viz.py").read_bytes())
        apkbuild = (BASE / "APKBUILD").read_text(encoding="utf-8")
        order = package_order(apkbuild)
        applied, failed = [], None
        for name in order:
            with open(BASE / name, "rb") as diff:
                run = subprocess.run(["patch", "-p1", "--fuzz=0"], stdin=diff, cwd=root,
                                     capture_output=True, text=True)
            if run.returncode != 0:
                failed = (name, run.stdout + run.stderr)
                break
            applied.append((name, run.stdout))
        _TREE = types.SimpleNamespace(root=root, files=files, order=order, applied=applied,
                                      failed=failed, apkbuild=apkbuild)
    return _TREE


def patched_tree():
    tree = build_tree()
    if tree.failed is not None:
        raise AssertionError("%s did not apply:\n%s" % tree.failed)
    return tree


class T1Extract(unittest.TestCase):
    def test_a_python_files_of_both_packages(self):
        tree = build_tree()
        self.assertGreater(tree.files, 0)
        for rel in CHANGED:
            self.assertTrue((tree.root / rel).is_file(), rel)
        others = [p for p in tree.root.rglob("*") if p.is_file() and p.suffix != ".py"
                  and not p.name.endswith((".orig", ".rej"))]
        self.assertEqual(others, [], "only .py files are extracted")
        tops = sorted(p.name for p in tree.root.iterdir())
        self.assertEqual(tops, ["aiosendspin", "biscuit_sendspin_viz.py", "sendspin"])

    def test_b_member_leaving_the_temp_dir_is_refused(self):
        work = mkdtemp("sendspin-evil-")
        evil = work / "evil.tar.gz"
        with tarfile.open(evil, "w:gz") as tar:
            data = b"x = 1\n"
            info = tarfile.TarInfo(SITE + "sendspin/../../../../../../escaped.py")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        out = work / "out"
        out.mkdir()
        landing = Path(os.path.abspath(out / "sendspin/../../../../../../escaped.py"))
        self.assertFalse(landing.exists())
        with self.assertRaises(ValueError):
            extract_python(evil, out)
        self.assertEqual(list(work.rglob("escaped.py")), [])
        self.assertFalse(landing.exists())


class T2Apply(unittest.TestCase):
    def test_a_order_read_from_package(self):
        tree = build_tree()
        self.assertEqual(tuple(tree.order), ORDER)

    def test_b_every_diff_is_in_source_and_applied(self):
        tree = build_tree()
        on_disk = sorted(p.name for p in BASE.glob("sendspin-*.diff"))
        self.assertEqual(sorted(tree.order), on_disk, "every sendspin-*.diff is applied once")
        sources = source_entries(tree.apkbuild)
        for name in tree.order:
            self.assertIn(name, sources)

    def test_c_each_applies_at_fuzz_0(self):
        tree = build_tree()
        for name, out in tree.applied:
            print("  applied %s: %s" % (name, " | ".join(out.split("\n")).strip(" |")))
        self.assertIsNone(tree.failed, tree.failed and "%s did not apply:\n%s" % tree.failed)
        self.assertEqual([name for name, _ in tree.applied], tree.order)
        rejects = list(tree.root.rglob("*.rej"))
        self.assertEqual(rejects, [])

    def test_d_header_loop_names_every_changed_file(self):
        tree = build_tree()
        changed = set()
        for name in tree.order:
            text = (BASE / name).read_text(encoding="utf-8")
            changed |= set(re.findall(r"^\+\+\+ b/(\S+)", text, re.M))
        # The Apache-2.0 header loop is the one whose sed names the diffs.
        loops = [m for m in re.finditer(r"for _f in ([^;]*); do(.*?)\bdone\b",
                                        package_body(tree.apkbuild), re.S)
                 if "sendspin-*.diff" in m.group(2)]
        self.assertEqual(len(loops), 1, "one header loop for the sendspin diffs")
        named = set(loops[0].group(1).replace("\\", " ").split())
        self.assertEqual(sorted(changed - named), [])


# ---------------------------------------------------------------------------
# T3, T4: the fades
# ---------------------------------------------------------------------------

LIFT = ("_fade_in", "_decay_frames", "_FADE_IN_FRAMES", "_DECAY_PER_FRAME")


def lift_fades(path):
    """A class holding only the lifted members of AudioPlayer."""
    module = ast.parse(Path(path).read_text(encoding="utf-8"))
    cls = next(n for n in module.body if isinstance(n, ast.ClassDef) and n.name == "AudioPlayer")
    body, found = [], set()
    for node in cls.body:
        if isinstance(node, ast.FunctionDef) and node.name in LIFT:
            body.append(node)
            found.add(node.name)
        elif isinstance(node, ast.AnnAssign) and getattr(node.target, "id", "") in LIFT:
            body.append(node)
            found.add(node.target.id)
        elif isinstance(node, ast.Assign):
            names = {getattr(t, "id", "") for t in node.targets} & set(LIFT)
            if names:
                body.append(node)
                found |= names
    missing = sorted(set(LIFT) - found)
    if missing:
        raise AssertionError("not in AudioPlayer: %s" % ", ".join(missing))
    extra = {"type_params": []} if "type_params" in ast.ClassDef._fields else {}
    lifted = ast.Module(body=[ast.ClassDef(name="Lifted", bases=[], keywords=[], body=body,
                                           decorator_list=[], **extra)], type_ignores=[])
    ast.fix_missing_locations(lifted)
    ns = {"Final": Final, "__name__": "lifted_sendspin_audio"}
    exec(compile(lifted, str(path), "exec", flags=__future__.annotations.compiler_flag,
                 dont_inherit=True), ns)
    return ns["Lifted"]


# Copied from sendspin-stop-fade.diff in the fork jonasradke/pmaports-biscuit
# (6a6c626b56a7 with aa5ebdab0413), Apache-2.0: the per-sample loops of the
# fork, the oracle the numpy versions must match byte for byte.
class ForkLoops:
    # 10 ms at 48 kHz. Music starting mid-waveform out of silence - a track
    # start, a resume - is the same step as stopping on one, the other way.
    _FADE_IN_FRAMES: Final = 480

    def _fade_in(self, output_buffer: memoryview) -> None:
        """Ramp the output up where it goes from silence to sound."""
        assert self._format is not None
        frame_size = self._format.frame_size
        width = self._format.bit_depth // 8
        n_frames = len(output_buffer) // frame_size
        if n_frames == 0:
            return
        start = 0
        if self._fade_in_left == 0:
            if self._output_silent:
                data = bytes(output_buffer)
                sound = data.lstrip(b"\x00")
                if sound:
                    start = (len(data) - len(sound)) // frame_size
                    self._fade_in_left = self._FADE_IN_FRAMES
        if self._fade_in_left > 0:
            total = self._FADE_IN_FRAMES
            count = min(self._fade_in_left, n_frames - start)
            done = total - self._fade_in_left
            for f in range(start, start + count):
                gain = (done + f - start + 1) / total
                for pos in range(f * frame_size, (f + 1) * frame_size, width):
                    v = int.from_bytes(output_buffer[pos : pos + width], "little", signed=True)
                    output_buffer[pos : pos + width] = int(v * gain).to_bytes(
                        width, "little", signed=True
                    )
            self._fade_in_left -= count
        # Silence means a run of zero frames, not one: music crosses zero on
        # both channels at once now and then, and a fade in started there
        # would dip the music.
        self._output_silent = not any(output_buffer[-32 * frame_size :])

    # Per-frame gain of the fade out: -60 dB in 5 ms at 48 kHz. Truncating
    # toward zero, rather than rounding, makes it reach exact silence.
    _DECAY_PER_FRAME: Final = 10 ** (-3 / 240)

    def _decay_frames(self, last_frame: bytes, n_frames: int) -> bytes:
        """N frames continuing from last_frame, decaying to silence."""
        assert self._format is not None
        frame_size = self._format.frame_size
        width = self._format.bit_depth // 8
        if n_frames <= 0:
            return b""
        if len(last_frame) != frame_size or not any(last_frame):
            return b"\x00" * (n_frames * frame_size)
        values = [
            int.from_bytes(last_frame[i : i + width], "little", signed=True)
            for i in range(0, frame_size, width)
        ]
        out = bytearray(n_frames * frame_size)
        k = self._DECAY_PER_FRAME
        pos = 0
        for _ in range(n_frames):
            values = [int(v * k) for v in values]
            if not any(values):
                break  # the rest of out is already zero
            for v in values:
                out[pos : pos + width] = v.to_bytes(width, "little", signed=True)
                pos += width
        return bytes(out)


BITS = (16, 24, 32)
CHANNELS = (1, 2)
SIZES = (0, 1, 479, 480, 481, 1024)
# (output last ended in silence, frames of a fade in still to go)
STATES = ((True, 0), (False, 0), (True, 1), (False, 1), (True, 240), (False, 479),
          (True, 480), (False, 480))


def fmt(bits, channels):
    return types.SimpleNamespace(bit_depth=bits, channels=channels,
                                 frame_size=bits // 8 * channels, sample_rate=48000)


def pack(values, width):
    return b"".join(v.to_bytes(width, "little", signed=True) for v in values)


def limits(width):
    return -(1 << (8 * width - 1)), (1 << (8 * width - 1)) - 1


def rand_frames(rng, n, channels, width, small=False):
    lo, hi = (-2, 2) if small else limits(width)
    return pack([rng.randint(lo, hi) for _ in range(n * channels)], width)


def buffer_kinds(rng, n, bits, channels):
    """(name, bytes) of n frames."""
    width = bits // 8
    lo, hi = limits(width)
    fs = width * channels
    kinds = [
        ("random", rand_frames(rng, n, channels, width)),
        ("small", rand_frames(rng, n, channels, width, small=True)),
        ("all zeros", bytes(n * fs)),
        ("full scale +", pack([hi] * (n * channels), width)),
        ("full scale -", pack([lo] * (n * channels), width)),
        ("full scale +-", pack([hi, lo] * (n * channels // 2) + [hi] * (n * channels % 2), width)),
    ]
    for zeros in (1, 31, 32, 33, 240, n - 1):
        if 0 < zeros < n:
            kinds.append(("%d zero frames, then sound" % zeros,
                          bytes(zeros * fs) + rand_frames(rng, n - zeros, channels, width)))
    if n >= 2:
        # Sound starting inside a frame: only the top byte of its last
        # sample is set, so the first non-zero byte is not at a frame start.
        mid = n // 2
        frame = bytes(fs - 1) + b"\x40"
        kinds.append(("sound starting mid-frame", bytes(mid * fs) + frame
                      + rand_frames(rng, n - mid - 1, channels, width)))
    return kinds


def run_fades(cls, pcm, buffers, silent, left):
    player = cls()
    player._format = pcm
    player._output_silent = silent
    player._fade_in_left = left
    out = []
    for data in buffers:
        buf = bytearray(data)
        player._fade_in(memoryview(buf).cast("B"))
        out.append((bytes(buf), player._fade_in_left, player._output_silent))
    return out


def run_decay(cls, pcm, last, n):
    player = cls()
    player._format = pcm
    return player._decay_frames(last, n)


_LIFTED = None


def lifted():
    global _LIFTED
    if _LIFTED is None:
        _LIFTED = lift_fades(patched_tree().root / "sendspin" / "audio.py")
    return _LIFTED


class T3Lift(unittest.TestCase):
    def test_a_functions_and_constants_lift(self):
        cls = lifted()
        for name in LIFT:
            self.assertTrue(hasattr(cls, name), name)

    def test_b_constants_are_the_forks(self):
        cls = lifted()
        self.assertEqual(cls._FADE_IN_FRAMES, ForkLoops._FADE_IN_FRAMES)
        self.assertEqual(cls._FADE_IN_FRAMES, 480)
        self.assertEqual(cls._DECAY_PER_FRAME, ForkLoops._DECAY_PER_FRAME)
        self.assertEqual(cls._DECAY_PER_FRAME, 10 ** (-3 / 240))


class T4Fades(unittest.TestCase):
    def setUp(self):
        lifted()    # a file without the two functions fails once per test, here

    def compare_fades(self, pcm, buffers, silent, left, label):
        want = run_fades(ForkLoops, pcm, buffers, silent, left)
        got = run_fades(lifted(), pcm, buffers, silent, left)
        for i, (w, g) in enumerate(zip(want, got)):
            if w != g:
                self.fail("%s, buffer %d: numpy %r != loops %r" % (
                    label, i, (g[0][:24], g[1], g[2]), (w[0][:24], w[1], w[2])))
        return 1

    def test_a_fade_in_one_buffer(self):
        rng = random.Random(1)
        cases = 0
        for bits in BITS:
            for channels in CHANNELS:
                pcm = fmt(bits, channels)
                for n in SIZES:
                    for kind, data in buffer_kinds(rng, n, bits, channels):
                        for silent, left in STATES:
                            label = "%d-bit %dch %d frames %s, silent=%s left=%d" % (
                                bits, channels, n, kind, silent, left)
                            with self.subTest(label):
                                cases += self.compare_fades(pcm, [data], silent, left, label)
        print("  fade in, one buffer: %d cases" % cases)

    def test_b_fade_in_carried_over_buffers(self):
        rng = random.Random(2)
        sequences = ((100, 100), (479, 1), (1, 479), (240, 240), (1024, 1024),
                     (1, 479, 480), (0, 481, 1024), (240, 240, 240), (480, 0, 480),
                     (100, 1, 479), (200, 200, 200))
        cases = 0
        for bits in BITS:
            width = bits // 8
            for channels in CHANNELS:
                pcm = fmt(bits, channels)
                fs = width * channels
                for sizes in sequences:
                    buffers = [rand_frames(rng, n, channels, width) for n in sizes]
                    for silent, left in ((True, 0), (False, 0), (False, 300)):
                        label = "%d-bit %dch %s silent=%s left=%d" % (bits, channels, sizes,
                                                                      silent, left)
                        with self.subTest(label):
                            cases += self.compare_fades(pcm, buffers, silent, left, label)
                stories = {
                    # sound ends in 40 zero frames: the next buffer fades in again
                    "silence of 40 frames between": [
                        rand_frames(rng, 984, channels, width) + bytes(40 * fs),
                        rand_frames(rng, 1024, channels, width)],
                    # 31 zero frames is not silence: no new fade in
                    "31 zero frames between": [
                        rand_frames(rng, 993, channels, width) + bytes(31 * fs),
                        rand_frames(rng, 1024, channels, width)],
                    # silence, then sound after leading zeros, then the ramp's end
                    "zeros, leading zeros, sound": [
                        bytes(100 * fs),
                        bytes(50 * fs) + rand_frames(rng, 250, channels, width),
                        rand_frames(rng, 300, channels, width)],
                    "full scale after silence over three buffers": [
                        bytes(10 * fs) + pack([limits(width)[1]] * (190 * channels), width),
                        pack([limits(width)[0]] * (200 * channels), width),
                        pack([limits(width)[1]] * (200 * channels), width)],
                }
                for story, buffers in stories.items():
                    label = "%d-bit %dch %s" % (bits, channels, story)
                    with self.subTest(label):
                        cases += self.compare_fades(pcm, buffers, True, 0, label)
        print("  fade in, carried over buffers: %d cases" % cases)

    def test_c_decay(self):
        rng = random.Random(3)
        cases = 0
        for bits in BITS:
            width = bits // 8
            lo, hi = limits(width)
            for channels in CHANNELS:
                pcm = fmt(bits, channels)
                fs = width * channels
                lasts = {
                    "random": rand_frames(rng, 1, channels, width),
                    "full scale +": pack([hi] * channels, width),
                    "full scale -": pack([lo] * channels, width),
                    "full scale +-": pack([hi, lo][:channels] if channels == 2 else [lo], width),
                    "one": pack([1] * channels, width),
                    "minus one": pack([-1] * channels, width),
                    "small": pack([2, -35][:channels], width),
                    "zero frame": bytes(fs),
                    "wrong size, short": rand_frames(rng, 1, channels, width)[:-1] or b"\x01",
                    "wrong size, long": rand_frames(rng, 1, channels, width) + b"\x01",
                    "wrong size, empty": b"",
                    "wrong size, two frames": rand_frames(rng, 2, channels, width),
                }
                for n in (-1,) + SIZES:
                    for kind, last in lasts.items():
                        label = "%d-bit %dch %s, %d frames" % (bits, channels, kind, n)
                        with self.subTest(label):
                            want = run_decay(ForkLoops, pcm, last, n)
                            got = run_decay(lifted(), pcm, last, n)
                            self.assertEqual(got, want, label)
                            cases += 1
                # the wrong size gives zeros
                got = run_decay(lifted(), pcm, pack([hi] * channels, width) + b"\x00", 4)
                self.assertEqual(got, bytes(4 * fs))
        print("  decay: %d cases" % cases)

    def test_d_time_on_1024_frames_printed(self):
        rng = random.Random(4)
        for bits in BITS:
            width = bits // 8
            for channels in CHANNELS:
                pcm = fmt(bits, channels)
                data = rand_frames(rng, 1024, channels, width)
                last = pack([limits(width)[1]] * channels, width)
                line = []
                for name, cls in (("loops", ForkLoops), ("numpy", lifted())):
                    reps = 20
                    t0 = time.perf_counter()
                    for _ in range(reps):
                        run_fades(cls, pcm, [data], True, 0)
                    fade = (time.perf_counter() - t0) / reps * 1000
                    t0 = time.perf_counter()
                    for _ in range(reps):
                        run_decay(cls, pcm, last, 1024)
                    decay = (time.perf_counter() - t0) / reps * 1000
                    line.append("%s fade in %.3f ms, decay %.3f ms" % (name, fade, decay))
                print("  %d-bit %dch, 1024 frames: %s" % (bits, channels, "; ".join(line)))


# ---------------------------------------------------------------------------
# Loading a patched module by file path, with stubs
# ---------------------------------------------------------------------------

def stub_package(name):
    module = types.ModuleType(name)
    module.__path__ = []
    return module


def stub_module(name, **attrs):
    module = types.ModuleType(name)
    for key, value in attrs.items():
        setattr(module, key, value)
    return module


def load_by_path(path, name, stubs):
    """Load path as module name with stubs in sys.modules while it runs;
    afterwards sys.modules holds neither the stubs nor the module."""
    keys = list(stubs) + [name]
    saved = {key: sys.modules.get(key) for key in keys}
    try:
        sys.modules.update(stubs)
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    finally:
        for key in keys:
            if saved[key] is None:
                sys.modules.pop(key, None)
            else:
                sys.modules[key] = saved[key]
    return module


def load_hook_volume():
    stubs = {
        "sendspin": stub_package("sendspin"),
        "sendspin.volume_controller": stub_module(
            "sendspin.volume_controller", VolumeChangeCallback=Callable[[int, bool], None]),
    }
    return load_by_path(patched_tree().root / "sendspin" / "hook_volume.py",
                        "biscuit_test_hook_volume", stubs)


class FakeStream:
    """A sounddevice.RawOutputStream that opens nothing. Reads of latency and
    calls of stop and close are written to log."""

    def __init__(self, log=None, *, stream_latency=0.0, **kwargs):
        # kwargs are those of RawOutputStream, latency="high" among them.
        self.log = [] if log is None else log
        self._latency = stream_latency
        self.kwargs = kwargs

    @property
    def latency(self):
        self.log.append("latency")
        return self._latency

    def stop(self):
        self.log.append("stop")

    def close(self):
        self.log.append("close")


def load_audio():
    class AudioDevice:
        pass

    class SendspinTimeFilter:
        def __init__(self, *args, **kwargs):
            pass

        def reset(self):
            pass

    def apply_volume(*args, **kwargs):
        raise AssertionError("the volume extension stub is not to be called")

    stubs = {
        "sounddevice": stub_module("sounddevice", CallbackFlags=type("CallbackFlags", (), {}),
                                   RawOutputStream=FakeStream),
        "aiosendspin": stub_package("aiosendspin"),
        "aiosendspin.client": stub_package("aiosendspin.client"),
        "aiosendspin.client.time_sync": stub_module("aiosendspin.client.time_sync",
                                                    SendspinTimeFilter=SendspinTimeFilter),
        "sendspin": stub_package("sendspin"),
        "sendspin.audio_devices": stub_module("sendspin.audio_devices",
                                              SOUNDDEVICE_DTYPE_MAP={16: "int16", 24: "int24",
                                                                     32: "int32"},
                                              AudioDevice=AudioDevice),
        "sendspin._volume": stub_module("sendspin._volume", apply_volume=apply_volume),
    }
    return load_by_path(patched_tree().root / "sendspin" / "audio.py",
                        "biscuit_test_sendspin_audio", stubs)


# ---------------------------------------------------------------------------
# T5: volume feedback
# ---------------------------------------------------------------------------

class FakeClock:
    def __init__(self, now):
        self.now = now

    def monotonic(self):
        return self.now


class FakeSettings:
    def __init__(self, volume, muted=False):
        self.player_volume = volume
        self.player_muted = muted
        self.updates = []

    def update(self, **values):
        self.updates.append(values)
        for key, value in values.items():
            setattr(self, key, value)


class FakeProcess:
    returncode = 0

    async def communicate(self):
        return b"", b""


T0 = 1000.0     # the fake clock at the first hook request


class T5VolumeFeedback(unittest.TestCase):
    def setUp(self):
        self.hv = load_hook_volume()
        self.clock = FakeClock(T0)
        self.hv.time = self.clock
        self.hv._STATE_POLL_S = 0
        self.dir = mkdtemp("sendspin-volume-")
        self.state = self.dir / "volume"
        self.mtime_ns = 1_700_000_000_000_000_000
        self.hook_calls = []

        async def fake_exec(*argv, **kwargs):
            self.hook_calls.append(argv)
            return FakeProcess()

        patcher = mock.patch.object(asyncio, "create_subprocess_exec", fake_exec)
        patcher.start()
        self.addCleanup(patcher.stop)

    def write(self, text):
        """Write the state file and give it a new mtime_ns."""
        self.state.write_bytes(text.encode("ascii"))
        self.mtime_ns += 1_000_000_000
        os.utime(self.state, ns=(self.mtime_ns, self.mtime_ns))

    def controller(self, settings):
        """The controller with the state file. A controller whose constructor
        takes no state file (the old copy) is made without one."""
        init = inspect.signature(self.hv.HookVolumeController.__init__)
        if len(init.parameters) > 3:
            return self.hv.HookVolumeController("volume-hook", settings, str(self.state))
        return self.hv.HookVolumeController("volume-hook", settings)

    async def ticks(self, n=50):
        for _ in range(n):
            await asyncio.sleep(0)

    async def at(self, now, text=None):
        """Move the clock to now, write text if given, let the watcher poll."""
        self.clock.now = now
        if text is not None:
            self.write(text)
        await self.ticks()

    async def started(self, persisted=30, file="30\n"):
        """Persisted level and file, start_monitoring, the new tasks."""
        self.settings = FakeSettings(persisted)
        if file is not None:
            self.write(file)
        self.ctl = self.controller(self.settings)
        self.reports = []
        self.errors = []
        loop = asyncio.get_running_loop()
        loop.set_exception_handler(lambda _loop, context: self.errors.append(context))
        before = asyncio.all_tasks()
        await self.ctl.start_monitoring(lambda volume, muted: self.reports.append((volume, muted)))
        self.tasks = asyncio.all_tasks() - before
        await self.ticks()

    async def request(self, now, volume):
        self.clock.now = now
        await self.ctl.set_state(volume, muted=False)
        await self.ticks()

    def run_case(self, case):
        async def wrapped():
            try:
                await case()
            finally:
                if hasattr(self, "ctl"):
                    await self.ctl.stop_monitoring()
        asyncio.run(wrapped())

    def test_a_request_then_file_within_tolerance_inside_window(self):
        async def case():
            await self.started()
            await self.request(T0, 45)
            await self.at(T0 + 1.0, "47\n")
            self.assertEqual(self.reports, [])
            await self.at(T0 + 3.0)
            await self.at(T0 + 10.0)
            self.assertEqual(self.reports, [])
        self.run_case(case)

    def test_b_settled_step_becomes_the_base(self):
        async def case():
            await self.started()
            await self.request(T0, 45)
            await self.at(T0 + 3.0, "43\n")
            self.assertEqual(self.reports, [])
            await self.at(T0 + 4.0, "46\n")
            await self.at(T0 + 5.0)
            self.assertEqual(self.reports, [(46, False)])
        self.run_case(case)

    def test_c_device_change_after_window_reported_once(self):
        async def case():
            await self.started()
            await self.request(T0, 45)
            await self.at(T0 + 2.5, "60\n")
            await self.at(T0 + 3.0)
            await self.at(T0 + 10.0)
            self.assertEqual(self.reports, [(60, False)])
            self.assertEqual(self.settings.updates,
                             [{"player_volume": 45, "player_muted": False},
                              {"player_volume": 60, "player_muted": False}],
                             "the request, then the reported level, each persisted once")
        self.run_case(case)

    def test_d_device_change_inside_window_reported_when_it_ends(self):
        async def case():
            await self.started()
            await self.request(T0, 45)
            await self.at(T0 + 1.0, "60\n")
            await self.at(T0 + 1.9)
            self.assertEqual(self.reports, [], "not judged inside the window")
            await self.at(T0 + 2.5)
            await self.at(T0 + 5.0)
            self.assertEqual(self.reports, [(60, False)])
        self.run_case(case)

    def test_e_zero_is_a_level_not_mute(self):
        async def case():
            await self.started()
            await self.request(T0, 45)
            await self.at(T0 + 2.5, "0\n")
            await self.at(T0 + 5.0)
            self.assertEqual(self.reports, [(0, False)])
            self.assertEqual(self.settings.updates[-1], {"player_volume": 0, "player_muted": False})
        self.run_case(case)

    def test_f_missing_empty_or_bad_file(self):
        async def case():
            await self.started(persisted=45, file=None)
            await self.at(T0 + 10.0)
            self.assertFalse(self.state.exists())
            await self.at(T0 + 11.0, "")
            await self.at(T0 + 12.0, "4x\n")
            self.state.unlink()
            await self.at(T0 + 13.0)
            self.assertEqual(self.reports, [])
            self.assertEqual(self.errors, [])
            self.assertEqual(len(self.tasks), 1, "one watcher task")
            for task in self.tasks:
                self.assertFalse(task.done(), "the watcher is still running")
            await self.at(T0 + 14.0, "60\n")
            await self.at(T0 + 15.0)
            self.assertEqual(self.reports, [(60, False)])
        self.run_case(case)

    def test_g_slider_drag_with_file_trailing(self):
        async def case():
            await self.started()
            requests = list(range(40, 60, 2))
            self.assertEqual(len(requests), 10)
            for i, volume in enumerate(requests):
                await self.request(T0 + 0.1 * i, volume)
                if i >= 2:
                    await self.at(T0 + 0.1 * i, "%d\n" % requests[i - 2])
            await self.at(T0 + 1.0, "%d\n" % requests[-2])
            await self.at(T0 + 1.1, "57\n")
            for now in (T0 + 2.0, T0 + 2.95, T0 + 3.5, T0 + 10.0):
                await self.at(now)
            self.assertEqual(self.reports, [])
        self.run_case(case)

    def test_h_get_state_prefers_the_file(self):
        async def case():
            self.write("50\n")
            settings = FakeSettings(30)
            ctl = self.controller(settings)
            self.assertEqual(await ctl.get_state(), (50, False))
            self.assertEqual(settings.updates, [{"player_volume": 50, "player_muted": False}],
                             "the file's level is persisted")
            self.write("31\n")
            settings = FakeSettings(30)
            ctl = self.controller(settings)
            self.assertEqual(await ctl.get_state(), (30, False))
            self.assertEqual(settings.updates, [])
        asyncio.run(case())

    def test_j_mute_request_is_not_reported_back(self):
        async def case():
            await self.started()
            self.clock.now = T0
            await self.ctl.set_state(45, muted=True)
            await self.ticks()
            self.assertEqual(self.hook_calls[-1][-1], "0", "the hook gets 0 when muted")
            self.assertEqual(self.settings.updates[-1], {"player_volume": 45, "player_muted": True})
            await self.at(T0 + 2.5, "0\n")
            await self.at(T0 + 3.0, "2\n")
            await self.at(T0 + 5.0)
            self.assertEqual(self.reports, [], "the device's 0 for a mute is not a change")
            ctl = self.controller(FakeSettings(45, muted=True))
            self.assertEqual(await ctl.get_state(), (45, True), "a muted level stays muted")
            await self.at(T0 + 6.0, "20\n")
            await self.at(T0 + 7.0)
            self.assertEqual(self.reports, [(20, False)])
            self.assertEqual(self.settings.updates[-1], {"player_volume": 20, "player_muted": False})
        self.run_case(case)

    def test_i_stop_monitoring_ends_the_task(self):
        async def case():
            await self.started()
            self.assertEqual(len(self.tasks), 1, "start_monitoring starts one watcher task")
            await self.ctl.stop_monitoring()
            for task in self.tasks:
                self.assertTrue(task.done())
            await self.at(T0 + 10.0, "60\n")
            self.assertEqual(self.reports, [])
        self.run_case(case)


# ---------------------------------------------------------------------------
# T6: starved silence
# ---------------------------------------------------------------------------

class Chunk:
    def __init__(self, audio_data):
        self.audio_data = audio_data


FRAME_SIZE = 4      # 16-bit stereo


def frames16(*pairs):
    return b"".join(pack(list(pair), 2) for pair in pairs)


class T6StarvedSilence(unittest.TestCase):
    def setUp(self):
        self.audio = load_audio()

    def player(self, chunks):
        player = self.audio.AudioPlayer.__new__(self.audio.AudioPlayer)
        player._format = types.SimpleNamespace(frame_size=FRAME_SIZE, sample_rate=48000,
                                               bit_depth=16, channels=2)
        player._current_chunk = None
        player._current_chunk_offset = 0
        player._queued_duration_us = sum(len(c) // FRAME_SIZE for c in chunks) * 1_000_000 // 48000
        player._last_output_frame = b""
        player._tail_silent = threading.Event()
        pending = [Chunk(c) for c in chunks]

        def initialize_current_chunk():
            if not pending:
                raise queue.Empty
            player._current_chunk = pending.pop(0)
            player._current_chunk_offset = 0

        player._initialize_current_chunk = initialize_current_chunk
        player._advance_server_cursor_frames = lambda frames: None
        return player

    def test_a_three_queued_five_read(self):
        # Real frames whose first step of a fade out is already zero, so the
        # padding is silence with or without the stop fade after this diff.
        real = frames16((1, -1), (-1, 1), (1, 1))
        player = self.player([real])
        out = player._read_input_frames_bulk(5)
        self.assertEqual(out[:12], real)
        self.assertEqual(out[12:], bytes(8), "the last two frames are zeros")
        self.assertEqual(player._last_output_frame, bytes(FRAME_SIZE),
                         "the saved frame is a zero frame, not the third real frame")

    def test_b_three_queued_five_read_saved_frame_is_last_output(self):
        real = frames16((12000, -12000), (-20000, 20000), (30000, -30000))
        player = self.player([real])
        out = player._read_input_frames_bulk(5)
        self.assertEqual(out[:12], real)
        self.assertEqual(player._last_output_frame, out[-FRAME_SIZE:],
                         "the saved frame is the last frame output, padding included")
        self.assertNotEqual(player._last_output_frame, real[-FRAME_SIZE:])

    def test_c_five_queued_five_read(self):
        real = frames16((100, -100), (2000, -2000), (-3000, 3000), (32767, -32768), (-1234, 4321))
        player = self.player([real[:8], real[8:]])
        out = player._read_input_frames_bulk(5)
        self.assertEqual(out, real)
        self.assertEqual(player._last_output_frame, real[-FRAME_SIZE:], "the fifth real frame")


# ---------------------------------------------------------------------------
# T8: the state file flag in cli.py
# ---------------------------------------------------------------------------

class T8CliWiring(unittest.TestCase):
    def test_a_state_file_flag_reaches_the_controller(self):
        path = patched_tree().root / "sendspin" / "cli.py"
        tree = ast.parse(path.read_text(encoding="utf-8"))
        flags, controllers = 0, []
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if (isinstance(func, ast.Attribute) and func.attr == "add_argument" and node.args
                    and isinstance(node.args[0], ast.Constant)
                    and node.args[0].value == "--hook-volume-state"):
                flags += 1
            if isinstance(func, ast.Name) and func.id == "HookVolumeController":
                controllers.append(node)
        self.assertEqual(flags, 2, "--hook-volume-state on the main and the daemon parser")
        self.assertEqual(len(controllers), 1)
        args = [ast.unparse(arg) for arg in controllers[0].args]
        self.assertEqual(len(args), 3, args)
        self.assertEqual(args[0], "args.hook_set_volume")
        self.assertIn(args[2], ("getattr(args, 'hook_volume_state', None)",
                                "args.hook_volume_state"))


# ---------------------------------------------------------------------------
# T9: set_format and clear keep or drop the saved frame
# ---------------------------------------------------------------------------

class T9StopAndFormat(unittest.TestCase):
    def setUp(self):
        self.audio = load_audio()
        self.player = self.audio.AudioPlayer(lambda us: us, lambda us: us)
        self.addCleanup(self.player._stream_executor.shutdown, True)

    def set_format(self, bits, channels):
        pcm = types.SimpleNamespace(sample_rate=48000, channels=channels, bit_depth=bits,
                                    frame_size=bits // 8 * channels)
        audio_format = types.SimpleNamespace(pcm_format=pcm,
                                             codec=types.SimpleNamespace(value="pcm"))
        self.player.set_format(audio_format, types.SimpleNamespace(device_id=0))

    def test_a_set_format_keeps_a_frame_that_fits_and_drops_one_that_does_not(self):
        frame = frames16((1000, -1000))
        self.player._last_output_frame = frame
        self.set_format(16, 2)
        self.assertEqual(self.player._last_output_frame, frame, "same frame size: kept")
        self.set_format(24, 2)
        self.assertEqual(self.player._last_output_frame, b"", "another frame size: dropped")

    def test_b_clear_mid_music_keeps_the_frame_and_waits_for_the_tail(self):
        log = []
        frame = frames16((1000, -1000))
        self.player._stream = FakeStream(log)
        self.player._last_output_frame = frame
        self.player._tail_silent.set()
        self.player.clear()
        self.assertEqual(self.player._last_output_frame, frame, "kept for the fade out")
        self.assertFalse(self.player._tail_silent.is_set(), "clear() rearms the tail event")
        self.player._tail_silent.set()      # as the callback does once it is silent
        self.player._stream_executor.shutdown(wait=True)
        self.assertEqual(log, ["latency", "stop"], "the tail wait runs before the stop")

    def test_c_clear_in_silence_stops_at_once(self):
        log = []
        self.player._stream = FakeStream(log)
        self.player._last_output_frame = bytes(FRAME_SIZE)
        self.player.clear()
        self.player._stream_executor.shutdown(wait=True)
        self.assertEqual(log, ["stop"])


# ---------------------------------------------------------------------------
# T10: the visualiser roles on aiosendspin 10 / sendspin-cli 9 (Sendspin 1.0)
# ---------------------------------------------------------------------------
#
# The hello's visualizer support object carries only buffer_capacity; types,
# rate_max and spectrum are the client/state visualizer object, which the
# client class takes as visualizer_state and which it insists on (it raises
# when the stream configuration is put in the support object). The role is
# "visualizer@v1". Read from aiosendspin/client/client.py (the constructor)
# and aiosendspin/models/visualizer.py of 10.2.2.

def parse(root, rel):
    return ast.parse((root / rel).read_text(encoding="utf-8"))


def find_function(tree, name):
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            return node
    raise AssertionError("no function %s" % name)


def find_class(tree, name):
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name == name:
            return node
    raise AssertionError("no class %s" % name)


def exec_nodes(nodes, namespace, filename):
    module = ast.fix_missing_locations(ast.Module(body=nodes, type_ignores=[]))
    # dataclasses (3.14) looks the class's module up in sys.modules, so the
    # namespace runs as a real, temporary module of that name.
    name = namespace.get("__name__")
    shell = types.ModuleType(name or "lifted")
    shell.__dict__.update(namespace)
    previous = sys.modules.get(shell.__name__)
    sys.modules[shell.__name__] = shell
    try:
        exec(compile(module, filename, "exec", flags=__future__.annotations.compiler_flag,
                     dont_inherit=True), shell.__dict__)
    finally:
        if previous is None:
            sys.modules.pop(shell.__name__, None)
        else:
            sys.modules[shell.__name__] = previous
    namespace.update(shell.__dict__)
    return namespace


def lifted_enum(root, rel, name):
    """One Enum class of a module lifted by AST (the module itself needs
    mashumaro, which the PC test does not assume)."""
    import enum
    ns = exec_nodes([find_class(parse(root, rel), name)],
                    {"Enum": enum.Enum, "__name__": "lifted_" + name}, rel)
    return ns[name]


def load_viz(root):
    """biscuit_sendspin_viz from the tree, under a test name, writing to a temp dir."""
    spec = importlib.util.spec_from_file_location("biscuit_viz_under_test",
                                                  str(root / "biscuit_sendspin_viz.py"))
    module = importlib.util.module_from_spec(spec)
    keep, sys.dont_write_bytecode = sys.dont_write_bytecode, True     # no __pycache__ in the tree
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = keep
    run = mkdtemp("viz-run-")
    module.RUN_DIR = str(run)
    module.LIVE = str(run / "live")
    module._CONF_FILES = ()
    return module


class T10VisualizerRoles(unittest.TestCase):
    def setUp(self):
        self.root = patched_tree().root

    def create_client_call(self):
        func = find_function(parse(self.root, "sendspin/daemon/daemon.py"), "_create_client")
        for node in ast.walk(func):
            if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "SendspinClient":
                return func, node
        raise AssertionError("no SendspinClient(...) in _create_client")

    def test_a_roles_and_names(self):
        roles = lifted_enum(self.root, "aiosendspin/models/types.py", "Roles")
        self.assertEqual(roles.VISUALIZER.value, "visualizer@v1")
        self.assertEqual(roles.COLOR.value, "color@v1")
        func, _ = self.create_client_call()
        text = ast.unparse(func)
        for role in ("PLAYER", "COLOR", "VISUALIZER", "METADATA", "CONTROLLER"):
            self.assertIn("Roles.%s" % role, text)
        self.assertNotIn("_draft_r1", text, "the deprecated draft role is not declared")

    def test_b_arguments_exist_and_hello_carries_only_the_buffer(self):
        _, call = self.create_client_call()
        init = find_function(find_class(parse(self.root, "aiosendspin/client/client.py"),
                                        "SendspinClient"), "__init__")
        params = {a.arg for a in init.args.args + init.args.kwonlyargs}
        kwargs = {kw.arg: kw.value for kw in call.keywords}
        self.assertEqual(sorted(set(kwargs) - params), [],
                         "every keyword is a parameter of SendspinClient")
        for name in ("visualizer_support", "visualizer_state", "roles", "identity", "pairing_store"):
            self.assertIn(name, kwargs)
        support = kwargs["visualizer_support"]
        self.assertEqual(getattr(support.func, "id", ""), "ClientHelloVisualizerSupport")
        self.assertEqual([kw.arg for kw in support.keywords], ["buffer_capacity"],
                         "types, rate_max and spectrum are not in the hello (the client class raises)")

    def test_c_state_object_asks_for_the_five_types_and_twelve_bins(self):
        _, call = self.create_client_call()
        state = {kw.arg: kw.value for kw in call.keywords}["visualizer_state"]
        self.assertEqual(getattr(state.func, "id", ""), "VisualizerStatePayload")
        fields = {kw.arg: kw.value for kw in state.keywords}
        requested = ast.literal_eval(fields["types"])
        self.assertEqual(sorted(requested), sorted(["loudness", "spectrum", "beat", "peak", "f_peak"]))
        self.assertNotIn("pitch", requested)
        self.assertEqual(ast.literal_eval(fields["rate_max"]), 30)
        spectrum = {kw.arg: ast.literal_eval(kw.value) for kw in fields["spectrum"].keywords}
        self.assertEqual(spectrum, {"n_disp_bins": 12, "scale": "mel", "f_min": 20, "f_max": 20000})
        # The server takes those: every type is in the model's Literal.
        model = (self.root / "aiosendspin/models/visualizer.py").read_text(encoding="utf-8")
        self.assertIn('SupportedVisualizerType = Literal["loudness", "f_peak", "spectrum", "beat", "peak", "pitch"]',
                      model)

    def test_d_client_class_refuses_stream_config_in_the_hello(self):
        # Why the object above is split: the constructor of 10.2.2 says so.
        text = (self.root / "aiosendspin/client/client.py").read_text(encoding="utf-8")
        self.assertIn("visualizer types, rate_max and spectrum belong in visualizer_state", text)
        self.assertIn("visualizer_state is required when VISUALIZER role is specified", text)

    def test_e_attached_in_both_modes_right_after_the_client_is_made(self):
        tree = parse(self.root, "sendspin/daemon/daemon.py")
        for name in ("_run_client_initiated", "_run_server_initiated"):
            lines = [ast.unparse(stmt) for stmt in find_function(tree, name).body]
            made = [i for i, line in enumerate(lines) if line == "client = self._create_client()"]
            self.assertEqual(len(made), 1, name)
            self.assertEqual(lines[made[0] + 1], "biscuit_sendspin_viz.attach(client)", name)
        text = ast.unparse(tree)
        self.assertEqual(text.count("biscuit_sendspin_viz.attach("), 2, "once per mode, nowhere else")
        self.assertEqual(text.count("self._create_client()"), 2,
                         "the daemon makes its client in two places only")

    def test_f_attach_survives_the_client_api_of_10_2_2(self):
        """attach() against a client that has exactly the add_*_listener
        methods of SendspinClient 10.2.2. It has no server-hello listener:
        before the guard in attach() the AttributeError stopped the
        registrations after it (metadata, stream start, end and clear)."""
        cls = find_class(parse(self.root, "aiosendspin/client/client.py"), "SendspinClient")
        names = [n.name for n in cls.body if isinstance(n, ast.FunctionDef)
                 and n.name.startswith("add_") and n.name.endswith("_listener")]
        self.assertIn("add_visualizer_listener", names)
        self.assertNotIn("add_server_hello_listener", names)
        calls = []

        class FakeClient:
            pass

        for name in names:
            setattr(FakeClient, name, lambda self, cb, _n=name: calls.append(_n))
        viz = load_viz(self.root)
        client = FakeClient()
        viz.attach(client)
        for name in ("add_visualizer_listener", "add_color_listener", "add_metadata_listener",
                     "add_stream_start_listener", "add_stream_end_listener",
                     "add_stream_clear_listener"):
            self.assertIn(name, calls)
        self.assertIs(viz._S.client, client)


# ---------------------------------------------------------------------------
# T11: the visualizer data layout, from aiosendspin 10.2.2's own encoder
# ---------------------------------------------------------------------------
#
# Every binary message is [type:1][timestamp_us:8, big endian, signed][data]:
#   aiosendspin/server/roles/visualizer/packing.py, pack_visualizer_frame:
#       return bytes((msg_type.value,)) + struct.pack(">q", timestamp_us) + payload
# and the data, per aiosendspin/server/roles/visualizer/v1.py (_emit_frame
# and the beat loop), which test_a asserts is still written that way:
#   loudness (16)  struct.pack(">H", loudness)                one u16
#   beat     (17)  bytes((flags,)), flags bit 0 = downbeat    one byte
#   f_peak   (18)  struct.pack(">HH", freq, amp)              u16 u16
#   spectrum (19)  frame.spectrum.astype(">u2").tobytes()     n_disp_bins u16
#   peak     (20)  bytes((strength,))                         one byte
# packing.py and the enum are lifted by AST (importing aiosendspin needs
# mashumaro and more); the client's own parser,
# SendspinConnection._parse_visualization_frame of client/connection.py, is
# lifted the same way, so the frames below take the path a frame takes on
# the device: server packing -> client parser -> VisualizerFrame ->
# biscuit_sendspin_viz.

def lift_visualizer_wire(root):
    import dataclasses
    import struct as struct_module
    kinds = lifted_enum(root, "aiosendspin/models/types.py", "BinaryMessageType")

    packing = parse(root, "aiosendspin/server/roles/visualizer/packing.py")
    body = [n for n in packing.body
            if not (isinstance(n, ast.ImportFrom) and (n.module or "").startswith("aiosendspin"))]
    ns = exec_nodes(body, {"BinaryMessageType": kinds, "__name__": "lifted_packing"}, "packing.py")

    frame_ns = exec_nodes([find_class(parse(root, "aiosendspin/models/visualizer.py"), "VisualizerFrame")],
                          {"dataclass": dataclasses.dataclass, "__name__": "lifted_frame"}, "visualizer.py")

    conn = find_class(parse(root, "aiosendspin/client/connection.py"), "SendspinConnection")
    members = [n for n in conn.body if isinstance(n, ast.FunctionDef)
               and n.name == "_parse_visualization_frame"]
    shell = ast.ClassDef(name="Parser", bases=[], keywords=[], body=members, decorator_list=[],
                         **({"type_params": []} if "type_params" in ast.ClassDef._fields else {}))
    parser_ns = exec_nodes([shell], {"struct": struct_module, "BinaryMessageType": kinds,
                                     "VisualizerFrame": frame_ns["VisualizerFrame"],
                                     "StreamStartVisualizer": object,
                                     "__name__": "lifted_parser"}, "connection.py")
    beat = find_function(conn, "_handle_visualization_beat")
    return (kinds, ns["pack_visualizer_frame"], ns["FLAG_DOWNBEAT"], frame_ns["VisualizerFrame"],
            parser_ns["Parser"]._parse_visualization_frame, beat)


class T11VisualizerData(unittest.TestCase):
    def setUp(self):
        self.root = patched_tree().root
        (self.kinds, self.pack, self.downbeat, self.frame_cls,
         self.parse_frame, self.beat_fn) = lift_visualizer_wire(self.root)
        self.config = types.SimpleNamespace(spectrum=types.SimpleNamespace(n_disp_bins=12))

    def test_a_the_source_still_writes_the_layout_this_test_builds(self):
        v1 = (self.root / "aiosendspin/server/roles/visualizer/v1.py").read_text(encoding="utf-8")
        for line in ('struct.pack(">H", int(np.clip(frame.loudness, 0, 65535)))',
                     'struct.pack(">HH", freq, amp)',
                     'frame.spectrum.astype(">u2", copy=False).tobytes()',
                     'bytes((int(np.clip(frame.peak, 0, 255)),))',
                     "BinaryMessageType.VISUALIZATION_BEAT, beat.timestamp_us, bytes((flags,))"):
            self.assertIn(line, v1)
        packing = (self.root / "aiosendspin/server/roles/visualizer/packing.py").read_text(encoding="utf-8")
        self.assertIn('bytes((msg_type.value,)) + struct.pack(">q", timestamp_us) + payload', packing)
        self.assertEqual([self.kinds.VISUALIZATION_LOUDNESS.value, self.kinds.VISUALIZATION_BEAT.value,
                          self.kinds.VISUALIZATION_F_PEAK.value, self.kinds.VISUALIZATION_SPECTRUM.value,
                          self.kinds.VISUALIZATION_PEAK.value], [16, 17, 18, 19, 20])

    def test_b_header(self):
        message = self.pack(self.kinds.VISUALIZATION_LOUDNESS, 1_234_567_890_123, b"\x01\x02")
        self.assertEqual(message[0], 16)
        self.assertEqual(int.from_bytes(message[1:9], "big", signed=True), 1_234_567_890_123)
        self.assertEqual(message[9:], b"\x01\x02")

    def test_c_each_type_through_the_clients_parser(self):
        import struct
        ts = 5_000_000
        cases = [
            (self.kinds.VISUALIZATION_LOUDNESS, struct.pack(">H", 40000), "loudness", 40000),
            (self.kinds.VISUALIZATION_F_PEAK, struct.pack(">HH", 440, 9000), "f_peak_freq", 440),
            (self.kinds.VISUALIZATION_F_PEAK, struct.pack(">HH", 440, 9000), "f_peak_amp", 9000),
            (self.kinds.VISUALIZATION_SPECTRUM, b"".join(struct.pack(">H", 1000 * i) for i in range(12)),
             "spectrum", [1000 * i for i in range(12)]),
            (self.kinds.VISUALIZATION_PEAK, bytes((200,)), "peak_strength", 200),
        ]
        for kind, data, field, expected in cases:
            message = self.pack(kind, ts, data)
            frame = self.parse_frame(kind, message[1:], self.config)
            self.assertIsNotNone(frame, kind)
            self.assertEqual(frame.timestamp_us, ts)
            self.assertEqual(getattr(frame, field), expected, (kind, field))
        # A spectrum that is not n_disp_bins words is dropped, not misread.
        short = self.pack(self.kinds.VISUALIZATION_SPECTRUM, ts, bytes(22))
        self.assertIsNone(self.parse_frame(self.kinds.VISUALIZATION_SPECTRUM, short[1:], self.config))

    def test_d_pitch_is_not_parsed_any_more(self):
        client = (self.root / "aiosendspin/client/connection.py").read_text(encoding="utf-8")
        block = client[client.index("_VISUALIZATION_BINARY_TYPES"):][:400]
        self.assertNotIn("VISUALIZATION_PITCH", block)
        message = self.pack(self.kinds.VISUALIZATION_PITCH, 1, b"\x01\x02\x03")
        self.assertIsNone(self.parse_frame(self.kinds.VISUALIZATION_PITCH, message[1:], self.config))

    def test_e_beat_message_is_nine_bytes_after_the_type(self):
        import struct
        text = ast.unparse(self.beat_fn)
        self.assertIn("len(payload) != 9", text)
        self.assertEqual(self.downbeat, 1)
        self.assertIn("payload[8] & 1", text)
        for flags, expected in ((0, False), (self.downbeat, True)):
            message = self.pack(self.kinds.VISUALIZATION_BEAT, 777, bytes((flags,)))
            self.assertEqual(len(message) - 1, 9)
            self.assertEqual(struct.unpack_from(">q", message, 1)[0], 777)
            self.assertEqual(bool(message[9] & self.downbeat), expected)

    def test_f_frames_reach_the_ring(self):
        """The same frames, handed to on_frames as the client would, change
        the 12 RGB triples the ring reads."""
        import struct
        viz = load_viz(self.root)
        ts = 1

        def parsed(kind, data):
            return self.parse_frame(kind, self.pack(kind, ts, data)[1:], self.config)

        def spectrum_frame(hot):
            bins = [60000 if i == hot else 2000 for i in range(12)]
            return parsed(self.kinds.VISUALIZATION_SPECTRUM, b"".join(struct.pack(">H", b) for b in bins))

        def lit():
            data = Path(viz.LIVE).read_bytes()
            self.assertEqual(len(data), 36, "12 segments of R, G, B")
            return [sum(data[3 * i:3 * i + 3]) for i in range(12)]

        for _ in range(8):      # a flat spectrum: the ring is at rest
            viz.on_frames([spectrum_frame(-1)])
        rest = lit()
        for _ in range(12):     # then one band, number 5, jumps
            viz.on_frames([spectrum_frame(5)])
        hot = lit()
        rise = [hot[i] - rest[i] for i in range(12)]
        self.assertGreater(rise[5], 100, (rest, hot))
        self.assertLess(max(rise[i] for i in range(12) if i != 5), 0, "the quiet bands fall: (%s, %s)" % (rest, hot))

        viz.on_frames([parsed(self.kinds.VISUALIZATION_LOUDNESS, struct.pack(">H", 12345))])
        self.assertEqual(viz._S.loud, 12345.0)
        viz.on_frames([parsed(self.kinds.VISUALIZATION_F_PEAK, struct.pack(">HH", 440, 9000))])
        self.assertEqual(viz._S.fpeak, 440.0)
        viz.on_frames([parsed(self.kinds.VISUALIZATION_PEAK, bytes((200,)))])
        self.assertGreaterEqual(viz._S.punch, 200 / 255.0 * 0.5)
        before = viz._S.beats
        viz.on_frames([self.frame_cls(timestamp_us=ts, is_downbeat=False)])
        viz.on_frames([self.frame_cls(timestamp_us=ts, is_downbeat=True)])
        self.assertEqual(viz._S.beats, before + 2)
        self.assertEqual(viz._S.downbeats, 1)
        self.assertTrue(viz._S.seen_beat)


# ---------------------------------------------------------------------------
# T12: what the media commands diff added is upstream now
# ---------------------------------------------------------------------------

class T12MediaCommandsUpstream(unittest.TestCase):
    def test_a_enum_and_field_are_in_the_tree_without_a_diff(self):
        tree = build_tree()
        commands = lifted_enum(tree.root, "aiosendspin/models/types.py", "MediaCommand")
        self.assertEqual((commands.SEEK.value, commands.SEEK_RELATIVE.value), ("seek", "seek_relative"))
        controller = (tree.root / "aiosendspin/models/controller.py").read_text(encoding="utf-8")
        self.assertIn("seek_max_ms: int | None = None", controller)
        self.assertFalse((BASE / "sendspin-media-commands.diff").exists())
        self.assertNotIn("sendspin-media-commands.diff", source_entries(tree.apkbuild))
        self.assertNotIn("sendspin-media-commands.diff", tree.order)


class T13RecipePins(unittest.TestCase):
    """The recipe, the pins and the loopback test agree on what the bundle holds
    (text only: nothing is built). The patches above are written for the sendspin
    commit and the aiosendspin release named here, and for nothing else."""

    @staticmethod
    def pins():
        pins = {}
        for line in (DEV / "sendspin-venv-requirements.txt").read_text(encoding="utf-8").splitlines():
            if line and not line.startswith("#"):
                name, _, version = line.partition("==")
                pins[name.strip().lower()] = version.strip()
        return pins

    def test_a_the_player_release_the_diffs_are_written_for(self):
        pins = self.pins()
        self.assertEqual(pins["aiosendspin"], "10.2.2")
        self.assertEqual(pins["aiosendspin-mpris"], "2.1.1")
        recipe = (DEV / "build-sendspin-venv.sh").read_text(encoding="utf-8")
        self.assertIn("SENDSPIN_COMMIT=b4ea1942aac0716ad27a14693fa20d279fce3464", recipe)
        loopback = (HERE / "loopback_chroot.py").read_text(encoding="utf-8")
        self.assertIn('EXPECTED_AIOSENDSPIN = "10.2.2"', loopback)

    def test_b_av_is_one_version_built_against_ffmpeg_9(self):
        pins = self.pins()
        recipe = (DEV / "build-sendspin-venv.sh").read_text(encoding="utf-8")
        self.assertEqual(pins["av"], "19.1.0")
        self.assertIn('pip install --no-binary av "av==%s"' % pins["av"], recipe)
        loopback = (HERE / "loopback_chroot.py").read_text(encoding="utf-8")
        self.assertIn('EXPECTED_AV = "%s"' % pins["av"], loopback)
        self.assertIn("EXPECTED_LIBAVCODEC_MAJOR = 63", loopback)
        # The package, not ffmpeg8-dev: av 19 supports FFmpeg 9.x, av 18 FFmpeg 8.x only.
        apk_line = [l for l in recipe.splitlines() if l.startswith("\tpy3-typing-extensions build-base")]
        self.assertEqual(len(apk_line), 1)
        self.assertIn(" ffmpeg-dev ", apk_line[0])
        self.assertNotIn("ffmpeg8", apk_line[0])
        self.assertIn("v[0] == 63", recipe)

    def test_c_every_pin_is_exact_and_the_two_bound_ones_are_held(self):
        pins = self.pins()
        self.assertEqual(len(pins), 25)
        for name, version in pins.items():
            self.assertRegex(version, r"^[0-9]+(\.[0-9]+)*$", name)
        # The player's own bounds (~=10.2.2, ~=2.1.1) hold these two.
        self.assertTrue(pins["aiosendspin"].startswith("10.2."))
        self.assertTrue(pins["aiosendspin-mpris"].startswith("2.1."))
        # Since Alpine's aiohttp 3.14.5 (multidict<8) the system's multidict serves:
        # a copy in the venv would only shadow it.
        self.assertNotIn("multidict", pins)
        # The wheel bundles its own FFmpeg with x264 and x265: av is built from source only.
        self.assertIn("--no-binary av", (DEV / "build-sendspin-venv.sh").read_text(encoding="utf-8"))


if __name__ == "__main__":
    print("sendspin diffs from %s" % BASE)
    unittest.main()
