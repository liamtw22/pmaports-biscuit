#!/usr/bin/env python3
"""Host test of the volume path of biscuit-audio.py: a press changes the level
at once, and the level reaches /opt/persist/volume only after it has been still;
and of set_output(), which selects the UCM device for the jack and nothing else.

    wsl -e python3 -I -B tools/tests/test_audio_volume.py -v

The service file imports fcntl, so it runs on Linux and WSL; on Windows every
case is skipped with that reason. The file is loaded by path with importlib (a
fresh copy for every test). Its module-level paths and the things set_volume()
talks to (the DSP's FIFO, the ring, the volume tone, the published level) are
replaced; the mixer call is replaced by a spy that fails the test if it runs.
VOLUME_PERSIST points into a temporary directory and VOLUME_SAVE_DELAY_S is
0.05 s, so the cases take about a second.

AUDIO_FILE=<path> runs the cases against another copy of the file (for example
the one at the cut point, to see which cases fail there). Temporary files go
under BISCUIT_TEST_TMP when it is set. Standard library only.
"""

import importlib.util
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
DEVICE = REPO / "device" / "testing" / "device-amazon-biscuit"
AUDIO = Path(os.environ.get("AUDIO_FILE") or DEVICE / "biscuit-audio.py")
DELAY_S = 0.05


def load():
    try:
        import fcntl  # noqa: F401
    except ImportError:
        raise unittest.SkipTest("biscuit-audio.py needs fcntl: run it in WSL")
    spec = importlib.util.spec_from_file_location("biscuit_audio_under_test", AUDIO)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class VolumeSaveTests(unittest.TestCase):
    def setUp(self):
        self.mod = load()
        self.tmp = tempfile.mkdtemp(prefix="audio-", dir=os.environ.get("BISCUIT_TEST_TMP"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        m = self.mod
        self.persist = os.path.join(self.tmp, "volume")
        m.VOLUME_PERSIST = self.persist
        m.VOLUME_SAVE_DELAY_S = DELAY_S
        m.log = lambda msg: None
        self.dsp_levels = []
        m.dsp_volume = self.dsp_levels.append
        m.publish_volume = lambda level: None
        m.ring = lambda command: None
        m.volume_tone = lambda: None
        # the writes of the level, counted around the real function
        self.writes = []
        real = m.save_volume

        def spy(level):
            self.writes.append(level)
            real(level)
        m.save_volume = spy
        # nothing may start the mixer for a press
        self.run_spy = mock.patch.object(m.subprocess, "run")
        self.run_mock = self.run_spy.start()
        self.addCleanup(self.run_spy.stop)
        self.addCleanup(self.stop_timer)

    def stop_timer(self):
        t = getattr(self.mod, "_save_timer", None)
        if t is not None:
            t.cancel()

    def stored(self):
        try:
            return Path(self.persist).read_text()
        except FileNotFoundError:
            return None

    def test_ten_presses_write_the_store_once_with_the_last_level(self):
        for level in range(11, 21):
            self.mod.set_volume(level)
            time.sleep(0.01)
        # the DSP followed every press at once
        self.assertEqual(self.dsp_levels, list(range(11, 21)))
        time.sleep(DELAY_S * 6)
        print("writes of the store: %d" % len(self.writes))
        self.assertEqual(self.writes, [20])
        self.assertEqual(self.stored(), "20\n")
        self.assertFalse(os.path.exists(self.persist + ".tmp"))

    def test_a_press_does_not_run_the_mixer(self):
        self.mod.set_volume(12)
        self.mod.flush_volume()
        self.assertEqual(self.run_mock.call_count, 0)

    def test_flush_leaves_nothing_pending(self):
        self.mod.set_volume(7)
        self.assertEqual(self.writes, [])          # still waiting
        self.mod.flush_volume()
        self.assertEqual(self.writes, [7])
        self.assertEqual(self.stored(), "7\n")
        self.assertIsNone(self.mod._save_pending)
        time.sleep(DELAY_S * 5)
        self.assertEqual(self.writes, [7])         # the timer did not write again

    def test_flush_with_nothing_pending_writes_nothing(self):
        self.mod.flush_volume()
        self.assertEqual(self.writes, [])
        self.assertIsNone(self.stored())

    def test_a_press_after_a_flush_is_saved_again(self):
        self.mod.set_volume(3)
        self.mod.flush_volume()
        self.mod.set_volume(4)
        time.sleep(DELAY_S * 6)
        self.assertEqual(self.writes, [3, 4])
        self.assertEqual(self.stored(), "4\n")


class OutputTests(unittest.TestCase):
    """set_output() selects the UCM device and restores the volume; it does not
    touch the codec's MFP2 pin (the codec has no such control on this kernel, so
    the jack-unplug mute stays as in v1.0)."""

    def setUp(self):
        self.mod = load()
        m = self.mod
        self.logged = []
        m.log = self.logged.append
        self.published = []
        m._publish = lambda path, text: self.published.append(text)
        m.get_volume_reg = lambda: 40
        self.calls = []
        self.failing = set()

        def fake_run(cmd, **kw):
            self.calls.append(list(cmd))
            rc = 1 if cmd[0] in self.failing else 0
            return mock.Mock(returncode=rc, stderr=b"boom" if rc else b"")
        p = mock.patch.object(m.subprocess, "run", side_effect=fake_run)
        p.start()
        self.addCleanup(p.stop)

    def test_set_output_makes_no_mfp2_call(self):
        self.mod.set_output(True)
        self.mod.set_output(False)
        self.assertEqual([c for c in self.calls if any("MFP2" in a for a in c)], [])
        self.assertFalse(hasattr(self.mod, "set_amp_mute"))
        self.assertEqual(self.published, ["Headphones", "Speaker"])

    def test_the_device_is_selected_then_the_volume_restored(self):
        self.mod.set_output(False)
        self.assertEqual([c[0] for c in self.calls], ["alsaucm", "amixer"])
        self.assertIn("Speaker", self.calls[0])
        self.assertIn("name=" + self.mod.VOLUME_CONTROL, self.calls[1])

    def test_no_volume_write_when_the_device_could_not_be_selected(self):
        self.failing = {"alsaucm"}
        self.mod.set_output(True)
        self.assertEqual([c[0] for c in self.calls], ["alsaucm"])
        self.assertEqual(self.published, [])


class DocstringTests(unittest.TestCase):
    def test_dsp_wake_docstring_lines_are_under_100_characters(self):
        mod = load()
        lines = mod.dsp_wake.__doc__.splitlines()
        longest = max(len(x) for x in lines)
        print("longest dsp_wake docstring line: %d characters" % longest)
        self.assertLess(longest, 100)
        self.assertIn("idle_release_s", mod.dsp_wake.__doc__)


if __name__ == "__main__":
    unittest.main()
