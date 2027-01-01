#!/usr/bin/env python3
"""The Bluetooth proxy's Light cadence on the settings page (device-amazon-biscuit
biscuit-settings.py, BTPROXY_CADENCES, btproxy_state and set_btproxy; CS12).

Light scans 10 s every 80 s (10 s, then 70 s idle), inside Home Assistant's
90 s scanner watchdog. biscuit-btproxy.py loads a longer idle gap as 70 s, so
an old btproxy.env with Light's former 110 s still reads as Light here, and a
save writes it as the proxy loads it.

The page is imported with importlib from its source file, so its __main__
block does not run; the device modules it imports are stand-ins (as in
test_settings_lock.py). Temporary files go to BISCUIT_TEST_TMP when it is set.
Standard library only. Run from the repository root:

    python3 -I -B tools/tests/test_settings_cadence.py -v

(Run as a script: with -I, "-m unittest PATH" cannot import the file.)
"""

import importlib.machinery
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
SETTINGS = REPO / "device" / "testing" / "device-amazon-biscuit" / "biscuit-settings.py"
DEVICE_MODULES = ("biscuit_ring_config", "biscuit_services", "biscuit_system",
                  "biscuit_eq")
_MOD = {}


class _StubLoader(importlib.machinery.SourceFileLoader):
    """Stands in for the device's own modules under /usr/bin."""

    def create_module(self, spec):
        return mock.MagicMock(name=spec.name)

    def exec_module(self, module):
        pass


def settings():
    """The module under test, imported once."""
    if "mod" in _MOD:
        return _MOD["mod"]
    real_spec = importlib.util.spec_from_file_location

    def spec_for(name, location=None, *args, **kwargs):
        if str(location).startswith("/usr/"):
            return importlib.machinery.ModuleSpec(
                name, _StubLoader(name, str(location)), origin=str(location))
        return real_spec(name, location, *args, **kwargs)

    stubs = {name: mock.MagicMock(name=name) for name in DEVICE_MODULES}
    env = {"BISCUIT_SETTINGS_PORT": "8099"}
    with mock.patch.dict(sys.modules, stubs), \
            mock.patch.dict(os.environ, env), \
            mock.patch.object(importlib.util, "spec_from_file_location", spec_for):
        spec = real_spec("biscuit_settings_cadence", SETTINGS)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    _MOD["mod"] = mod
    return mod


def tmpdir(test):
    path = tempfile.mkdtemp(prefix="settings-cadence-", dir=os.environ.get("BISCUIT_TEST_TMP"))
    test.addCleanup(shutil.rmtree, path, True)
    return path


class Cadence(unittest.TestCase):
    def setUp(self):
        self.s = settings()
        d = tmpdir(self)
        self.conf = os.path.join(d, "btproxy.env")
        self.run = os.path.join(d, "state")
        for name, value in (("BTPROXY_CONF", self.conf), ("BTPROXY_STATE", self.run)):
            p = mock.patch.object(self.s, name, value)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(self.s.subprocess, "run")
        self.rc = p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(self.s._LOGGER, "warning")
        self.warned = p.start()
        self.addCleanup(p.stop)

    def write(self, path, text):
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)

    def env(self):
        with open(self.conf, encoding="utf-8") as f:
            return dict(line.strip().split("=", 1) for line in f if "=" in line)

    def test_light_is_10_s_every_80_s(self):
        light = [c for c in self.s.BTPROXY_CADENCES if c[0] == "light"]
        self.assertEqual(len(light), 1)
        key, label, scan, idle = light[0]
        self.assertEqual((scan, idle), (10, 70))
        self.assertIn("every 80 s", label)
        self.assertEqual(self.s.BTPROXY_MAX_IDLE_SECS, 70)
        for key, _label, _scan, idle in self.s.BTPROXY_CADENCES:
            self.assertLessEqual(idle, self.s.BTPROXY_MAX_IDLE_SECS, key)

    def test_offered_labels(self):
        st = self.s.btproxy_state()
        self.assertEqual([c["value"] for c in st["cadences"]], ["light", "balanced", "responsive"])
        self.assertEqual(st["cadences"][0]["label"], "Light (every 80 s)")

    def test_old_env_with_110_reads_as_light(self):
        """Not running (no run state): the file's 110 s is what the proxy
        loads as 70 s."""
        self.write(self.conf, "BTPROXY_ENABLED=1\nBTPROXY_SCAN_SECS=10\nBTPROXY_IDLE_SECS=110\n")
        st = self.s.btproxy_state()
        self.assertEqual(st["cadence"], "light")
        self.assertEqual(st["idle_secs"], 70)

    def test_running_proxy_with_70_reads_as_light(self):
        self.write(self.conf, "BTPROXY_SCAN_SECS=10\nBTPROXY_IDLE_SECS=110\n")
        self.write(self.run, "enabled=1\nscan_secs=10\nidle_secs=70\n")
        self.assertEqual(self.s.btproxy_state()["cadence"], "light")

    def test_other_cadences_unchanged(self):
        self.write(self.conf, "BTPROXY_SCAN_SECS=10\nBTPROXY_IDLE_SECS=50\n")
        self.assertEqual(self.s.btproxy_state()["cadence"], "balanced")
        self.write(self.conf, "BTPROXY_SCAN_SECS=15\nBTPROXY_IDLE_SECS=25\n")
        self.assertEqual(self.s.btproxy_state()["cadence"], "responsive")
        self.write(self.conf, "BTPROXY_SCAN_SECS=20\nBTPROXY_IDLE_SECS=40\n")
        self.assertEqual(self.s.btproxy_state()["cadence"], "custom")

    def test_choosing_light_writes_70(self):
        self.write(self.conf, "BTPROXY_ENABLED=1\nBTPROXY_SCAN_SECS=10\nBTPROXY_IDLE_SECS=50\n")
        st = self.s.set_btproxy(cadence="light")
        self.assertEqual(self.env()["BTPROXY_IDLE_SECS"], "70")
        self.assertEqual(self.env()["BTPROXY_SCAN_SECS"], "10")
        self.assertEqual(st["cadence"], "light")
        self.assertEqual(self.rc.call_args[0][0], ["rc-service", "biscuit-btproxy", "restart"])

    def test_a_save_writes_an_old_110_as_70_and_does_not_wait(self):
        """Turning the proxy on with an old file: the file then says what the
        proxy runs, and the wait for its state ends at once instead of after
        8 s with a warning."""
        self.write(self.conf, "BTPROXY_ENABLED=0\nBTPROXY_SCAN_SECS=10\nBTPROXY_IDLE_SECS=110\n")
        t0 = time.monotonic()
        st = self.s.set_btproxy(enabled=True)
        self.assertLess(time.monotonic() - t0, 4.0)
        self.assertEqual(self.env()["BTPROXY_IDLE_SECS"], "70")
        self.assertEqual(st["cadence"], "light")
        self.warned.assert_not_called()

    def test_custom_gap_below_the_cap_is_kept(self):
        self.write(self.conf, "BTPROXY_SCAN_SECS=20\nBTPROXY_IDLE_SECS=40\n")
        self.s.set_btproxy(enabled=True)
        self.assertEqual(self.env()["BTPROXY_IDLE_SECS"], "40")


if __name__ == "__main__":
    unittest.main()
