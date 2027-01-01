#!/usr/bin/env python3
"""Host test of the speaker Level's store: biscuit_eq.py's save, derive and
reset cases, the Home Assistant side in biscuit-va-leds.py, and the lines
around it (the reset list, the init script, the jack's UCM routes).

    python3 -I -B tools/tests/test_level_store.py -v

Standard library only; runs on Linux, WSL and Windows with Python 3.10 or newer.
No device, no root, no network. biscuit_eq.py is loaded by path with importlib
(a fresh copy for every test) and its paths (LEVEL_STATE, LEVEL_CONF, the DSP
FIFO and the EQ files) point into a temporary directory, so nothing outside it
is read or written. The agent cases import biscuit-va-leds.py the way
test_va_ducking.py does and are skipped, with the reason, if that fails.

The value lives in /opt/persist/level_db and /etc/biscuit/level.conf is derived
from it by "biscuit_eq.py --apply", which biscuit-dsp.initd runs before every
start. With nothing stored the derived file is deleted, so a reset leaves no
hidden attenuation. The reset itself (biscuit-persist) removes the stored value
at the next boot; the case below stands in for it by removing that file.

EQ_FILE=<path> runs the cases against another copy of biscuit_eq.py (for
example the one at the cut point, to see which cases fail there). Temporary
files go under BISCUIT_TEST_TMP when it is set.
"""

import importlib.util
import math
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
DEVICE = REPO / "device" / "testing" / "device-amazon-biscuit"
EQ_FILE = Path(os.environ.get("EQ_FILE") or DEVICE / "biscuit_eq.py")


def load_eq():
    spec = importlib.util.spec_from_file_location("biscuit_eq_under_test", EQ_FILE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Tree:
    """A temporary tree and the paths of one biscuit_eq copy moved into it."""

    def __init__(self, test, mod):
        self.root = Path(tempfile.mkdtemp(prefix="level-", dir=os.environ.get("BISCUIT_TEST_TMP")))
        test.addCleanup(shutil.rmtree, self.root, True)
        self.mod = mod
        self.persist = self.root / "persist"
        self.etc = self.root / "etc"
        self.persist.mkdir()
        self.etc.mkdir()
        self.state = self.persist / "level_db"
        self.conf = self.etc / "level.conf"
        mod.LEVEL_STATE = str(self.state)
        mod.LEVEL_CONF = str(self.conf)
        mod.EQ_STATE = str(self.persist / "eq.json")
        mod.EQ_USER_CONF = str(self.etc / "user-eq.conf")
        mod.EQ_OVERRIDE_FIR = str(self.etc / "eq" / "speaker.fir")
        mod.FACTORY_CURVE = str(self.persist / "EQ_50.cfg")
        mod.DSP_FIFO_PATH = str(self.root / "no-such-fifo")
        # no FIFO to write to here (and os.O_NONBLOCK does not exist on Windows)
        self.reloads = []
        mod.reload_dsp = lambda: self.reloads.append(1)

    def apply(self):
        out = mock.Mock()
        with mock.patch.object(self.mod.sys, "stdout", out), \
                mock.patch.object(self.mod.sys, "stderr", mock.Mock()):
            return self.mod.main(["biscuit_eq.py", "--apply"])


class LevelStoreTests(unittest.TestCase):
    def setUp(self):
        self.mod = load_eq()
        self.t = Tree(self, self.mod)

    def test_set_stores_one_number_and_derives_the_dsp_file(self):
        self.mod.save_level_db(-6)
        self.assertEqual(self.t.state.read_text(), "-6.0\n")
        text = self.t.conf.read_text()
        self.assertIn("level_db = -6.0\n", text)
        self.assertTrue(text.startswith("#"))
        self.assertEqual(self.mod.load_level_db(), -6.0)
        self.assertEqual(sorted(p.name for p in self.t.persist.iterdir()), ["level_db"])
        self.assertEqual(sorted(p.name for p in self.t.etc.iterdir()), ["level.conf"])

    def test_values_outside_the_control_are_clamped(self):
        self.mod.save_level_db(-45)
        self.assertEqual(self.mod.load_level_db(), -30.0)
        self.mod.save_level_db(3.5)
        self.assertEqual(self.mod.load_level_db(), 0.0)
        self.assertIn("level_db = 0.0\n", self.t.conf.read_text())

    def test_a_value_that_is_not_finite_is_refused_and_nothing_changes(self):
        self.mod.save_level_db(-10)
        for bad in (float("nan"), float("inf"), float("-inf")):
            with self.assertRaises(ValueError):
                self.mod.save_level_db(bad)
        self.assertEqual(self.t.state.read_text(), "-10.0\n")
        self.assertIn("level_db = -10.0\n", self.t.conf.read_text())

    def test_apply_derives_the_file_from_the_store_and_a_second_run_changes_nothing(self):
        self.t.state.write_text("-12.5\n")
        self.assertEqual(self.t.apply(), 0)
        self.assertIn("level_db = -12.5\n", self.t.conf.read_text())
        before = self.t.conf.stat().st_mtime_ns
        self.assertFalse(self.mod.apply_level())
        self.assertEqual(self.t.apply(), 0)
        self.assertEqual(self.t.conf.stat().st_mtime_ns, before)

    def test_apply_with_the_store_absent_deletes_the_derived_file(self):
        self.t.conf.write_text("# stale\nlevel_db = -20.0\n")
        self.assertEqual(self.t.apply(), 0)
        self.assertFalse(self.t.conf.exists())

    def test_apply_with_nothing_at_all_is_quiet_and_succeeds(self):
        self.assertEqual(self.t.apply(), 0)
        self.assertFalse(self.t.conf.exists())
        self.assertFalse(self.mod.apply_level())

    def test_reset_removes_both_files(self):
        self.mod.save_level_db(-8)
        self.assertTrue(self.t.state.exists() and self.t.conf.exists())
        self.t.state.unlink()                  # what the settings reset does
        self.assertEqual(self.t.apply(), 0)    # biscuit-dsp.initd start_pre
        self.assertFalse(self.t.state.exists())
        self.assertFalse(self.t.conf.exists())
        self.assertEqual(self.mod.load_level_db(), 0.0)

    def test_an_unusable_store_counts_as_absent(self):
        for junk in ("", "abc\n", "nan\n", "inf\n", "-\n", "1 2\n"):
            self.t.state.write_text(junk)
            self.t.conf.write_text("level_db = -20.0\n")
            self.assertEqual(self.t.apply(), 0, junk)
            self.assertFalse(self.t.conf.exists(), junk)
            self.assertEqual(self.mod.load_level_db(), 0.0, junk)

    def test_a_store_that_is_not_text_counts_as_unusable(self):
        # 0xff is not UTF-8 and 0x81 is not in cp1252: undecodable either way
        self.t.state.write_bytes(b"\xff\xfe\x81\x8d-6")
        self.t.conf.write_text("level_db = -20.0\n")
        self.assertEqual(self.mod.load_level_db(), 0.0)
        self.assertEqual(self.t.apply(), 0)
        self.assertFalse(self.t.conf.exists())

    def test_a_store_outside_the_range_is_clamped_when_derived(self):
        self.t.state.write_text("-99\n")
        self.assertEqual(self.t.apply(), 0)
        self.assertIn("level_db = -30.0\n", self.t.conf.read_text())

    def test_the_eq_files_still_follow_their_store(self):
        # --apply does both jobs; a Level does not disturb the EQ and back.
        Path(self.mod.EQ_STATE).write_text('{"mode": "Off"}')
        self.t.state.write_text("-3\n")
        self.assertEqual(self.t.apply(), 0)
        self.assertEqual(Path(self.mod.EQ_OVERRIDE_FIR).read_text(), self.mod.UNITY_FIR)
        self.assertIn("level_db = -3.0\n", self.t.conf.read_text())

    def test_a_failure_to_write_the_level_does_not_stop_the_eq(self):
        Path(self.mod.EQ_STATE).write_text('{"mode": "Off"}')
        self.t.state.write_text("-3\n")
        with mock.patch.object(self.mod, "apply_level", side_effect=OSError("disk full")):
            self.assertEqual(self.t.apply(), 1)
        self.assertEqual(Path(self.mod.EQ_OVERRIDE_FIR).read_text(), self.mod.UNITY_FIR)

    def test_the_derivation_makes_no_network_call_and_does_not_wait(self):
        src = EQ_FILE.read_text()
        for word in ("socket", "urllib", "http", "sleep(", "subprocess", "select"):
            self.assertNotIn(word, src, word)


class AgentTests(unittest.TestCase):
    """The Home Assistant side: the Level control and its command."""

    def setUp(self):
        try:
            sys.path.insert(0, str(HERE))
            try:
                import test_va_ducking
            finally:
                sys.path.remove(str(HERE))
            self.mod = test_va_ducking.agent()
        except unittest.SkipTest:
            raise
        except Exception as err:  # noqa: BLE001 - the skip reason
            raise unittest.SkipTest("cannot import the agent here: %r" % err)
        self.t = Tree(self, self.mod.eq_store)

    def number(self, regs, object_id):
        for r in regs:
            if r["command"] == "register_number" and r["data"]["object_id"] == object_id:
                return r["data"]
        return None

    def registrations(self):
        return self.mod.build_registrations()

    def test_the_level_control_is_offered_from_zero_to_minus_thirty(self):
        d = self.number(self.registrations(), "level_db")
        self.assertIsNotNone(d)
        self.assertEqual((d["min_value"], d["max_value"]), (-30.0, 0.0))
        self.assertEqual(d["initial_value"], 0.0)
        self.assertEqual(d["step"], 0.5)

    def test_a_store_that_is_not_text_does_not_stop_the_registrations(self):
        self.t.state.write_bytes(b"\xff\xfe\x81\x8d-6")
        d = self.number(self.registrations(), "level_db")
        self.assertEqual(d["initial_value"], 0.0)

    def test_the_control_shows_the_stored_value(self):
        self.t.state.write_text("-7.5\n")
        d = self.number(self.registrations(), "level_db")
        self.assertEqual(d["initial_value"], -7.5)

    def event(self, value):
        r = self.mod.Ring.__new__(self.mod.Ring)
        r.refresh_map = lambda: None
        r.sync = mock.Mock()
        r.event("number_command", {"object_id": "level_db", "value": value})

    def test_a_command_stores_the_value_and_derives_the_file(self):
        self.event(-10)
        self.assertEqual(self.t.state.read_text(), "-10.0\n")
        self.assertIn("level_db = -10.0\n", self.t.conf.read_text())

    def test_a_command_outside_the_range_or_not_a_number_is_clamped_or_ignored(self):
        self.event(-50)
        self.assertEqual(self.t.state.read_text(), "-30.0\n")
        self.event("loud")
        self.event(float("nan"))
        self.assertEqual(self.t.state.read_text(), "-30.0\n")

    def test_a_failed_save_is_logged_and_does_not_raise(self):
        with mock.patch.object(self.mod.eq_store, "save_level_db",
                               side_effect=OSError("read-only")):
            self.event(-4)
        self.assertFalse(self.t.state.exists())


class LinesAroundTests(unittest.TestCase):
    def test_the_settings_reset_lists_the_store_after_the_volume_line(self):
        rows = []
        for line in (DEVICE / "biscuit-reset.conf").read_text().splitlines():
            if line.strip() and not line.startswith("#"):
                parts = line.split(None, 2)
                rows.append((parts[0], parts[1]))
        self.assertIn(("settings", "level_db"), rows)
        self.assertEqual(rows.index(("settings", "level_db")),
                         rows.index(("settings", "volume")) + 1)
        self.assertEqual(rows.count(("settings", "level_db")), 1)

    def test_the_init_script_bounds_the_apply_and_keeps_it_non_fatal(self):
        text = (DEVICE / "biscuit-dsp.initd").read_text()
        self.assertIn("timeout 20 python3 /usr/bin/biscuit_eq.py --apply || ", text)
        self.assertNotIn("\n\t\tpython3 /usr/bin/biscuit_eq.py", text)

    def test_the_dsp_starts_after_the_store_is_mounted_and_reset(self):
        text = (DEVICE / "biscuit-dsp.initd").read_text()
        body = text[text.index("depend() {"):]
        body = body[:body.index("\n}")]
        words = [ln.split("#")[0].split() for ln in body.splitlines()[1:]]
        self.assertIn(["after", "biscuit-persist"], words)
        self.assertIn(["before", "bluealsa"], words)

    def test_the_headphones_device_sets_the_dl1_routes_first(self):
        text = (DEVICE / "ucm2" / "HiFi.conf").read_text()
        head = text[text.index('SectionDevice."Headphones"'):]
        seq = head[head.index("EnableSequence ["):]
        cset = [ln.strip() for ln in seq.splitlines() if ln.strip().startswith("cset")]
        self.assertEqual(cset[:4], [
            "cset \"name='I2S1_CH1 DL1_CH1' 1\"",
            "cset \"name='I2S1_CH2 DL1_CH2' 1\"",
            "cset \"name='I2S3_CH1 DL1_CH1' 1\"",
            "cset \"name='I2S3_CH2 DL1_CH2' 1\"",
        ])
        # the Speaker device sets the same four
        spk = text[text.index('SectionDevice."Speaker"'):]
        spk = spk[:spk.index('SectionDevice."Headphones"')]
        for route in cset[:4]:
            self.assertIn(route, spk)


if __name__ == "__main__":
    unittest.main()
