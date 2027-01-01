#!/usr/bin/env python3
"""The Home Assistant page's "Encrypted connection" group (device-amazon-biscuit
biscuit-settings.py, POST /api/encryption and ha_state; N-1, the page's part),
the voice assistant's fixed restart (biscuit_services.py restart_voice) and
the reset lines (biscuit-reset.conf).

The route refuses when signed out. "create" writes /opt/persist/encryption.key
as upstream Linux Voice Assistant writes one (32 random bytes, base64, one
line), atomically (a temporary file beside it, created with mode 0600 and
renamed over), with mode 0600 whatever the umask (POSIX), refuses when a key
is there, and restarts the voice assistant through biscuit_services' fixed
action. The key is in the answer to "create" alone, which carries
Cache-Control: no-store: in no other answer (the refusals, require, remove,
the Home Assistant page's state), in no log line, and there is no route
that shows it again. "require" writes or removes
/opt/persist/voice-require-encryption, on only with confirm: true and a key;
"remove" (confirm: true) deletes both, the flag first. Anything else is 400
and changes nothing; two "create" at once write one key. A network reset
takes both files. The page offers Create key, Require encryption and Remove
key with their warnings, says in one sentence that the page is plain HTTP,
and has no Show key; under node, when it is installed, the flows run
against stand-ins.

The page is imported with importlib from its source file, so its __main__
block does not run; the device modules it imports are stand-ins (as in
test_settings_lock.py), and the HTTP cases serve its own Handler on
127.0.0.1 with a real session. biscuit_services.py is imported as it is.
Temporary files go to BISCUIT_TEST_TMP when it is set. Standard library
only. Run from the repository root:

    python3 -I -B tools/tests/test_settings_encryption.py -v

(Run as a script: with -I, "-m unittest PATH" cannot import the file.)
"""

import base64
import binascii
import http.client
import importlib.machinery
import importlib.util
import json
import os
import re
import shutil
import socketserver
import stat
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
RESET_CONF = DEV / "biscuit-reset.conf"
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
        spec = real_spec("biscuit_settings_encryption", SETTINGS)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    _MOD["mod"] = mod
    return mod


def tmpdir(test):
    path = tempfile.mkdtemp(prefix="settings-encryption-", dir=os.environ.get("BISCUIT_TEST_TMP"))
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
        self.restart = self.patch(s.services, "restart_voice", mock.MagicMock(return_value=True))
        # Nothing in these routes may start a process.
        self.patch(s.subprocess, "Popen", mock.MagicMock(side_effect=AssertionError("Popen")))
        self.patch(s.subprocess, "run", mock.MagicMock(side_effect=AssertionError("run")))
        self.persist = os.path.join(self.tmp, "persist")
        os.makedirs(self.persist)
        self.key = os.path.join(self.persist, "encryption.key")
        self.flag = os.path.join(self.persist, "voice-require-encryption")
        self.patch(s, "ENCRYPTION_KEY_FILE", self.key)
        self.patch(s, "ENCRYPTION_REQUIRE_FILE", self.flag)

        class Server(socketserver.ThreadingTCPServer):
            daemon_threads = True
            allow_reuse_address = True

        self.srv = Server(("127.0.0.1", 0), s.Handler)
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.token = s.new_session("owner", "127.0.0.1")
        self.addCleanup(s._sessions.pop, self.token, None)
        self.answers = []

    def patch(self, obj, name, value):
        p = mock.patch.object(obj, name, value)
        started = p.start()
        self.addCleanup(p.stop)
        return started

    def request(self, method, path, body=None, signed_in=True):
        conn = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=60)
        try:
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
            self.answers.append(raw)
            return r.status, {k.lower(): v for k, v in r.getheaders()}, raw
        finally:
            conn.close()

    def post(self, body, **kw):
        status, _headers, raw = self.request("POST", "/api/encryption", body, **kw)
        return status, json.loads(raw.decode() or "null")

    def create(self):
        status, headers, raw = self.request("POST", "/api/encryption", {"action": "create"})
        self.assertEqual(status, 200, raw)
        return json.loads(raw), headers

    def read(self, path):
        with open(path, "rb") as f:
            return f.read()

    def files(self):
        return sorted(os.listdir(self.persist))


class Create(Page):
    def test_signed_out_is_refused(self):
        for body in ({"action": "create"}, {"action": "require", "on": True, "confirm": True},
                     {"action": "remove", "confirm": True}):
            status, _h, raw = self.request("POST", "/api/encryption", body, signed_in=False)
            self.assertEqual(status, 401)
        self.assertEqual(self.files(), [])
        self.restart.assert_not_called()

    def test_key_shape_and_file(self):
        ans, headers = self.create()
        key = ans["key"]
        self.assertEqual(len(key), 44)
        self.assertRegex(key, r"^[A-Za-z0-9+/]{43}=$")
        self.assertEqual(len(base64.b64decode(key, validate=True)), 32)
        # As upstream's reader takes it: one line, the key and a line end.
        self.assertEqual(self.read(self.key), (key + "\n").encode("ascii"))
        self.assertEqual(len(binascii.a2b_base64(self.read(self.key).decode().strip())), 32)
        self.assertEqual(headers["cache-control"], "no-store")
        self.assertEqual(ans["encryption"], {"key": True, "require": False})
        self.assertTrue(ans["restarting"])
        self.assertIn("restarts", ans["message"])
        self.restart.assert_called_once_with()
        self.assertEqual(self.files(), ["encryption.key"])

    def test_mode_0600_whatever_the_umask(self):
        if os.name != "posix":
            self.skipTest("file modes are POSIX")
        old = os.umask(0)
        try:
            self.create()
        finally:
            os.umask(old)
        self.assertEqual(stat.S_IMODE(os.stat(self.key).st_mode), 0o600)
        self.assertEqual(os.stat(self.key).st_uid, os.getuid())

    def test_atomic_and_never_wider(self):
        """Created 0600 under a temporary name beside the file, then renamed
        over it."""
        opened, renames = [], []
        real_open, real_replace = os.open, os.replace

        def spy_open(path, flags, mode=0o777, *a, **kw):
            opened.append((os.fspath(path), flags, mode))
            return real_open(path, flags, mode, *a, **kw)

        def spy_replace(src, dst):
            renames.append((src, dst))
            return real_replace(src, dst)

        with mock.patch.object(self.s.os, "open", spy_open), \
                mock.patch.object(self.s.os, "replace", spy_replace):
            self.create()
        tmp = [o for o in opened if o[1] & os.O_CREAT]
        self.assertEqual(len(tmp), 1)
        path, flags, mode = tmp[0]
        self.assertEqual(mode, 0o600)
        self.assertTrue(flags & os.O_EXCL)
        self.assertEqual(os.path.dirname(path), self.persist)
        self.assertTrue(path.endswith(".tmp"))
        self.assertEqual(renames, [(path, self.key)])

    def test_a_key_is_not_replaced(self):
        first, _h = self.create()
        status, ans = self.post({"action": "create"})
        self.assertEqual(status, 409)
        self.assertIn("Remove it first", ans["error"])
        self.assertNotIn(first["key"], json.dumps(ans))
        self.assertEqual(self.read(self.key), (first["key"] + "\n").encode())
        self.assertEqual(self.restart.call_count, 1)

    def test_two_at_once_write_one(self):
        real = self.s._write_atomic

        def slow(*a, **kw):
            time.sleep(0.5)
            return real(*a, **kw)

        self.patch(self.s, "_write_atomic", slow)
        out = []
        threads = [threading.Thread(target=lambda: out.append(self.post({"action": "create"})))
                   for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
        self.assertEqual(sorted(st for st, _a in out), [200, 409])
        key = [a for st, a in out if st == 200][0]["key"]
        self.assertEqual(self.read(self.key), (key + "\n").encode())

    def test_each_key_is_new(self):
        a, _h = self.create()
        self.post({"action": "remove", "confirm": True})
        b, _h = self.create()
        self.assertNotEqual(a["key"], b["key"])

    def test_failed_write(self):
        with mock.patch.object(self.s.os, "fsync", mock.MagicMock(side_effect=OSError(28, "No space left"))):
            status, ans = self.post({"action": "create"})
        self.assertEqual((status, ans), (500, {"error": "The key could not be saved."}))
        self.assertEqual(self.files(), [])
        self.restart.assert_not_called()

    def test_voice_not_running(self):
        self.restart.return_value = False
        ans, _h = self.create()
        self.assertFalse(ans["restarting"])
        self.assertIn("when it next starts", ans["message"])


class Secret(Page):
    def ha(self):
        conns = {"voice_peers": [], "music_servers": [], "voice_port": 6053, "btproxy_peers": []}
        self.patch(self.s.system, "connections", mock.MagicMock(return_value=conns))
        self.patch(self.s.system, "apps", mock.MagicMock(return_value={"apps": []}))
        self.patch(self.s.services, "snapshot", mock.MagicMock(return_value={"services": []}))
        self.patch(self.s.netcfg, "wifi_status", mock.MagicMock(return_value={}))
        self.patch(self.s, "pending_state", lambda: None)
        self.patch(self.s, "music_state", lambda: {})
        self.patch(self.s, "btproxy_state", lambda: {})
        status, _h, raw = self.request("GET", "/api/homeassistant")
        self.assertEqual(status, 200)
        return raw

    def test_only_the_create_answer_carries_it(self):
        self.assertEqual(json.loads(self.ha())["voice"]["encryption"], {"key": False, "require": False})
        ans, _h = self.create()
        key = ans["key"].encode()
        first = len(self.answers)
        raw = self.ha()
        self.assertEqual(json.loads(raw)["voice"]["encryption"], {"key": True, "require": False})
        self.post({"action": "create"})
        self.post({"action": "require", "on": True, "confirm": True})
        self.post({"action": "require", "on": True, "confirm": True})
        self.post({"action": "require", "on": False})
        self.post({"action": "show"})
        self.request("GET", "/api/encryption")
        self.request("GET", "/api/encryption/key")
        self.post({"action": "remove", "confirm": True})
        self.ha()
        later = self.answers[first:]
        self.assertEqual(len(later), 10)
        for raw in later:
            self.assertNotIn(key, raw)
        # Not in any log line either: the request log has the request line
        # only, and nothing else logs it.
        self.assertTrue(self.log)
        for line in self.log:
            self.assertNotIn(key.decode(), line)

    def test_no_route_shows_it(self):
        ans, _h = self.create()
        for path in ("/api/encryption", "/api/encryption/key", "/api/encryption?show=1"):
            status, _h, raw = self.request("GET", path)
            self.assertNotEqual(status, 200, path)
            self.assertNotIn(ans["key"].encode(), raw)
        # Nothing reads the file back.
        src = SETTINGS.read_text(encoding="utf-8")
        self.assertNotRegex(src, r"open\(\s*ENCRYPTION_KEY_FILE")
        self.assertNotRegex(src, r"_read_line\(\s*ENCRYPTION_KEY_FILE")


class Require(Page):
    def test_needs_confirm_and_a_key(self):
        status, ans = self.post({"action": "require", "on": True})
        self.assertEqual(status, 400)
        status, ans = self.post({"action": "require", "on": True, "confirm": "yes"})
        self.assertEqual(status, 400)
        status, ans = self.post({"action": "require", "on": True, "confirm": True})
        self.assertEqual((status, ans), (409, {"error": "Create a key first."}))
        self.assertEqual(self.files(), [])
        self.restart.assert_not_called()

    def test_on_and_off(self):
        self.create()
        status, ans = self.post({"action": "require", "on": True, "confirm": True})
        self.assertEqual(status, 200)
        self.assertEqual(ans["encryption"], {"key": True, "require": True})
        self.assertEqual(self.read(self.flag), b"1\n")
        self.assertEqual(self.restart.call_count, 2)
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(os.stat(self.flag).st_mode), 0o644)
        status, ans = self.post({"action": "require", "on": True, "confirm": True})
        self.assertEqual((status, ans["message"], ans["restarting"]), (200, "Nothing changed.", False))
        self.assertEqual(self.restart.call_count, 2)
        status, ans = self.post({"action": "require", "on": False})
        self.assertEqual(status, 200)
        self.assertEqual(ans["encryption"], {"key": True, "require": False})
        self.assertFalse(os.path.exists(self.flag))
        self.assertEqual(self.restart.call_count, 3)

    def test_on_must_be_a_bool(self):
        self.create()
        for on in ("true", 1, 0, None, "on", [True], {"x": 1}):
            status, _ans = self.post({"action": "require", "on": on, "confirm": True})
            self.assertEqual(status, 400, repr(on))
        self.assertFalse(os.path.exists(self.flag))


class Remove(Page):
    def test_needs_confirm(self):
        self.create()
        self.post({"action": "require", "on": True, "confirm": True})
        for body in ({"action": "remove"}, {"action": "remove", "confirm": 1},
                     {"action": "remove", "confirm": "true"}):
            status, _ans = self.post(body)
            self.assertEqual(status, 400, body)
        self.assertEqual(self.files(), ["encryption.key", "voice-require-encryption"])

    def test_removes_both_flag_first(self):
        self.create()
        self.post({"action": "require", "on": True, "confirm": True})
        removed = []
        real = os.unlink

        def spy(path, *a, **kw):
            removed.append(os.path.basename(os.fspath(path)))
            return real(path, *a, **kw)

        with mock.patch.object(self.s.os, "unlink", spy):
            status, ans = self.post({"action": "remove", "confirm": True})
        self.assertEqual(status, 200)
        self.assertEqual(removed, ["voice-require-encryption", "encryption.key"])
        self.assertEqual(ans["encryption"], {"key": False, "require": False})
        self.assertEqual(self.files(), [])
        self.assertEqual(self.restart.call_count, 3)
        status, ans = self.post({"action": "remove", "confirm": True})
        self.assertEqual((status, ans["message"], ans["restarting"]), (200, "No key was set.", False))
        self.assertEqual(self.restart.call_count, 3)

    def test_a_flag_left_without_a_key_is_removed(self):
        with open(self.flag, "w") as f:
            f.write("1\n")
        status, ans = self.post({"action": "remove", "confirm": True})
        self.assertEqual(status, 200)
        self.assertEqual(self.files(), [])


class Unknown(Page):
    def test_anything_else_is_refused(self):
        self.create()
        before = self.read(self.key)
        for body in ({"action": "show"}, {"action": "read"}, {"action": "Create"}, {"action": "create "},
                     {"action": ""}, {"action": None}, {"action": ["create"]}, {"action": {"a": 1}},
                     {}, [], "create", 1):
            status, ans = self.post(body)
            self.assertEqual((status, ans), (400, {"error": "unknown action"}), repr(body))
        self.assertEqual(self.read(self.key), before)
        self.assertEqual(self.restart.call_count, 1)


class VoiceRestart(unittest.TestCase):
    """biscuit_services.restart_voice: one fixed command."""

    def setUp(self):
        spec = importlib.util.spec_from_file_location("biscuit_services_encryption", SERVICES)
        self.svc = svc = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(svc)
        root = Path(tmpdir(self))
        (root / "biscuit-voice-assistant").write_text("#!/sbin/openrc-run\n", encoding="utf-8")
        svc.INIT_D = root
        self.running = {"biscuit-voice-assistant"}
        svc.running_services = lambda: set(self.running)
        self.calls = []

        def run(argv, **kw):
            self.calls.append((list(argv), kw))
            return mock.MagicMock(returncode=0)

        p = mock.patch.object(svc.subprocess, "run", run)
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
        self.assertTrue(self.svc.restart_voice())
        self.settle()
        self.assertEqual(len(self.calls), 1)
        argv, kw = self.calls[0]
        self.assertEqual(argv, ["rc-service", "--ifstarted", "biscuit-voice-assistant", "restart"])
        self.assertTrue(kw.get("start_new_session"))

    def test_not_running(self):
        self.running = set()
        self.assertFalse(self.svc.restart_voice())
        time.sleep(0.05)
        self.assertEqual(self.calls, [])

    def test_fixed_words(self):
        self.assertEqual(self.svc.SETTINGS_RESTARTS, {"player": "sendspin", "voice": "voice"})
        for action in ("biscuit-voice-assistant", "voice; reboot", "Voice"):
            with self.assertRaises(ValueError):
                self.svc.restart_for_settings(action)


class Reset(unittest.TestCase):
    def test_a_network_reset_takes_both(self):
        rows = []
        for line in RESET_CONF.read_text(encoding="utf-8").splitlines():
            if line.strip() and not line.startswith("#"):
                parts = line.split(None, 2)
                rows.append((parts[0], parts[1]))
        self.assertIn(("network", "encryption.key"), rows)
        self.assertIn(("network", "voice-require-encryption"), rows)


def page():
    src = SETTINGS.read_text(encoding="utf-8")
    m = re.search(r'^PAGE = r"""(.*?)^"""', src, re.S | re.M)
    assert m, "no PAGE in biscuit-settings.py"
    return m.group(1)


def function(html, name):
    m = re.search(r"^(async )?function %s\(" % re.escape(name), html, re.M)
    assert m, "no function %s" % name
    return html[m.start():html.index("\n}\n", m.start()) + 3]


def esc_def(html):
    m = re.search(r"^const esc = .*?\}\[c\]\)\);\n", html, re.S | re.M)
    assert m, "no esc() in the page"
    return m.group(0)


FLOW = r'''
const OUT = [];
let ASK = true, ANSWER = null, FAIL = null;
async function api(path, body) {
  OUT.push(["api", path, body]);
  if (FAIL) throw new Error(FAIL);
  return ANSWER;
}
function toast(msg, bad) { OUT.push(["toast", msg, !!bad]); }
async function confirmDialog(title, text, okLabel, destructive) {
  OUT.push(["confirm", title, text, okLabel, !!destructive]);
  return ASK;
}
async function textModal(opts) { OUT.push(["modal", opts.title, opts.value, opts.text]); }
function reload() { OUT.push(["reload"]); }
/* FUNCTIONS */
(async () => {
  const res = {};
  const run = async (name, fn, ask, answer, fail) => {
    OUT.length = 0; ASK = ask; ANSWER = answer; FAIL = fail || null;
    const input = { checked: true };
    await fn(input);
    res[name] = { out: OUT.slice(), checked: input.checked };
  };
  const KEY = "QUJDREVGR0hJSktMTU5PUFFSU1RVVldYWVowMTIzNDU=";
  await run("create", () => encryptionCreate(), true, { key: KEY, message: "Key created. <b>x</b>" });
  await run("createNo", () => encryptionCreate(), false, null);
  await run("createFail", () => encryptionCreate(), true, null, "This Echo has a key already.");
  await run("requireOn", (i) => encryptionRequire(true, i), true, { message: "Encryption required." });
  await run("requireNo", (i) => encryptionRequire(true, i), false, null);
  await run("requireOff", (i) => encryptionRequire(false, i), true, { message: "Off." });
  await run("remove", () => encryptionRemove(), true, { message: "Key removed." });
  await run("removeNo", () => encryptionRemove(), false, null);
  process.stdout.write(JSON.stringify(res));
})().catch((e) => { process.stderr.write(String(e && e.stack || e)); process.exit(1); });
'''


class PageText(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = page()
        start = cls.html.index("/* The voice assistant's encrypted connection (N-1).")
        cls.enc = cls.html[start:cls.html.index('PAGES["homeassistant"] = async function', start)]
        cls.ha = cls.html[cls.html.index('PAGES["homeassistant"] = async function'):]
        cls.ha = cls.ha[:cls.ha.index("\n};\n")]

    def test_group_and_words(self):
        self.assertIn('group("Encrypted connection"', self.enc)
        plain = re.search(r"^const ENCRYPTION_PLAIN = (.*?);\n", self.enc, re.S | re.M).group(1)
        self.assertIn("plain HTTP", plain)
        self.assertEqual(plain.count(". "), 0)          # one sentence
        # The group's text says what Home Assistant does (the voice lane's
        # check, section 4), then the plain-HTTP sentence.
        ha = re.search(r"^const ENCRYPTION_HA = (.*?);\n", self.enc, re.S | re.M).group(1)
        ha = "".join(re.findall(r'"([^"]*)"', ha))
        self.assertEqual(ha, (
            "With Require off, Home Assistant does not ask an existing entry for the key, "
            "and anything on the network can still connect without it. With Require on, connections "
            "without the key are refused and Home Assistant asks for the key. After Remove key and "
            "Create key, Home Assistant asks for the new key only when Require is on; with it off, it "
            "offers to stop using a key. "))
        self.assertIn("boxed(rows), ENCRYPTION_HA + ENCRYPTION_PLAIN);", self.enc)
        self.assertNotIn("entry then needs the new key", self.enc)
        for text in ('"Create key"', '"Remove key"', '"Require encryption"', "stop working",
                     "Shown this once", "Not shown again", "Remove key and Create key"):
            self.assertIn(text, self.enc, text)
        self.assertNotIn("Show key", self.html)
        self.assertIn("blocks.push(encryptionGroup(v.encryption || {}));", self.ha)
        self.assertIn('"Encrypted connection", "homeassistant"', self.html)

    def test_requests(self):
        self.assertEqual(set(re.findall(r'action:\s*"([a-z_]+)"', self.enc)), {"create", "require", "remove"})
        self.assertEqual(set(re.findall(r'api\("(/api/[a-z/]+)"', self.enc)), {"/api/encryption"})
        self.assertIn('{ action: "require", on: true, confirm: true }', self.enc)
        self.assertIn('{ action: "remove", confirm: true }', self.enc)
        # The key is put in the box's value, never into the page's HTML.
        self.assertIn("value: r.key", self.enc)
        self.assertEqual(self.enc.count("r.key"), 2)
        self.assertNotIn("localStorage", self.enc)
        self.assertNotIn("sessionStorage", self.enc)

    def test_flows(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")
        fns = "".join(function(self.html, n) for n in (
            "encryptionSend", "encryptionCreate", "encryptionRequire", "encryptionRemove"))
        plain = re.search(r"^const ENCRYPTION_PLAIN = .*?;\n", self.html, re.S | re.M).group(0)
        js = '"use strict";\n' + esc_def(self.html) + FLOW.replace("/* FUNCTIONS */", plain + fns, 1)
        d = tempfile.mkdtemp(prefix="settings-encryption-js-", dir=os.environ.get("BISCUIT_TEST_TMP"))
        self.addCleanup(shutil.rmtree, d, True)
        path = os.path.join(d, "flow.js")
        with open(path, "w", encoding="utf-8") as f:
            f.write(js)
        run = subprocess.run([node, path], capture_output=True, text=True, timeout=60)
        self.assertEqual(run.returncode, 0, run.stderr)
        o = json.loads(run.stdout)
        kinds = lambda name: [x[0] for x in o[name]["out"]]
        c = o["create"]["out"]
        self.assertEqual(kinds("create"), ["confirm", "api", "modal", "reload"])
        self.assertIn("plain HTTP", c[0][2])
        self.assertEqual(c[1][1:], ["/api/encryption", {"action": "create"}])
        self.assertEqual(c[2][1:3], ["Encryption key", "QUJDREVGR0hJSktMTU5PUFFSU1RVVldYWVowMTIzNDU="])
        self.assertIn("&lt;b&gt;", c[2][3])
        self.assertEqual(kinds("createNo"), ["confirm"])
        self.assertEqual(kinds("createFail"), ["confirm", "api", "toast", "reload"])
        self.assertTrue(o["createFail"]["out"][2][2])
        r = o["requireOn"]["out"]
        self.assertEqual(kinds("requireOn"), ["confirm", "api", "toast", "reload"])
        self.assertIn("stop working", r[0][2])
        self.assertTrue(r[0][4])                       # shown as destructive
        self.assertEqual(r[1][2], {"action": "require", "on": True, "confirm": True})
        # Cancel: nothing sent, and the switch goes back.
        self.assertEqual(kinds("requireNo"), ["confirm"])
        self.assertFalse(o["requireNo"]["checked"])
        self.assertEqual(kinds("requireOff"), ["api", "toast", "reload"])
        self.assertEqual(o["requireOff"]["out"][0][2], {"action": "require", "on": False})
        self.assertEqual(kinds("remove"), ["confirm", "api", "toast", "reload"])
        self.assertEqual(o["remove"]["out"][1][2], {"action": "remove", "confirm": True})
        self.assertEqual(kinds("removeNo"), ["confirm"])


if __name__ == "__main__":
    unittest.main()
