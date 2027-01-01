#!/usr/bin/env python3
"""The Music Assistant group of the settings page (device-amazon-biscuit
biscuit-settings.py, GET and POST /api/music), the music player's fixed
restart (biscuit_services.py restart_player) and the "connected" test
(biscuit_system.py connections).

N-2, the stream: the routes refuse when signed out; only "mono", "stereo" and
"player" are written, atomically (a temporary file renamed over the old one),
as the one line biscuit-sendspin.initd reads, and anything else is refused
with 400 and leaves the file as it was; the page's state reads the file as
the player's start does, and says when a hand-set SENDSPIN_AUDIO_FORMAT wins;
the player restarts through biscuit_services' fixed action only, and that
action runs exactly "rc-service --ifstarted biscuit-sendspin restart", once
more for a change saved while a restart runs, and nothing for a player that
is not running.

N-3, the server: a typed address is written only when it passes both the
pattern of spec 3.11 and the player's own start check (the table: spaces,
CR/LF, quotes, $(), ;, upper-case scheme, port 0, 65536 and a leading zero,
an empty path, IPv6, a user part, over 255 characters), and where a POSIX
shell is there the table is also run through _sendspin_url_ok, taken from
biscuit-sendspin.initd, which must agree case by case; "Clear" removes the
file; "Find servers" runs the fixed finder command in a thread under its
time limit, one search at a time, splits its output on the line feed alone,
offers only addresses the player takes, and a search that outlasts the
limit ends with its whole process group (POSIX); the page's state shows
the address in use and the typed one. connections() counts a connection to
the port of the address in use, not only 8927. W16: a settings reset
empties the whole sendspin folder (both server-url files), the Apps page's
forget clears only server-url.

The page is imported with importlib from its source file, so its __main__
block does not run; the device modules it imports are stand-ins (as in
test_settings_lock.py), and the HTTP cases serve its own Handler on
127.0.0.1 with a real session. biscuit_services.py is imported as it is.
Temporary files go to BISCUIT_TEST_TMP when it is set. Standard library
only. Run from the repository root:

    python3 -I -B tools/tests/test_settings_music.py -v

(Run as a script: with -I, "-m unittest PATH" cannot import the file.)
"""

import http.client
import importlib.machinery
import importlib.util
import json
import os
import re
import shutil
import signal
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
DEV = REPO / "device" / "testing" / "device-amazon-biscuit"
SETTINGS = DEV / "biscuit-settings.py"
SERVICES = DEV / "biscuit_services.py"
SYSTEM = DEV / "biscuit_system.py"
INITD = DEV / "biscuit-sendspin.initd"
RESET_CONF = DEV / "biscuit-reset.conf"
REAL_POPEN = subprocess.Popen
REAL_RUN = subprocess.run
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
        spec = real_spec("biscuit_settings_music", SETTINGS)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    _MOD["mod"] = mod
    return mod


def services_module():
    spec = importlib.util.spec_from_file_location("biscuit_services_music", SERVICES)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def system_module():
    spec = importlib.util.spec_from_file_location("biscuit_system_music", SYSTEM)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def tmpdir(test):
    path = tempfile.mkdtemp(prefix="settings-music-", dir=os.environ.get("BISCUIT_TEST_TMP"))
    test.addCleanup(shutil.rmtree, path, True)
    return path


class Page(unittest.TestCase):
    """The page's own Handler on 127.0.0.1, with a session of its own."""

    def setUp(self):
        self.s = s = settings()
        self.tmp = tmpdir(self)
        self.patch(s, "credential_fingerprint", lambda user: "fp")
        self.patch(s, "shipped_refused", lambda *a, **k: False)
        self.patch(s, "unseal", lambda body, addr: body)
        self.log = []
        self.patch(s.Handler, "log_message", lambda h, fmt, *a: self.log.append(fmt % a))
        for name in ("warning", "info", "error"):
            self.patch(s._LOGGER, name, lambda fmt, *a: self.log.append(fmt % a if a else fmt))
        s.system.release.return_value = {"name": "v1.1", "build": "1-r1"}
        self.restart = mock.MagicMock(return_value=True)
        self.patch(s.services, "restart_player", self.restart)
        # Nothing in these routes may start a process.
        self.popen = self.patch(s.subprocess, "Popen", mock.MagicMock(side_effect=AssertionError("Popen")))
        self.run = self.patch(s.subprocess, "run", mock.MagicMock(side_effect=AssertionError("run")))
        self.fmt = os.path.join(self.tmp, "sendspin", "audio-format")
        self.conf = os.path.join(self.tmp, "conf.d-biscuit-sendspin")
        self.patch(s, "SENDSPIN_FORMAT_FILE", self.fmt)
        self.patch(s, "SENDSPIN_CONF", self.conf)
        self.manual = os.path.join(self.tmp, "sendspin", "server-url.manual")
        self.in_use = os.path.join(self.tmp, "run-server-url")
        self.patch(s, "SENDSPIN_MANUAL_FILE", self.manual)
        self.patch(s, "SENDSPIN_IN_USE_FILE", self.in_use)
        with s._find_lock:
            s._find.update(state="idle", servers=[], unusable=0, at=None)
        self.extra_setup()

        class Server(socketserver.ThreadingTCPServer):
            daemon_threads = True
            allow_reuse_address = True

        self.srv = Server(("127.0.0.1", 0), s.Handler)
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.token = s.new_session("owner", "127.0.0.1")
        self.addCleanup(s._sessions.pop, self.token, None)

    def extra_setup(self):
        pass

    def patch(self, obj, name, value):
        p = mock.patch.object(obj, name, value)
        started = p.start()
        self.addCleanup(p.stop)
        return started

    def request(self, method, path, body=None, signed_in=True):
        conn = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=60)
        try:
            # One request per connection: a refused POST is answered before
            # its body is read, which would otherwise be read as a request.
            headers = {"Accept": "application/json", "Connection": "close"}
            if signed_in:
                headers["Cookie"] = "%s=%s" % (self.s.SESSION_COOKIE, self.token)
            data = None
            if body is not None:
                data = body if isinstance(body, bytes) else json.dumps(body).encode()
                headers["Content-Type"] = "application/json"
            conn.request(method, path, data, headers)
            r = conn.getresponse()
            raw = r.read()
            return r.status, dict(r.getheaders()), raw
        finally:
            conn.close()

    def get(self, path, **kw):
        status, headers, raw = self.request("GET", path, **kw)
        return status, json.loads(raw.decode() or "null")

    def post(self, path, body, **kw):
        status, headers, raw = self.request("POST", path, body, **kw)
        return status, json.loads(raw.decode() or "null")

    def read(self, path):
        with open(path, "rb") as f:
            return f.read()

    def leftovers(self, path):
        d = os.path.dirname(path)
        return [n for n in os.listdir(d) if n.endswith(".tmp")] if os.path.isdir(d) else []


class Format(Page):
    """N-2: the stream choice."""

    def test_signed_out_is_refused(self):
        for method, body in (("GET", None), ("POST", {"action": "format", "format": "stereo"})):
            status, _h, raw = self.request(method, "/api/music", body, signed_in=False)
            self.assertEqual(status, 401, method)
            self.assertNotIn(b"format_file", raw)
        self.assertFalse(os.path.exists(self.fmt))
        self.restart.assert_not_called()

    def test_each_word_is_written_as_one_line(self):
        for word in ("stereo", "player", "mono"):
            status, ans = self.post("/api/music", {"action": "format", "format": word})
            self.assertEqual(status, 200, ans)
            self.assertEqual(self.read(self.fmt), (word + "\n").encode())
            self.assertEqual(ans["format"], word)
            self.assertEqual(ans["format_file"], "ok")
            self.assertTrue(ans["restarting"])
            self.assertIn("music stops for a few seconds", ans["message"])
            self.assertEqual(self.leftovers(self.fmt), [])
        self.assertEqual(self.restart.call_count, 3)
        self.popen.assert_not_called()
        self.run.assert_not_called()

    def test_player_not_running(self):
        self.restart.return_value = False
        status, ans = self.post("/api/music", {"action": "format", "format": "stereo"})
        self.assertEqual(status, 200)
        self.assertFalse(ans["restarting"])
        self.assertIn("when it next starts", ans["message"])
        self.assertNotIn("music stops", ans["message"])

    def test_anything_else_is_refused_and_nothing_written(self):
        os.makedirs(os.path.dirname(self.fmt))
        with open(self.fmt, "wb") as f:
            f.write(b"stereo\n")
        bad = ["Mono", "MONO", "mono\n", " mono", "mono ", "", "mono;reboot", "$(reboot)",
               "flac:48000:16:1", "mono\x00", "stéreo", None, 1, True, ["mono"], {"mono": 1}]
        for value in bad:
            status, ans = self.post("/api/music", {"action": "format", "format": value})
            self.assertEqual(status, 400, repr(value))
            self.assertIn("error", ans)
        for body in ({"action": "formats", "format": "mono"}, {"format": "mono"}, {"action": None},
                     {"action": ["format"], "format": "mono"}, [], "mono"):
            status, ans = self.post("/api/music", body)
            self.assertEqual(status, 400, repr(body))
        self.assertEqual(self.read(self.fmt), b"stereo\n")
        self.restart.assert_not_called()

    def test_atomic_write(self):
        """A temporary file in the same directory, renamed over the file."""
        renames = []
        real = os.replace

        def spy(src, dst):
            renames.append((os.path.dirname(src), os.path.basename(src), dst))
            return real(src, dst)

        with mock.patch.object(self.s.os, "replace", spy):
            status, _ans = self.post("/api/music", {"action": "format", "format": "player"})
        self.assertEqual(status, 200)
        self.assertEqual(len(renames), 1)
        d, name, dst = renames[0]
        self.assertEqual(d, os.path.dirname(self.fmt))
        self.assertTrue(name.endswith(".tmp"), name)
        self.assertEqual(dst, self.fmt)

    def test_failed_write_keeps_the_old_file(self):
        os.makedirs(os.path.dirname(self.fmt))
        with open(self.fmt, "wb") as f:
            f.write(b"stereo\n")
        with mock.patch.object(self.s.os, "fsync", mock.MagicMock(side_effect=OSError(28, "No space left"))):
            status, ans = self.post("/api/music", {"action": "format", "format": "mono"})
        self.assertEqual(status, 500)
        self.assertIn("could not be saved", ans["error"])
        self.assertEqual(self.read(self.fmt), b"stereo\n")
        self.assertEqual(self.leftovers(self.fmt), [])
        self.restart.assert_not_called()

    def test_state_reads_the_file_as_the_player_does(self):
        self.assertEqual(self.s.music_format(), ("mono", "none"))
        os.makedirs(os.path.dirname(self.fmt))
        for raw, want in ((b"stereo\n", ("stereo", "ok")), (b"player", ("player", "ok")),
                          (b"mono\nstereo\n", ("mono", "ok")), (b"stereo\r\n", ("mono", "unknown")),
                          (b"", ("mono", "unknown")), (b"Stereo\n", ("mono", "unknown")),
                          (b"\xff\xfe", ("mono", "unknown"))):
            with open(self.fmt, "wb") as f:
                f.write(raw)
            self.assertEqual(self.s.music_format(), want, raw)
        status, ans = self.get("/api/music")
        self.assertEqual(status, 200)
        self.assertEqual((ans["format"], ans["format_file"]), ("mono", "unknown"))

    def test_hand_set_format_is_reported(self):
        self.assertFalse(self.s.music_format_hand_set())
        for text, want in (("SENDSPIN_AUDIO_FORMAT=flac:48000:16:2\n", True),
                           ("  export SENDSPIN_AUDIO_FORMAT=\"\"\n", True),
                           ("# SENDSPIN_AUDIO_FORMAT=flac:48000:16:2\n", False),
                           ("SENDSPIN_NAME=x\n", False)):
            with open(self.conf, "w", encoding="utf-8") as f:
                f.write(text)
            self.assertEqual(self.s.music_format_hand_set(), want, text)
            self.assertEqual(self.get("/api/music")[1]["format_hand_set"], want)

    def test_home_assistant_state_carries_it(self):
        with open(self.conf, "w", encoding="utf-8") as f:
            f.write("SENDSPIN_AUDIO_FORMAT=flac:48000:16:2\n")
        conns = {"voice_peers": [], "music_servers": [], "voice_port": 6053, "btproxy_peers": []}
        with mock.patch.object(self.s.system, "connections", return_value=conns), \
                mock.patch.object(self.s.system, "apps", return_value={"apps": []}), \
                mock.patch.object(self.s.services, "snapshot", return_value={"services": []}), \
                mock.patch.object(self.s.netcfg, "wifi_status", return_value={}), \
                mock.patch.object(self.s, "pending_state", return_value=None):
            h = self.s.ha_state()
        self.assertEqual(h["sendspin"]["music"], self.s.music_state())
        self.assertTrue(h["sendspin"]["music"]["format_hand_set"])

    def test_page_offers_the_three_words(self):
        src = SETTINGS.read_text(encoding="utf-8")
        for value, label in (("mono", "Mono (recommended)"), ("stereo", "Stereo"),
                             ("player", "The player's own choice")):
            self.assertIn('{ value: "%s", label: "%s" }' % (value, label), src)
        self.assertIn("The headphone jack and a Bluetooth speaker then get one channel", src)
        self.assertIn('api("/api/music", { action: "format", format: val })', src)


# (address, taken?) - the validator table of spec 3.11, and the player's own
# rule where it is stricter.
URLS = [
    ("ws://homeassistant.local:8927/sendspin", True),
    ("ws://192.0.2.5:8927/sendspin", True),
    ("ws://ma.example:9000/sendspin", True),
    ("ws://a-b_c.d:80/p/q.r-s_t", True),
    ("ws://h:1/", True),
    ("ws://h:65535/x", True),
    ("ws://h:8927/", True),
    ("ws://h :8927/x", False),
    ("ws://h:8927/x y", False),
    (" ws://h:8927/x", False),
    ("ws://h:8927/x ", False),
    ("ws://h:8927/x\t", False),
    ("ws://h:8927/x\n", False),
    ("ws://h:8927/x\r", False),
    ("ws://h:8927/x\r\n", False),
    ("ws://h\n:8927/x", False),
    ("ws://h:8927/'x'", False),
    ('"ws://h:8927/x"', False),
    ("ws://h:8927/$(reboot)", False),
    ("ws://h:8927/`reboot`", False),
    ("ws://h:8927/x;reboot", False),
    ("ws://h:8927/x|y", False),
    ("ws://h:8927/x&y", False),
    ("ws://h:8927/x\\y", False),
    ("WS://h:8927/x", False),
    ("Ws://h:8927/x", False),
    ("wss://h:8927/x", False),
    ("http://h:8927/x", False),
    ("ws://h:0/x", False),
    ("ws://h:00/x", False),
    ("ws://h:65536/x", False),
    ("ws://h:99999/x", False),
    ("ws://h:123456/x", False),
    ("ws://h:080/x", False),
    ("ws://h:08927/x", False),
    ("ws://h:8927", False),
    ("ws://h/x", False),
    ("ws://h:/x", False),
    ("ws://:8927/x", False),
    ("ws://[::1]:8927/x", False),
    ("ws://[2001:db8::1]:8927/sendspin", False),
    ("ws://2001:db8::1:8927/x", False),
    ("ws://u@h:8927/x", False),
    ("ws://h:8927/x?y=1", False),
    ("ws://h:8927/x#y", False),
    ("ws://h:8927/a:b", False),
    ("ws://h\u00e9:8927/x", False),
    ("ws://h:\uff18\uff19\uff12\uff17/x", False),
    ("ws://h:8927/x\u2028", False),
    ("ws://h:80/" + "a" * 245, True),        # 255 characters
    ("ws://h:80/" + "a" * 246, False),       # 256
    ("", False),
]


class Address(Page):
    """N-3: the typed address, Clear, and the state."""

    def test_signed_out_is_refused(self):
        for body in ({"action": "address", "url": "ws://h:8927/x"}, {"action": "clear"},
                     {"action": "find"}):
            status, _h, _raw = self.request("POST", "/api/music", body, signed_in=False)
            self.assertEqual(status, 401, body)
        self.assertFalse(os.path.exists(self.manual))
        self.assertEqual(self.s._find["state"], "idle")
        self.restart.assert_not_called()

    def test_validator_table(self):
        self.assertEqual(len([u for u, ok in URLS if len(u) == 255]), 1)
        for url, ok in URLS:
            why = self.s.sendspin_url_problem(url)
            self.assertEqual(why is None, ok, repr(url))
            if not ok:
                self.assertTrue(isinstance(why, str) and why, repr(url))
        for value in (None, 8927, True, ["ws://h:8927/x"], {"url": "ws://h:8927/x"}):
            self.assertIsNotNone(self.s.sendspin_url_problem(value), repr(value))

    def test_refusals_say_why(self):
        p = self.s.sendspin_url_problem
        self.assertIn("start with 0", p("ws://h:080/x"))
        self.assertIn("1 to 65535", p("ws://h:0/x"))
        self.assertIn("1 to 65535", p("ws://h:65536/x"))
        self.assertIn("at most 255", p("ws://h:80/" + "a" * 246))
        self.assertIn("ws://HOST:PORT/PATH", p("WS://h:8927/x"))

    def test_typed_address_written_only_when_taken(self):
        os.makedirs(os.path.dirname(self.manual))
        with open(self.manual, "wb") as f:
            f.write(b"ws://before.example:8927/sendspin\n")
        taken = 0
        for url, ok in URLS:
            status, ans = self.post("/api/music", {"action": "address", "url": url})
            if ok:
                taken += 1
                self.assertEqual(status, 200, (url, ans))
                self.assertEqual(self.read(self.manual), (url + "\n").encode())
                self.assertEqual(ans["typed"], url)
                self.assertIn("music stops for a few seconds", ans["message"])
            else:
                self.assertEqual(status, 400, repr(url))
                self.assertTrue(ans["error"])
                self.assertNotEqual(self.read(self.manual), (url + "\n").encode())
            self.assertEqual(self.leftovers(self.manual), [])
        for value in (None, 8927, ["ws://h:8927/x"], {"u": 1}):
            status, _ans = self.post("/api/music", {"action": "address", "url": value})
            self.assertEqual(status, 400, repr(value))
        self.assertEqual(self.restart.call_count, taken)
        # What the player's start reads: one line, within its 257 bytes.
        self.assertLessEqual(len(self.read(self.manual)), 256)
        self.popen.assert_not_called()
        self.run.assert_not_called()

    def test_shell_agrees(self):
        """The player's own check, _sendspin_url_ok from biscuit-sendspin.initd,
        gives the same answer for every case of the table."""
        if os.name != "posix":
            self.skipTest("needs a POSIX shell (run in WSL or on Linux)")
        sh = shutil.which("dash") or shutil.which("sh")
        if not sh:
            self.skipTest("no sh")
        src = INITD.read_text(encoding="utf-8")
        m = re.search(r"^_sendspin_url_ok\(\) \{\n.*?^\}\n", src, re.S | re.M)
        self.assertIsNotNone(m)
        script = m.group(0) + 'for u in "$@"; do if _sendspin_url_ok "$u"; then echo 1; else echo 0; fi; done\n'
        urls = [u for u, _ok in URLS]
        # (The page's own subprocess calls are refused in these cases; this one
        # is the test's.)
        with mock.patch.object(subprocess, "Popen", REAL_POPEN):
            out = REAL_RUN([sh, "-c", script, "sh"] + urls, capture_output=True, text=True,
                           env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LC_ALL": "C"})
        self.assertEqual(out.returncode, 0, out.stderr)
        answers = out.stdout.split()
        self.assertEqual(len(answers), len(urls))
        for (url, ok), got in zip(URLS, answers):
            self.assertEqual(got == "1", ok, "shell and page differ on %r" % url)

    def test_clear(self):
        status, ans = self.post("/api/music", {"action": "clear"})
        self.assertEqual(status, 200)
        self.assertFalse(ans["restarting"])
        self.assertIn("No address was typed", ans["message"])
        self.restart.assert_not_called()
        os.makedirs(os.path.dirname(self.manual))
        with open(self.manual, "wb") as f:
            f.write(b"ws://typed.example:9000/sendspin\n")
        status, ans = self.post("/api/music", {"action": "clear"})
        self.assertEqual(status, 200)
        self.assertFalse(os.path.exists(self.manual))
        self.assertEqual(ans["typed"], "")
        self.assertIn("searches the network again", ans["message"])
        self.restart.assert_called_once_with()

    def test_state_shows_the_addresses(self):
        st = self.s.music_state()
        self.assertEqual((st["in_use"], st["typed"], st["typed_bad"]), ("", "", False))
        with open(self.in_use, "wb") as f:
            f.write(b"ws://ma.example:9000/sendspin\n")
        os.makedirs(os.path.dirname(self.manual))
        with open(self.manual, "wb") as f:
            f.write(b"ws://ma.example:9000/sendspin\n")
        status, st = self.get("/api/music")
        self.assertEqual(status, 200)
        self.assertEqual(st["in_use"], "ws://ma.example:9000/sendspin")
        self.assertEqual(st["typed"], "ws://ma.example:9000/sendspin")
        self.assertFalse(st["typed_bad"])
        with open(self.manual, "wb") as f:
            f.write(b"ws://h:080/x\n")
        with open(self.in_use, "wb") as f:
            f.write(b"<b>not an address</b>\n")
        st = self.s.music_state()
        self.assertEqual((st["in_use"], st["typed"], st["typed_bad"]), ("", "", True))

    def test_page_text(self):
        src = SETTINGS.read_text(encoding="utf-8")
        for text in ('label: "Find servers"', 'label: "Type an address"', 'label: "Clear"',
                     'api("/api/music", { action: "find" })',
                     'api("/api/music", { action: "address", url: v.url.trim() })',
                     'api("/api/music", { action: "clear" })', "Server address"):
            self.assertIn(text, src)


STUB = r"""
import os, sys, time
out = os.environ.get("STUB_OUT", "")
mark = os.environ.get("STUB_MARK")
if mark:
    with open(mark, "a") as f:
        f.write("run\n")
time.sleep(float(os.environ.get("STUB_SLEEP", "0")))
sys.stdout.buffer.write(out.encode("utf-8"))
sys.exit(int(os.environ.get("STUB_RC", "0")))
"""


class Find(Page):
    """N-3: "Find servers" with a stand-in finder."""

    def extra_setup(self):
        self.spawned = []

        def popen(argv, **kw):
            self.spawned.append(list(argv))
            return REAL_POPEN(argv, **kw)

        self.patch(self.s.subprocess, "Popen", popen)
        self.stub = os.path.join(self.tmp, "finder.py")
        with open(self.stub, "w", encoding="utf-8") as f:
            f.write(STUB)
        self.cmd = (sys.executable, "-I", "-B", self.stub)
        self.patch(self.s, "SENDSPIN_LIST_CMD", self.cmd)
        self.mark = os.path.join(self.tmp, "runs")
        self.env = {"STUB_MARK": self.mark}
        p = mock.patch.dict(os.environ, self.env)
        p.start()
        self.addCleanup(p.stop)

    def finder(self, out="", rc=0, sleep=0):
        os.environ.update(STUB_OUT=out, STUB_RC=str(rc), STUB_SLEEP=str(sleep))

    def wait(self, limit=15):
        deadline = time.monotonic() + limit
        while time.monotonic() < deadline:
            status, st = self.get("/api/music")
            self.assertEqual(status, 200)
            if st["find"]["state"] != "running":
                return st["find"]
            time.sleep(0.1)
        self.fail("the search did not end")

    def runs(self):
        try:
            with open(self.mark) as f:
                return f.read().count("run")
        except OSError:
            return 0

    def test_servers_listed(self):
        self.finder("Kitchen MA\tws://192.0.2.10:8927/sendspin\n"
                    "Name\u2028with a separator\tws://192.0.2.11:9000/sendspin\n"
                    "Bad port\tws://192.0.2.12:0/sendspin\n"
                    "Bad text\tws://192.0.2.13:8927/$(reboot)\n"
                    "no tab on this line\n")
        status, ans = self.post("/api/music", {"action": "find", "url": "$(reboot)", "cmd": "x"})
        self.assertEqual(status, 200)
        self.assertEqual(ans["find"]["state"], "running")
        f = self.wait()
        self.assertEqual(f["state"], "done")
        self.assertEqual(f["servers"], [
            {"name": "Kitchen MA", "url": "ws://192.0.2.10:8927/sendspin"},
            {"name": "Name\u2028with a separator", "url": "ws://192.0.2.11:9000/sendspin"},
        ])
        self.assertEqual(f["unusable"], 2)
        # The command is the constant, whatever the request carried.
        self.assertEqual(self.spawned, [list(self.cmd)])
        self.assertFalse(os.path.exists(self.manual))
        self.restart.assert_not_called()

    def test_one_search_at_a_time(self):
        self.finder("A\tws://192.0.2.10:8927/sendspin\n", sleep=1.5)
        for _ in range(3):
            status, ans = self.post("/api/music", {"action": "find"})
            self.assertEqual(status, 200)
            self.assertEqual(ans["find"]["state"], "running")
        self.assertEqual(self.wait()["state"], "done")
        self.assertEqual(self.runs(), 1)
        self.assertEqual(len(self.spawned), 1)

    def test_nothing_answered(self):
        self.finder("", rc=1)
        self.post("/api/music", {"action": "find"})
        f = self.wait()
        self.assertEqual((f["state"], f["servers"], f["unusable"]), ("done", [], 0))

    def test_finder_failed_or_missing(self):
        self.finder("A\tws://192.0.2.10:8927/sendspin\n", rc=2)
        self.post("/api/music", {"action": "find"})
        self.assertEqual(self.wait(), dict(self.wait(), state="failed", servers=[]))
        self.patch(self.s, "SENDSPIN_LIST_CMD", (os.path.join(self.tmp, "no-such-finder"), "--list"))
        self.post("/api/music", {"action": "find"})
        self.assertEqual(self.wait()["state"], "missing")

    def test_time_limit(self):
        self.assertEqual(self.s.SENDSPIN_LIST_TIMEOUT, 10)
        self.patch(self.s, "SENDSPIN_LIST_TIMEOUT", 1)
        self.finder("A\tws://192.0.2.10:8927/sendspin\n", sleep=30)
        t0 = time.monotonic()
        self.post("/api/music", {"action": "find"})
        f = self.wait()
        self.assertEqual((f["state"], f["servers"]), ("timeout", []))
        self.assertLess(time.monotonic() - t0, 8)

    def test_time_limit_ends_the_whole_group(self):
        """A child of the finder that keeps its output open is ended too."""
        if os.name != "posix":
            self.skipTest("process groups are POSIX")
        sh = shutil.which("sh")
        pidfile = os.path.join(self.tmp, "child.pid")
        script = os.path.join(self.tmp, "finder.sh")
        with open(script, "w", encoding="utf-8") as f:
            f.write("#!/bin/sh\nsleep 60 &\necho $! > '%s'\nsleep 60\n" % pidfile)
        self.patch(self.s, "SENDSPIN_LIST_CMD", (sh, script))
        self.patch(self.s, "SENDSPIN_LIST_TIMEOUT", 1)
        t0 = time.monotonic()
        self.post("/api/music", {"action": "find"})
        self.assertEqual(self.wait()["state"], "timeout")
        self.assertLess(time.monotonic() - t0, 8)
        with open(pidfile) as f:
            child = int(f.read().strip())
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            try:
                os.kill(child, 0)
            except ProcessLookupError:
                break
            time.sleep(0.05)
        else:
            os.kill(child, signal.SIGKILL)
            self.fail("the finder's child outlived the limit")

    def test_parse_splits_on_line_feed_only(self):
        servers, unusable = self.s.parse_server_list(
            "A\u2029B\tws://192.0.2.10:8927/sendspin\nC\x85D\tws://192.0.2.11:8927/sendspin\n".encode())
        self.assertEqual([x["name"] for x in servers], ["A\u2029B", "C\x85D"])
        self.assertEqual(unusable, 0)
        many = "".join("S%d\tws://192.0.2.%d:8927/sendspin\n" % (i, i) for i in range(40))
        servers, _ = self.s.parse_server_list(many.encode())
        self.assertEqual(len(servers), self.s.SENDSPIN_LIST_MAX)


class Connected(unittest.TestCase):
    """connections(): Music Assistant on the port of the address in use."""

    def setUp(self):
        self.sysm = system_module()
        self.url = os.path.join(tmpdir(self), "server-url")
        self.sysm.SENDSPIN_URL_IN_USE = self.url
        self.sysm._connections = lambda: [(50000, "192.0.2.20", 9000), (50001, "192.0.2.21", 8927),
                                          (50002, "192.0.2.22", 1234), (6053, "192.0.2.30", 41000)]

    def servers(self, text=None):
        if text is None:
            if os.path.exists(self.url):
                os.unlink(self.url)
        else:
            with open(self.url, "wb") as f:
                f.write(text)
        return self.sysm.connections()["music_servers"]

    def test_ports(self):
        self.assertEqual(self.servers(), ["192.0.2.21:8927"])
        self.assertEqual(self.servers(b"ws://ma.example:9000/sendspin\n"),
                         ["192.0.2.20:9000", "192.0.2.21:8927"])
        self.assertEqual(self.servers(b"ws://ma.example:8927/sendspin\n"), ["192.0.2.21:8927"])
        for bad in (b"ws://ma.example:09000/sendspin\n", b"ws://ma.example:70000/x\n",
                    b"ws://ma.example:9000\n", b"garbage\n", b"", b"\xff\xfe"):
            self.assertEqual(self.servers(bad), ["192.0.2.21:8927"], bad)
        self.assertEqual(self.sysm.connections()["voice_peers"], ["192.0.2.30"])

    def test_the_pages_read_it(self):
        src = SETTINGS.read_text(encoding="utf-8")
        self.assertIn('"servers": conns["music_servers"]', src)
        self.assertIn('info["ma_connected"] = bool(conns["music_servers"])', src)


class ResetScope(unittest.TestCase):
    """W16: what a reset and the Apps page's forget clear."""

    def test_settings_reset_empties_the_sendspin_folder(self):
        rows = [line.split(None, 2) for line in RESET_CONF.read_text(encoding="utf-8").splitlines()
                if line.strip() and not line.startswith("#")]
        paths = {r[1]: r[0] for r in rows}
        self.assertEqual(paths.get("sendspin"), "settings")
        # One line for the folder, which a reset empties: both server-url
        # files and the stream choice go with it.
        self.assertFalse([p for p in paths if p.startswith("sendspin/")])
        self.assertIn("directory is emptied", RESET_CONF.read_text(encoding="utf-8"))

    def test_forget_text(self):
        svc = services_module()
        self.assertEqual(svc.REGISTRY["sendspin"]["data"], "/opt/persist/sendspin/server-url")
        self.assertIn("typed", svc.REGISTRY["sendspin"]["reset"])


class PlayerRestart(unittest.TestCase):
    """biscuit_services.restart_player: one fixed command."""

    def setUp(self):
        self.svc = services_module()
        root = Path(tmpdir(self))
        (root / "biscuit-sendspin").write_text("#!/sbin/openrc-run\n", encoding="utf-8")
        self.svc.INIT_D = root
        self.running = {"biscuit-sendspin"}
        self.svc.running_services = lambda: set(self.running)
        self.calls = []
        self.gate = threading.Event()
        self.gate.set()

        def run(argv, **kw):
            self.calls.append((list(argv), kw))
            self.gate.wait(10)
            return mock.MagicMock(returncode=0)

        p = mock.patch.object(self.svc.subprocess, "run", run)
        p.start()
        self.addCleanup(p.stop)

    def settle(self):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            with self.svc._restarting_lock:
                if not self.svc._restarting:
                    return
            time.sleep(0.01)
        self.fail("the restart did not end")

    def test_the_command(self):
        self.assertTrue(self.svc.restart_player())
        self.settle()
        self.assertEqual(len(self.calls), 1)
        argv, kw = self.calls[0]
        self.assertEqual(argv, ["rc-service", "--ifstarted", "biscuit-sendspin", "restart"])
        self.assertTrue(kw.get("start_new_session"))
        self.assertIn("timeout", kw)

    def test_not_running_or_not_installed(self):
        self.running = set()
        self.assertFalse(self.svc.restart_player())
        self.running = {"biscuit-sendspin"}
        (self.svc.INIT_D / "biscuit-sendspin").unlink()
        self.assertFalse(self.svc.restart_player())
        time.sleep(0.05)
        self.assertEqual(self.calls, [])

    def test_only_fixed_actions(self):
        for action in ("sendspin", "biscuit-sendspin", "player; reboot", "", None, "direction"):
            with self.assertRaises(ValueError):
                self.svc.restart_for_settings(action)
        self.assertEqual(self.calls, [])

    def test_a_change_during_a_restart_gets_one_more(self):
        self.gate.clear()
        self.assertTrue(self.svc.restart_player())
        deadline = time.monotonic() + 5
        while not self.calls and time.monotonic() < deadline:
            time.sleep(0.01)
        for _ in range(3):
            self.assertTrue(self.svc.restart_player())
        self.gate.set()
        self.settle()
        self.assertEqual(len(self.calls), 2)
        for argv, _kw in self.calls:
            self.assertEqual(argv, ["rc-service", "--ifstarted", "biscuit-sendspin", "restart"])

    def test_forget_on_the_apps_page_still_clears_only_the_found_server(self):
        """W16: the Apps page's reset of the player's data is the found server
        alone; a typed address and the stream choice stay."""
        self.assertEqual(self.svc.REGISTRY["sendspin"]["data"], "/opt/persist/sendspin/server-url")


if __name__ == "__main__":
    unittest.main()
