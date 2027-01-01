#!/usr/bin/env python3
"""biscuit-sendspin-server --list, on the PC with no network and no zeroconf.

The script is run with runpy as __main__, with a stub `zeroconf` module put in
sys.modules (the real one is not needed and nothing is looked up on a network)
and a fake clock (time.monotonic and time.sleep), so the 6 seconds cost nothing.
Services are described by synthetic names and documentation addresses.

    python -I -B tools/tests/sendspin/test_sendspin_server_list.py -v

Cases:
  L1  two servers: one line each, name TAB url, sorted by name;
  L2  control characters (tab, newline, escape, DEL, a C1 character, a
      zero-width format character, U+2028 and U+2029) are removed from the name and the path, so
      every line has exactly one TAB and the lines are as many as the servers;
  L3  the whole 6 seconds are waited even with a server already found, and not
      longer than that; the old mode still returns at once;
  L4  nothing found: no output, exit 1;
  L5  an IPv6-only answer and an answer with no port are left out;
  L6  --list in any position, with other words around it; no settings file is
      read in this mode;
  L7  the old mode is unchanged: the preferred server's URL (from the settings
      store) or else the first, one line, no tab, and the seconds argument.

Temp files go under BISCUIT_TEST_TMP (also set TMPDIR, TEMP and TMP).
"""
import contextlib
import io
import json
import os
import runpy
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SERVER = Path(os.path.normpath(str(HERE.parents[2] / "device" / "testing" / "device-amazon-biscuit" / "biscuit-sendspin-server.py")))
TYPE = "_sendspin-server._tcp.local."


class Info:
    def __init__(self, addrs, port, path=None):
        self._addrs = addrs
        self.port = port
        self.properties = {} if path is None else {b"path": path}

    def parsed_addresses(self):
        return list(self._addrs)


class Fake:
    """The stub zeroconf module plus the fake clock, for one run."""

    def __init__(self, services):
        self.services = services  # {name: Info}
        self.now = 0.0
        self.slept = 0.0
        self.read_files = []

        fake = self
        mod = types.ModuleType("zeroconf")

        class Zeroconf:
            def get_service_info(self, type_, name, timeout):
                return fake.services.get(name[: -len(TYPE) - 1])

            def close(self):
                pass

        class ServiceBrowser:
            def __init__(self, zc, type_, listener):
                for n in list(fake.services):
                    listener.add_service(zc, type_, n + "." + TYPE)

        mod.Zeroconf = Zeroconf
        mod.ServiceBrowser = ServiceBrowser
        self.module = mod

    def monotonic(self):
        return self.now

    def sleep(self, s):
        self.now += s
        self.slept += s


def run_server(services, *argv):
    """Run the server script; return (stdout, exit code, Fake)."""
    fake = Fake(services)
    out = io.StringIO()
    code = 0
    saved = (time.monotonic, time.sleep, sys.argv, sys.modules.get("zeroconf"))
    real_read_text = Path.read_text

    def recording_read_text(self, *a, **k):
        fake.read_files.append(str(self))
        return real_read_text(self, *a, **k)

    Path.read_text = recording_read_text
    time.monotonic, time.sleep = fake.monotonic, fake.sleep
    sys.argv = [str(SERVER)] + list(argv)
    sys.modules["zeroconf"] = fake.module
    try:
        with contextlib.redirect_stdout(out):
            try:
                runpy.run_path(str(SERVER), run_name="__main__")
            except SystemExit as e:
                code = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
    finally:
        Path.read_text = real_read_text
        time.monotonic, time.sleep, sys.argv = saved[0], saved[1], saved[2]
        if saved[3] is None:
            del sys.modules["zeroconf"]
        else:
            sys.modules["zeroconf"] = saved[3]
    return out.getvalue(), code, fake


class ListMode(unittest.TestCase):
    def test_L1_two_servers_sorted(self):
        out, code, _ = run_server(
            {
                "Zeta": Info(["192.0.2.20"], 8927, b"/sendspin"),
                "Alpha": Info(["192.0.2.10"], 9000),
            },
            "--list",
        )
        self.assertEqual(code, 0)
        self.assertEqual(out, "Alpha\tws://192.0.2.10:9000/sendspin\nZeta\tws://192.0.2.20:8927/sendspin\n")

    def test_L2_control_characters_removed(self):
        bad = "A\tB\nC\x1bD\x7fE\x85F\u200bG\rH\x00I"
        out, code, _ = run_server(
            {bad: Info(["192.0.2.30"], 8927, b"/s\tp\nq\x1b")},
            "--list",
        )
        self.assertEqual(code, 0)
        lines = out.split("\n")
        self.assertEqual(len(lines), 2)  # one line and the end
        self.assertEqual(lines[1], "")
        self.assertEqual(lines[0].count("\t"), 1)
        name, url = lines[0].split("\t")
        self.assertEqual(name, "ABCDEFGHI")
        self.assertEqual(url, "ws://192.0.2.30:8927/spq")
        for ch in out[:-1]:
            if ch != "\t":
                self.assertGreaterEqual(ord(ch), 0x20)
                self.assertFalse(0x7F <= ord(ch) <= 0x9F)

    def test_L2c_line_and_paragraph_separators_removed(self):
        # U+2028 and U+2029 (categories Zl, Zp) are not C*, but str.splitlines()
        # splits on them: one server must stay one line either way (F3).
        out, code, _ = run_server(
            {"A\u2028B\u2029C": Info(["192.0.2.35"], 8927, b"/s\xe2\x80\xa8p")},
            "--list",
        )
        self.assertEqual(code, 0)
        self.assertEqual(out, "ABC\tws://192.0.2.35:8927/sp\n")
        self.assertEqual(len(out.splitlines()), 1)

    def test_L2b_several_bad_names_keep_one_line_each(self):
        svc = {("n%d\n\t" % i): Info(["192.0.2.%d" % (40 + i)], 8000 + i, b"/x") for i in range(5)}
        out, code, _ = run_server(svc, "--list")
        self.assertEqual(code, 0)
        self.assertEqual(len(out.splitlines()), 5)
        for line in out.splitlines():
            self.assertEqual(line.count("\t"), 1)

    def test_L3_waits_the_whole_six_seconds(self):
        out, code, fake = run_server({"One": Info(["192.0.2.50"], 8927, b"/sendspin")}, "--list")
        self.assertEqual(code, 0)
        self.assertGreaterEqual(fake.slept, 6.0)
        self.assertLess(fake.slept, 6.0 + 0.5)

    def test_L3b_old_mode_returns_at_once(self):
        out, code, fake = run_server({"One": Info(["192.0.2.50"], 8927, b"/sendspin")})
        self.assertEqual(code, 0)
        self.assertEqual(fake.slept, 0.0)

    def test_L4_nothing_found(self):
        out, code, fake = run_server({}, "--list")
        self.assertEqual(out, "")
        self.assertEqual(code, 1)
        self.assertGreaterEqual(fake.slept, 6.0)

    def test_L5_unusable_answers_left_out(self):
        out, code, _ = run_server(
            {
                "V6": Info(["2001:db8::1"], 8927, b"/sendspin"),
                "NoPort": Info(["192.0.2.60"], 0, b"/sendspin"),
                "Good": Info(["2001:db8::2", "192.0.2.61"], 8927, b"/sendspin"),
            },
            "--list",
        )
        self.assertEqual(code, 0)
        self.assertEqual(out, "Good\tws://192.0.2.61:8927/sendspin\n")

    def test_L6_position_and_no_settings_read(self):
        with tempfile.TemporaryDirectory(dir=os.environ.get("BISCUIT_TEST_TMP")) as d:
            (Path(d) / "pairing-store-daemon.json").write_text(json.dumps({"last_playback_server_id": "B"}))
            svc = {"A": Info(["192.0.2.70"], 1, b"/a"), "B": Info(["192.0.2.71"], 2, b"/b")}
            for argv in (("--list",), ("--list", d), (d, "--list"), (d, "3", "--list")):
                out, code, fake = run_server(svc, *argv)
                self.assertEqual(code, 0, argv)
                # sorted, not "the preferred first": the settings are not used
                self.assertEqual(out, "A\tws://192.0.2.70:1/a\nB\tws://192.0.2.71:2/b\n", argv)
                self.assertGreaterEqual(fake.slept, 6.0, argv)
                # the page's call reads no settings file at all (F2)
                self.assertEqual(fake.read_files, [], argv)


class OldMode(unittest.TestCase):
    def test_L7_first_server_and_preferred_server(self):
        svc = {"A": Info(["192.0.2.80"], 1, b"/a"), "B": Info(["192.0.2.81"], 2, b"/b")}
        out, code, _ = run_server(svc)
        self.assertEqual((out, code), ("ws://192.0.2.80:1/a\n", 0))
        with tempfile.TemporaryDirectory(dir=os.environ.get("BISCUIT_TEST_TMP")) as d:
            (Path(d) / "pairing-store-daemon.json").write_text(json.dumps({"last_playback_server_id": "B"}))
            out, code, _ = run_server(svc, d, "5")
            self.assertEqual((out, code), ("ws://192.0.2.81:2/b\n", 0))

    def test_L7b_none_exits_1(self):
        out, code, fake = run_server({}, "/nonexistent-settings", "2")
        self.assertEqual((out, code), ("", 1))
        self.assertGreaterEqual(fake.slept, 2.0)
        self.assertLess(fake.slept, 2.5)


if __name__ == "__main__":
    unittest.main()
