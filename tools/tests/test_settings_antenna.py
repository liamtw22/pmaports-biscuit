#!/usr/bin/env python3
"""The Antenna group of the settings page's Wi-Fi page (device-amazon-biscuit
biscuit-settings.py, GET and POST /api/antenna; A-1).

The routes refuse when signed out. A request names an action and a choice,
which are only looked up in ANTENNA_VERBS: the helper is run as
/usr/libexec/biscuit-antenna with exactly "try a|b|off", "set a|b|off|auto",
"keep" or "revert", and nothing else from the request reaches it; any other
action or choice is refused with 400 and runs nothing. "set" is refused
while a Wi-Fi change runs or waits (the page's own check; the helper refuses
"try" then). One antenna action at a time; a helper that does not answer
within the limit is ended (with its process group, POSIX) and answered 504;
a missing helper is 404 and the state says it is not there; exit 1 (not
done) and 3 (refused) are 409 with the helper's line. The state takes only
the known keys of "biscuit-antenna status" with known values. The page
offers the four choices, sets A and Automatic at once, tries B and "not
selected" behind a dialog that says the change undoes itself in 90 seconds,
shows Keep and Undo while a trial lives, and under Automatic says which
antenna is in use and what was last found (the choice flow runs in node when
it is installed).

The helper is a stand-in: a Python script run in its place (the page's
subprocess.Popen is wrapped, so the page's own _run_fixed and the exact
argument list are what is tested), and on POSIX also a sh script run as the
helper itself. The page is imported with importlib from its source file, so
its __main__ block does not run; the device modules it imports are
stand-ins (as in test_settings_lock.py), and the HTTP cases serve its own
Handler on 127.0.0.1 with a real session. Temporary files go to
BISCUIT_TEST_TMP when it is set. Standard library only. Run from the
repository root:

    python3 -I -B tools/tests/test_settings_antenna.py -v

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
REAL_POPEN = subprocess.Popen
DEVICE_MODULES = ("biscuit_ring_config", "biscuit_services", "biscuit_system",
                  "biscuit_eq")
_MOD = {}

# The stand-in helper: its arguments go to STUB_DIR/calls, one call a line
# (JSON); what it prints, its exit status and a delay are read from
# STUB_DIR/conf.json by verb.
STUB = r'''
import json, os, sys, time
d = os.environ["STUB_DIR"]
with open(os.path.join(d, "calls"), "a", encoding="utf-8") as f:
    f.write(json.dumps(sys.argv[1:]) + "\n")
with open(os.path.join(d, "conf.json"), encoding="utf-8") as f:
    conf = json.load(f)
verb = sys.argv[1] if len(sys.argv) > 1 else ""
c = conf.get(verb, {})
time.sleep(c.get("sleep", 0))
sys.stdout.buffer.write(c.get("out", "").encode())
sys.stdout.buffer.flush()
sys.exit(c.get("rc", 0))
'''

STATUS = ("setting=a\nsetting_file=ok\napplied=a\napplied_at=123\nchip=gpiochip0\n"
          "holder=running\nheld=yes\ntrial=none\nboot_count=1\nboot_limit=3\ntools=ok\n"
          "last=antenna: applied a\nroam_5g=unreadable\n")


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
        spec = real_spec("biscuit_settings_antenna", SETTINGS)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    _MOD["mod"] = mod
    return mod


def tmpdir(test):
    path = tempfile.mkdtemp(prefix="settings-antenna-", dir=os.environ.get("BISCUIT_TEST_TMP"))
    test.addCleanup(shutil.rmtree, path, True)
    return path


class Page(unittest.TestCase):
    """The page's own Handler on 127.0.0.1, with a session of its own, and
    the stand-in helper in the real one's place."""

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
        self.refusal = self.patch(s.netcfg, "wifi_change_refusal", mock.MagicMock(return_value=None))
        self.run = self.patch(s.subprocess, "run", mock.MagicMock(side_effect=AssertionError("run")))
        # The helper: a file that exists where the page looks for it, run
        # as the stand-in script by the wrapped Popen.
        self.helper = os.path.join(self.tmp, "biscuit-antenna")
        with open(self.helper, "w", encoding="utf-8") as f:
            f.write("not run\n")
        self.patch(s, "ANTENNA_HELPER", self.helper)
        self.stub = os.path.join(self.tmp, "stub.py")
        with open(self.stub, "w", encoding="utf-8") as f:
            f.write(STUB)
        self.spawned = []

        def popen(argv, **kw):
            argv = list(argv)
            self.spawned.append(argv)
            if argv and argv[0] == self.helper and os.path.isfile(self.helper):
                argv = [sys.executable, "-I", "-B", self.stub] + argv[1:]
            return REAL_POPEN(argv, **kw)

        self.popen = self.patch(s.subprocess, "Popen", mock.MagicMock(side_effect=popen))
        p = mock.patch.dict(os.environ, {"STUB_DIR": self.tmp})
        p.start()
        self.addCleanup(p.stop)
        self.conf({})

        class Server(socketserver.ThreadingTCPServer):
            daemon_threads = True
            allow_reuse_address = True

        self.srv = Server(("127.0.0.1", 0), s.Handler)
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.token = s.new_session("owner", "127.0.0.1")
        self.addCleanup(s._sessions.pop, self.token, None)

    def patch(self, obj, name, value):
        p = mock.patch.object(obj, name, value)
        started = p.start()
        self.addCleanup(p.stop)
        return started

    def conf(self, by_verb, status=STATUS):
        c = {"status": {"out": status}}
        c.update(by_verb)
        with open(os.path.join(self.tmp, "conf.json"), "w", encoding="utf-8") as f:
            json.dump(c, f)

    def calls(self):
        try:
            with open(os.path.join(self.tmp, "calls"), encoding="utf-8") as f:
                return [json.loads(line) for line in f]
        except OSError:
            return []

    def forget_calls(self):
        try:
            os.remove(os.path.join(self.tmp, "calls"))
        except FileNotFoundError:
            pass

    def actions(self):
        """The helper calls other than status."""
        return [c for c in self.calls() if c != ["status"]]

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
        status, _headers, raw = self.request("GET", path, **kw)
        return status, json.loads(raw.decode() or "null")

    def post(self, path, body, **kw):
        status, _headers, raw = self.request("POST", path, body, **kw)
        return status, json.loads(raw.decode() or "null")


class Gate(Page):
    def test_signed_out_is_refused(self):
        for method, body in (("GET", None), ("POST", {"action": "try", "choice": "b"}),
                             ("POST", {"action": "set", "choice": "off"})):
            status, _h, raw = self.request(method, "/api/antenna", body, signed_in=False)
            self.assertEqual(status, 401, method)
            self.assertNotIn(b"setting", raw)
        self.assertEqual(self.spawned, [])
        self.assertEqual(self.calls(), [])


class Verbs(Page):
    def test_each_action_runs_its_fixed_arguments(self):
        cases = [({"action": "try", "choice": "a"}, ["try", "a"]),
                 ({"action": "try", "choice": "b"}, ["try", "b"]),
                 ({"action": "try", "choice": "off"}, ["try", "off"]),
                 ({"action": "set", "choice": "a"}, ["set", "a"]),
                 ({"action": "set", "choice": "b"}, ["set", "b"]),
                 ({"action": "set", "choice": "off"}, ["set", "off"]),
                 ({"action": "set", "choice": "auto"}, ["set", "auto"]),
                 ({"action": "keep"}, ["keep"]),
                 ({"action": "revert"}, ["revert"]),
                 # What else a request carries goes nowhere.
                 ({"action": "keep", "choice": "$(reboot)"}, ["keep"]),
                 ({"action": "revert", "choice": "b", "args": ["boot-ok"]}, ["revert"]),
                 ({"action": "try", "choice": "b", "extra": "; reboot"}, ["try", "b"])]
        for body, args in cases:
            self.spawned.clear()
            self.forget_calls()
            status, ans = self.post("/api/antenna", body)
            self.assertEqual(status, 200, (body, ans))
            self.assertTrue(ans["ok"])
            self.assertEqual(self.spawned[0], [self.helper] + args, body)
            self.assertEqual(self.calls(), [args, ["status"]], body)
            # The answer carries the state as status reads it.
            self.assertEqual(ans["setting"], "a")
        self.run.assert_not_called()

    def test_anything_else_is_refused_and_runs_nothing(self):
        bad = [{"action": "try", "choice": "c"}, {"action": "try"}, {"action": "set"},
               {"action": "try", "choice": "A"}, {"action": "try", "choice": "B"},
               {"action": "try", "choice": " b"}, {"action": "try", "choice": "b\n"},
               {"action": "try", "choice": "a; reboot"}, {"action": "set", "choice": "$(reboot)"},
               {"action": "set", "choice": ["a"]}, {"action": "set", "choice": {"a": 1}},
               {"action": "try", "choice": None}, {"action": "try", "choice": 1},
               {"action": "try", "choice": "auto"}, {"action": "set", "choice": "AUTO"},
               {"action": "pick", "choice": "a"}, {"action": "wifi-busy"},
               {"action": "apply"}, {"action": "status"}, {"action": "boot-ok"},
               {"action": "trial-watch"}, {"action": "keep "}, {"action": "Keep"},
               {"action": ["keep"]}, {"action": None}, {"action": 1}, {"choice": "a"}, {},
               [], "keep", ["try", "b"], None]
        for body in bad:
            status, ans = self.post("/api/antenna", body if body is not None else b"null")
            self.assertEqual(status, 400, repr(body))
            self.assertEqual(ans, {"error": "unknown antenna action"}, repr(body))
        self.assertEqual(self.spawned, [])
        self.assertEqual(self.calls(), [])

    def test_the_verb_table_is_the_helpers(self):
        verbs = self.s.ANTENNA_VERBS
        self.assertEqual(sorted(verbs.values()),
                         sorted([("try", "a"), ("try", "b"), ("try", "off"), ("set", "a"),
                                 ("set", "b"), ("set", "off"), ("set", "auto"), ("keep",),
                                 ("revert",)]))
        src = SETTINGS.read_text(encoding="utf-8")
        self.assertIn('ANTENNA_HELPER = "/usr/libexec/biscuit-antenna"', src)
        self.assertEqual(self.s.ANTENNA_TIMEOUT, 30)


class Answers(Page):
    def test_not_done_and_refused_are_409_with_the_line(self):
        self.conf({"keep": {"out": "antenna: no trial to keep\n", "rc": 1},
                   "try": {"out": "antenna: refused (a Wi-Fi change is running or waiting)\n", "rc": 3},
                   "set": {"out": "", "rc": 1},
                   "revert": {"out": "antenna: back to a failed (gpioset failed, status 1)\n", "rc": 1}})
        for body, error in (
                ({"action": "keep"}, "Antenna: no trial to keep"),
                ({"action": "try", "choice": "b"}, "Antenna: refused (a Wi-Fi change is running or waiting)"),
                ({"action": "set", "choice": "b"}, "Antenna: the helper failed (status 1)"),
                ({"action": "revert"}, "Antenna: back to a failed (gpioset failed, status 1)")):
            status, ans = self.post("/api/antenna", body)
            self.assertEqual((status, ans), (409, {"error": error}), body)

    def test_done_answers_the_line_and_the_state(self):
        self.conf({"try": {"out": "antenna: trying b for 90 s; back to a unless kept\n"}},
                  status=STATUS.replace("trial=none", "trial=b\ntrial_previous=a\ntrial_left=88"))
        status, ans = self.post("/api/antenna", {"action": "try", "choice": "b"})
        self.assertEqual(status, 200)
        self.assertEqual(ans["message"], "trying b for 90 s; back to a unless kept")
        self.assertEqual((ans["trial"], ans["trial_previous"], ans["trial_left"]), ("b", "a", 88))

    def test_time_limit(self):
        self.patch(self.s, "ANTENNA_TIMEOUT", 1)
        self.conf({"set": {"out": "antenna: applied b\n", "sleep": 30}})
        t0 = time.monotonic()
        status, ans = self.post("/api/antenna", {"action": "set", "choice": "b"})
        self.assertEqual(status, 504)
        self.assertIn("did not answer in time", ans["error"])
        self.assertLess(time.monotonic() - t0, 10)
        # The lock is free again.
        self.conf({})
        status, _ans = self.post("/api/antenna", {"action": "keep"})
        self.assertEqual(status, 200)

    def test_missing_helper(self):
        os.remove(self.helper)
        status, st = self.get("/api/antenna")
        self.assertEqual((status, st), (200, {"available": False, "_release": {"name": "v1.1", "build": "1-r1"}}))
        status, ans = self.post("/api/antenna", {"action": "keep"})
        self.assertEqual(status, 404)
        self.assertIn("no antenna switch helper", ans["error"])

    def test_one_action_at_a_time(self):
        self.conf({"try": {"out": "antenna: trying b for 90 s; back to a unless kept\n", "sleep": 2}})
        first = {}

        def go():
            first["answer"] = self.post("/api/antenna", {"action": "try", "choice": "b"})

        t = threading.Thread(target=go)
        t.start()
        deadline = time.monotonic() + 10
        while not self.spawned and time.monotonic() < deadline:
            time.sleep(0.02)
        status, ans = self.post("/api/antenna", {"action": "revert"})
        self.assertEqual((status, ans), (409, {"error": "Another antenna change is still running."}))
        t.join(30)
        self.assertEqual(first["answer"][0], 200)
        self.assertEqual(self.actions(), [["try", "b"]])
        status, _ans = self.post("/api/antenna", {"action": "revert"})
        self.assertEqual(status, 200)

    def test_time_limit_ends_the_whole_group(self):
        """The helper run as itself (no stand-in Popen), and a child of it
        that keeps its output open is ended with it."""
        if os.name != "posix":
            self.skipTest("process groups and a sh helper are POSIX")
        self.patch(self.s.subprocess, "Popen", REAL_POPEN)
        pidfile = os.path.join(self.tmp, "child.pid")
        argsfile = os.path.join(self.tmp, "args")
        with open(self.helper, "w", encoding="utf-8") as f:
            f.write("#!/bin/sh\nprintf '%%s\\n' \"$@\" > '%s'\nsleep 60 &\necho $! > '%s'\nsleep 60\n"
                    % (argsfile, pidfile))
        os.chmod(self.helper, 0o755)
        self.patch(self.s, "ANTENNA_TIMEOUT", 1)
        t0 = time.monotonic()
        status, _ans = self.post("/api/antenna", {"action": "try", "choice": "off", "x": "$(id)"})
        self.assertEqual(status, 504)
        self.assertLess(time.monotonic() - t0, 10)
        with open(argsfile) as f:
            self.assertEqual(f.read(), "try\noff\n")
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
            self.fail("the helper's child outlived the limit")


class Busy(Page):
    def test_set_waits_for_a_wifi_change(self):
        for code in ("busy", "trial", "setup", "change_pending", "restart_needed"):
            self.refusal.return_value = {"code": code, "message": "Wait: " + code}
            status, ans = self.post("/api/antenna", {"action": "set", "choice": "b"})
            self.assertEqual((status, ans), (409, {"error": "Wait: " + code}))
            self.refusal.assert_called_with(plain=True)
        self.assertEqual(self.spawned, [])

    def test_other_refusals_do_not_stop_it(self):
        # "antenna" is the helper's own trial (set ends it); no_wifi says
        # nothing of a change.
        for code in ("antenna", "no_wifi"):
            self.refusal.return_value = {"code": code, "message": code}
            status, _ans = self.post("/api/antenna", {"action": "set", "choice": "a"})
            self.assertEqual(status, 200, code)
        self.refusal.side_effect = RuntimeError("cannot read")
        status, _ans = self.post("/api/antenna", {"action": "set", "choice": "a"})
        self.assertEqual(status, 200)
        self.assertEqual(self.actions(), [["set", "a"]] * 3)

    def test_try_is_left_to_the_helper(self):
        """The helper reads the Wi-Fi marks itself for a trial, and refuses
        with 3."""
        self.refusal.return_value = {"code": "busy", "message": "busy"}
        self.conf({"try": {"out": "antenna: refused (a Wi-Fi change is running or waiting)\n", "rc": 3}})
        status, ans = self.post("/api/antenna", {"action": "try", "choice": "b"})
        self.assertEqual(status, 409)
        self.assertIn("refused", ans["error"])
        self.assertEqual(self.actions(), [["try", "b"]])


class State(Page):
    def test_only_known_keys_and_values(self):
        self.conf({}, status=(
            "setting=b\nsetting_file=ok\napplied=b\napplied_at=123\nchip=gpiochip0\n"
            "holder=running\nheld=yes\ntrial=off\ntrial_previous=b\ntrial_left=42\n"
            "boot_count=1\nboot_limit=3\ntools=ok\nlast=antenna: trying off for 90 s; back to b unless kept\n"
            "roam_5g=-65,-72,-78,25,20,20\n"
            "setting=$(reboot)\napplied=c\napplied_at=12a\ntrial_left=-1\nboot_count=99999999999\n"
            "evil=1\nno equals sign\n=x\nlast2=y\n"))
        status, st = self.get("/api/antenna")
        self.assertEqual(status, 200)
        st.pop("_release")
        self.assertEqual(st, {
            "available": True, "setting": "b", "setting_file": "ok", "applied": "b", "applied_at": 123,
            "holder": "running", "held": "yes", "trial": "off", "trial_previous": "b", "trial_left": 42,
            "boot_count": 1, "boot_limit": 3, "tools": "ok",
            "last": "antenna: trying off for 90 s; back to b unless kept"})
        self.assertEqual(self.calls(), [["status"]])

    def test_the_automatic_choices_keys(self):
        self.conf({}, status=(
            "setting=auto\napplied=b\ntrial=none\ntrial_previous=auto\nauto=watching\nauto_signal=-73\n"
            "auto_hold=sound\nauto_looks=2\nauto_result=no_gain\nauto_ago=60\n"))
        _status, st = self.get("/api/antenna")
        st.pop("_release")
        # The page shows no more of it than this; the rest is for a report.
        self.assertEqual(st, {"available": True, "setting": "auto", "applied": "b", "trial": "none",
                              "trial_previous": "auto", "auto": "watching", "auto_result": "no_gain",
                              "auto_ago": 60})
        self.conf({}, status="setting=auto\nauto=$(id)\nauto_result=x\nauto_ago=-1\n")
        _status, st = self.get("/api/antenna")
        st.pop("_release")
        self.assertEqual(st, {"available": True, "setting": "auto"})

    def test_status_failed(self):
        self.conf({"status": {"out": "", "rc": 1}})
        status, st = self.get("/api/antenna")
        self.assertEqual(status, 200)
        self.assertTrue(st["available"])
        self.assertIn("could not be read", st["error"])

    def test_long_last_line_is_cut(self):
        self.conf({}, status="setting=a\nlast=" + "x" * 500 + "\n")
        _status, st = self.get("/api/antenna")
        self.assertEqual(st["last"], "x" * 200)


def page():
    src = SETTINGS.read_text(encoding="utf-8")
    m = re.search(r'^PAGE = r"""(.*?)^"""', src, re.S | re.M)
    assert m, "no PAGE in biscuit-settings.py"
    return m.group(1)


def section(html, start, end):
    i = html.index(start)
    return html[i:html.index(end, i)]


def antenna_section(html):
    return section(html, " * Antenna (a group of the Wi-Fi page)\n", " * Wi-Fi\n")


def esc_def(html):
    m = re.search(r"^const esc = .*?\}\[c\]\)\);\n", html, re.S | re.M)
    assert m, "no esc() in the page"
    return m.group(0)


FLOW = r'''
const OUT = [];
const ASK = { answer: true };
let FAIL = null;
async function api(path, body) {
  OUT.push({ kind: "api", path, body: body || null });
  if (FAIL) throw new Error(FAIL);
  return { ok: true };
}
function toast(msg, bad) { OUT.push({ kind: "toast", msg, bad: !!bad }); }
async function confirmDialog(title, text, okLabel) {
  OUT.push({ kind: "confirm", title, text, okLabel });
  return ASK.answer;
}
function reload() { OUT.push({ kind: "reload" }); }
/* SECTION */
(async () => {
  const res = {};
  const sel = () => ({ disabled: false });
  const run = async (name, val, ant, answer, fail) => {
    OUT.length = 0; ASK.answer = answer; FAIL = fail || null;
    const s = sel();
    await antennaChoose(val, s, ant);
    res[name] = { out: OUT.slice(), disabled: s.disabled };
  };
  await run("a", "a", { setting: "b" }, true);
  await run("bYes", "b", { setting: "a" }, true);
  await run("bNo", "b", { setting: "a" }, false);
  await run("offYes", "off", { setting: "b" }, true);
  await run("same", "b", { setting: "b" }, true);
  await run("failed", "b", { setting: "a" }, true, "Antenna: refused (a Wi-Fi change is running or waiting)");
  await run("auto", "auto", { setting: "a" }, true);
  await run("bFromAuto", "b", { setting: "auto" }, true);
  const au = (more) => antennaNow(Object.assign({ setting: "auto", applied: "a", tools: "ok", auto: "watching",
                                                  auto_result: "none", last: "antenna: applied a (automatic)" }, more));
  res.now = {
    same: antennaNow({ setting: "a", applied: "a", tools: "ok" }),
    tools: antennaNow({ setting: "a", applied: "none", tools: "missing" }),
    guard: antennaNow({ setting: "a", applied: "none", tools: "ok",
                        last: "antenna: not selected (boot guard: <b>3</b>)" }),
    other: antennaNow({ setting: "a", applied: "b", tools: "ok" }),
    auNone: au({}),
    auChanged: au({ applied: "b", auto_result: "changed", auto_ago: 7200 }),
    auNoGain: au({ auto_result: "no_gain", auto_ago: 600 }),
    auUndone: au({ auto_result: "undone", auto_ago: 20 }),
    auLost: au({ auto_result: "lost", auto_ago: 172800 }),
    auUsed: au({ auto_result: "in_use", auto_ago: 20 }),
    auChecking: au({ applied: "b", auto: "checking" }),
    auStopped: au({ auto: "stopped", auto_result: "lost", auto_ago: 60 }),
    auEnded: au({ auto: "ended" }),
    auGuard: au({ applied: "none", auto: "none", last: "antenna: not selected (boot guard)" }),
  };
  process.stdout.write(JSON.stringify(res));
})().catch((e) => { process.stderr.write(String(e && e.stack || e)); process.exit(1); });
'''


class PageText(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = page()
        cls.ant = antenna_section(cls.html)
        cls.wifi = section(cls.html, " * Wi-Fi\n", " * Bluetooth")

    def test_four_choices(self):
        for value, label in (("auto", "Automatic (recommended)"), ("a", "Antenna A"), ("b", "Antenna B"),
                             ("off", "Not selected (as in version 1.0)")):
            self.assertIn('{ value: "%s", label: "%s" }' % (value, label), self.ant)

    def test_requests_are_the_routes_actions(self):
        self.assertEqual(set(re.findall(r'action:\s*"([a-z_]+)"', self.ant)), {"set", "try", "keep", "revert"})
        self.assertEqual(set(re.findall(r'api\("(/api/[a-z/]+)"', self.ant)), {"/api/antenna"})
        # The Wi-Fi section asks only /api/wifi (test_settings_wifi_page.py);
        # the group comes through the antenna section's functions.
        self.assertNotIn("/api/antenna", self.wifi)
        wifi_page = self.wifi[self.wifi.index('PAGES["wifi"] = async function'):]
        self.assertIn("antennaState()", wifi_page)
        self.assertEqual(wifi_page.count("antennaGroup(ant)"), 2)

    def test_words(self):
        for text in ("this page may stop answering", "by itself after ", " seconds unless you press Keep",
                     "wait two minutes and open it again", '"Keep"', '"Undo"', "On trial",
                     "Goes back to ", "ANTENNA_TRIAL_S = 90;"):
            self.assertIn(text, self.ant, text)
        self.assertIn('pollPage(() => api("/api/antenna")', self.ant)
        self.assertIn('"Wi-Fi antenna", "wifi"', self.html)

    def test_no_lookup_by_id(self):
        self.assertNotRegex(self.ant, r"\$\(\s*[\"']")

    def test_choice_flow(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")
        consts = "".join(re.search(r"^const %s = .*?;\n" % n, self.ant, re.S | re.M).group(0)
                         for n in ("ANTENNA_CHOICES", "ANTENNA_SHORT", "ANTENNA_TRIAL_S",
                                   "ANTENNA_AUTO_DID"))
        fns = ""
        for name in ("antennaSend", "antennaChoose", "antennaAgo", "antennaNow"):
            m = re.search(r"^(async )?function %s\(" % name, self.ant, re.M)
            fns += self.ant[m.start():self.ant.index("\n}\n", m.start()) + 3]
        js = '"use strict";\n' + esc_def(self.html) + FLOW.replace("/* SECTION */", consts + fns, 1)
        d = tempfile.mkdtemp(prefix="settings-antenna-js-", dir=os.environ.get("BISCUIT_TEST_TMP"))
        self.addCleanup(shutil.rmtree, d, True)
        path = os.path.join(d, "flow.js")
        with open(path, "w", encoding="utf-8") as f:
            f.write(js)
        run = subprocess.run([node, path], capture_output=True, text=True, timeout=60)
        self.assertEqual(run.returncode, 0, run.stderr)
        o = json.loads(run.stdout)
        kinds = lambda name: [x["kind"] for x in o[name]["out"]]
        # Antenna A: set at once, no dialog.
        self.assertEqual(kinds("a"), ["api", "toast", "reload"])
        self.assertEqual(o["a"]["out"][0]["body"], {"action": "set", "choice": "a"})
        # B: the dialog first, then a trial.
        self.assertEqual(kinds("bYes"), ["confirm", "api", "toast", "reload"])
        ask = o["bYes"]["out"][0]
        self.assertEqual((ask["title"], ask["okLabel"]), ("Try Antenna B?", "Try"))
        self.assertIn("goes back to Antenna A by itself after 90 seconds unless you press Keep", ask["text"])
        self.assertEqual(o["bYes"]["out"][1]["body"], {"action": "try", "choice": "b"})
        self.assertIn("Press Keep within 90 seconds", o["bYes"]["out"][2]["msg"])
        # Cancel sends nothing.
        self.assertEqual(kinds("bNo"), ["confirm", "reload"])
        self.assertTrue(o["bNo"]["disabled"])
        # Not selected: the same dialog, back to the saved choice.
        self.assertEqual(o["offYes"]["out"][0]["title"], "Try with no antenna selected?")
        self.assertIn("goes back to Antenna B by itself", o["offYes"]["out"][0]["text"])
        self.assertEqual(o["offYes"]["out"][1]["body"], {"action": "try", "choice": "off"})
        # The choice already saved: nothing.
        self.assertEqual(o["same"]["out"], [])
        # A refusal is shown as the helper's line.
        self.assertEqual(o["failed"]["out"][2], {"kind": "toast", "bad": True,
                         "msg": "Antenna: refused (a Wi-Fi change is running or waiting)"})
        now = o["now"]
        self.assertEqual(now["same"], "Which of the Echo's two Wi-Fi antennas the radio uses.")
        self.assertIn("tools are not on this Echo", now["tools"])
        self.assertEqual(now["guard"], "Not selected now. The switch said: not selected "
                                       "(boot guard: &lt;b&gt;3&lt;/b&gt;).")
        self.assertEqual(now["other"], "In use now: Antenna B.")
        # Automatic: set at once, no dialog, as Antenna A; a trial from it
        # goes back to it.
        self.assertEqual(kinds("auto"), ["api", "toast", "reload"])
        self.assertEqual(o["auto"]["out"][0]["body"], {"action": "set", "choice": "auto"})
        self.assertIn("goes back to Automatic by itself", o["bFromAuto"]["out"][0]["text"])
        self.assertEqual(now["auNone"], "In use now: Antenna A.")
        self.assertEqual(now["auUsed"], "In use now: Antenna A.")
        self.assertEqual(now["auChanged"],
                         "In use now: Antenna B. Changed to it 2 hours ago, because its signal was stronger.")
        self.assertEqual(now["auNoGain"], "In use now: Antenna A. Compared both 10 minutes ago: no clear gain.")
        self.assertEqual(now["auUndone"], "In use now: Antenna A. Changed a minute ago and went back, "
                                          "because the gain did not last.")
        self.assertEqual(now["auLost"], "In use now: Antenna A. Went back 2 days ago, because the other "
                                        "antenna lost the Wi-Fi.")
        self.assertEqual(now["auChecking"], "Comparing the two antennas now.")
        self.assertIn("no longer compares the two, because Antenna B lost the Wi-Fi three times", now["auStopped"])
        self.assertIn("choose Antenna A and then Automatic", now["auStopped"])
        self.assertIn("It is not comparing the two.", now["auEnded"])
        self.assertEqual(now["auGuard"], "Not selected now. The switch said: not selected (boot guard).")


if __name__ == "__main__":
    unittest.main()
