#!/usr/bin/env python3
"""Renaming the Echo reaches the Bluetooth name at once (device-amazon-biscuit
biscuit-netcfg.py, set_device_name and bt_set_alias).

BlueZ reads /etc/bluetooth/main.conf once, when it starts, and is not
restarted by a rename (that would end a playing Bluetooth speaker and a call).
So the new name used to show on phones only after the next restart. Now the
rename sets the adapter's alias while BlueZ runs, when the alias is still the
old device name (an alias the owner chose is left alone).

The test loads biscuit-netcfg.py as it is, moves its file names into a
temporary folder, and replaces the two ways it reaches the system: _run (the
hostname command, rc-service) and _btctl (bluetoothctl). The fake
bluetoothctl behaves as BlueZ does: the alias is kept apart from the Name read
from main.conf at the start; `reset-alias` puts the Name back, which after a
rename is the OLD name until a restart; `system-alias` sets the alias at once.
Nothing is installed and nothing outside the temporary folder is written.
Linux (or WSL) and python3 only. Run from the repository root:

    python3 -I tools/tests/test_bt_rename.py -v
"""

import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
NETCFG = REPO / "device" / "testing" / "device-amazon-biscuit" / "biscuit-netcfg.py"
MAIN_CONF = "[General]\nName = %s\nClass = 0x240414\n"
AVAHI_CONF = "[server]\nhost-name=%s\n"


class FakeBluez:
    """bluetoothctl as far as the two functions use it."""

    def __init__(self, started_with, alias=None, fail=()):
        self.name = started_with          # main.conf's Name, read at BlueZ's start
        self.alias = alias if alias is not None else started_with
        self.fail = set(fail)             # commands that answer with an error
        self.available = True
        self.calls = []

    def __call__(self, *args, timeout=0):
        self.calls.append(args)
        if not self.available:
            return 1, "No default controller available\n"
        if args[0] == "show":
            return 0, "Controller 00:11:22:33:44:55 (public)\n\tAlias: %s\n\tPowered: yes\n" % self.alias
        if args[0] in self.fail:
            return 1, "Failed to set alias: org.bluez.Error.Failed\n"
        if args[0] == "system-alias":
            self.alias = args[1]
            return 0, "Changing %s succeeded\n" % args[1]
        if args[0] == "reset-alias":
            self.alias = self.name
            return 0, "Alias successfully reset\n"
        return 1, "unexpected %r\n" % (args,)

    def set_calls(self):
        return [c for c in self.calls if c[0] == "system-alias"]


class RenameBluetooth(unittest.TestCase):
    N = 0

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        d = Path(self.tmp.name)
        RenameBluetooth.N += 1
        spec = importlib.util.spec_from_file_location("netcfg_rename%d" % self.N, NETCFG)
        self.m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.m)
        self.hostname = d / "hostname"
        self.m.HOSTNAME_FILE = str(self.hostname)
        self.m.PERSIST_HOSTNAME = str(d / "persist" / "hostname")
        self.m.BLUEZ_CONF = str(d / "main.conf")
        self.m.AVAHI_CONF = str(d / "avahi.conf")
        self.runs = []

        def run(argv, timeout=10, stdin=None):
            self.runs.append(list(argv))
            if argv[:2] == ["rc-service", "--quiet"]:
                return 1, "", ""            # nothing is running: nothing is restarted
            return 0, "", ""

        self.m._run = run
        self.m._log = lambda fmt, *a: None
        self.start_name("kitchen")

    def start_name(self, name, alias=None, **kw):
        """The state the Echo is in: this device name, BlueZ started with it."""
        self.hostname.write_text(name + "\n")
        Path(self.m.BLUEZ_CONF).write_text(MAIN_CONF % name)
        Path(self.m.AVAHI_CONF).write_text(AVAHI_CONF % name)
        self.bt = FakeBluez(name, alias, **kw)
        self.m._btctl = self.bt

    def test_the_name_reaches_bluetooth_at_once(self):
        ok, msg = self.m.set_device_name("hall")
        self.assertTrue(ok, msg)
        self.assertEqual(self.bt.alias, "hall")
        self.assertEqual(self.bt.set_calls(), [("system-alias", "hall")])
        self.assertIn("Bluetooth shows the new name now.", msg)
        self.assertNotIn("restart.", msg.replace("is restarting.", ""))
        # main.conf is still written, for the next start of BlueZ.
        self.assertIn("Name = hall", Path(self.m.BLUEZ_CONF).read_text())
        self.assertEqual(self.hostname.read_text().strip(), "hall")

    def test_a_second_rename_still_follows(self):
        self.m.set_device_name("hall")
        ok, msg = self.m.set_device_name("porch")
        self.assertTrue(ok, msg)
        self.assertEqual(self.bt.alias, "porch")
        self.assertEqual(self.bt.set_calls(), [("system-alias", "hall"), ("system-alias", "porch")])

    def test_a_name_the_owner_chose_is_left_alone(self):
        self.start_name("kitchen", alias="Living room speaker")
        ok, msg = self.m.set_device_name("hall")
        self.assertTrue(ok, msg)
        self.assertEqual(self.bt.alias, "Living room speaker")
        self.assertEqual(self.bt.set_calls(), [])
        self.assertNotIn("Bluetooth", msg)

    def test_when_bluez_refuses_the_old_words_stay(self):
        self.start_name("kitchen", fail=("system-alias",))
        ok, msg = self.m.set_device_name("hall")
        self.assertTrue(ok, msg)
        self.assertIn("Bluetooth shows the new name after the next restart.", msg)
        self.assertEqual(self.bt.alias, "kitchen")
        self.assertIn("Name = hall", Path(self.m.BLUEZ_CONF).read_text())

    def test_no_adapter_no_bluetooth_words(self):
        self.bt.available = False
        ok, msg = self.m.set_device_name("hall")
        self.assertTrue(ok, msg)
        self.assertEqual(self.bt.set_calls(), [])
        self.assertNotIn("Bluetooth", msg)
        self.assertIn("Name = hall", Path(self.m.BLUEZ_CONF).read_text())

    def test_a_refused_or_unchanged_name_leaves_bluetooth_alone(self):
        for bad in ("", "-x", "has space", "x" * 64):
            ok, _ = self.m.set_device_name(bad)
            self.assertFalse(ok, bad)
        ok, msg = self.m.set_device_name("kitchen")
        self.assertTrue(ok)
        self.assertEqual(self.bt.set_calls(), [])
        self.assertEqual(self.hostname.read_text().strip(), "kitchen")

    def test_following_the_device_name_again_shows_the_current_one(self):
        """The Bluetooth page's 'use the device name': reset-alias alone would put
        back the name BlueZ read at its start, the old one, until a restart."""
        # Renamed while the owner's own alias was set; BlueZ still has the old Name.
        self.start_name("kitchen", alias="Living room speaker")
        self.m.set_device_name("hall")
        self.assertEqual(self.bt.alias, "Living room speaker")
        ok, msg = self.m.bt_set_alias("")
        self.assertTrue(ok, msg)
        self.assertEqual(self.bt.alias, "hall")
        # Typing the device name itself is the same thing.
        self.bt.alias = "Something"
        ok, msg = self.m.bt_set_alias("hall")
        self.assertTrue(ok, msg)
        self.assertEqual(self.bt.alias, "hall")

    def test_following_again_with_nothing_to_correct_sets_nothing(self):
        ok, msg = self.m.bt_set_alias("")
        self.assertTrue(ok, msg)
        self.assertEqual(self.bt.alias, "kitchen")
        self.assertEqual(self.bt.set_calls(), [])

    def test_an_alias_of_its_own_is_set_as_before(self):
        ok, msg = self.m.bt_set_alias("Echo in the study")
        self.assertTrue(ok, msg)
        self.assertEqual(self.bt.alias, "Echo in the study")


if __name__ == "__main__":
    if os.name != "posix":
        print("Linux or WSL is needed (directory fsync in the rename)")
        sys.exit(0)
    unittest.main()
