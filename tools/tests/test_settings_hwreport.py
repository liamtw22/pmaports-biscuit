#!/usr/bin/env python3
"""The About page's hardware report (device-amazon-biscuit biscuit-settings.py,
POST /api/hwreport, copyBox and hwReport; L-1).

The route refuses when signed out. It runs HWREPORT_CMD, the constant
/usr/bin/biscuit-hwreport, whatever the request carries, one run at a time
(a second gets 409 "already running"), under a 30 s limit (504; past it the
tool's whole process group ends, POSIX), and answers its stdout alone as
text/plain with Cache-Control: no-store, at most HWREPORT_MAX bytes; a
missing tool is 404, a failed one 500. The text is in no log line. The page
has a "Hardware report" row beside "Report a problem" whose words say what
the report leaves out and what not to post; its box is read-only, and Copy
selects the box and calls document.execCommand("copy") inside the click,
saying "Select the text and copy it yourself." where the browser will not
(no navigator.clipboard: the page is plain HTTP). Under node, when it is
installed, copyBox and hwReport run against stand-ins.

The tool is a stand-in (a Python script run in its place by a wrapped Popen,
so the page's own _run_fixed and the exact argument list are tested; on
POSIX also a sh script run as the tool itself). The page is imported with
importlib from its source file, so its __main__ block does not run; the
device modules it imports are stand-ins (as in test_settings_lock.py), and
the HTTP cases serve its own Handler on 127.0.0.1 with a real session.
Temporary files go to BISCUIT_TEST_TMP when it is set. Standard library
only. Run from the repository root:

    python3 -I -B tools/tests/test_settings_hwreport.py -v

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

# The stand-in tool: its arguments go to STUB_DIR/calls (JSON, one call a
# line); STUB_DIR/conf.json says what it prints, its exit status and a delay.
STUB = r'''
import json, os, sys, time
d = os.environ["STUB_DIR"]
with open(os.path.join(d, "calls"), "a", encoding="utf-8") as f:
    f.write(json.dumps(sys.argv[1:]) + "\n")
with open(os.path.join(d, "conf.json"), encoding="utf-8") as f:
    c = json.load(f)
sys.stderr.write("stderr-only line\n")
sys.stderr.flush()
time.sleep(c.get("sleep", 0))
sys.stdout.buffer.write(c.get("out", "").encode())
sys.stdout.buffer.flush()
sys.exit(c.get("rc", 0))
'''

REPORT = ("biscuit-hwreport\n\nboard\n  model: Echo Dot (2nd gen)\n  ring: 12 LEDs · ok\n"
          "wifi\n  address: (hidden)\n\nend of report\n")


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
        spec = real_spec("biscuit_settings_hwreport", SETTINGS)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    _MOD["mod"] = mod
    return mod


def tmpdir(test):
    path = tempfile.mkdtemp(prefix="settings-hwreport-", dir=os.environ.get("BISCUIT_TEST_TMP"))
    test.addCleanup(shutil.rmtree, path, True)
    return path


class Route(unittest.TestCase):
    """The page's own Handler on 127.0.0.1, with a session of its own, and
    the stand-in tool in the real one's place."""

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
        self.run = self.patch(s.subprocess, "run", mock.MagicMock(side_effect=AssertionError("run")))
        self.tool = os.path.join(self.tmp, "biscuit-hwreport")
        with open(self.tool, "w", encoding="utf-8") as f:
            f.write("not run\n")
        self.patch(s, "HWREPORT_CMD", (self.tool,))
        self.stub = os.path.join(self.tmp, "stub.py")
        with open(self.stub, "w", encoding="utf-8") as f:
            f.write(STUB)
        self.spawned = []

        def popen(argv, **kw):
            argv = list(argv)
            self.spawned.append(argv)
            if argv and argv[0] == self.tool and os.path.isfile(self.tool):
                argv = [sys.executable, "-I", "-B", self.stub] + argv[1:]
            return REAL_POPEN(argv, **kw)

        self.patch(s.subprocess, "Popen", popen)
        p = mock.patch.dict(os.environ, {"STUB_DIR": self.tmp})
        p.start()
        self.addCleanup(p.stop)
        self.conf(out=REPORT)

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

    def conf(self, **c):
        with open(os.path.join(self.tmp, "conf.json"), "w", encoding="utf-8") as f:
            json.dump(c, f)

    def calls(self):
        try:
            with open(os.path.join(self.tmp, "calls"), encoding="utf-8") as f:
                return [json.loads(line) for line in f]
        except OSError:
            return []

    def post(self, body=None, signed_in=True):
        conn = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=60)
        try:
            headers = {"Connection": "close", "Content-Type": "application/json"}
            if signed_in:
                headers["Cookie"] = "%s=%s" % (self.s.SESSION_COOKIE, self.token)
            data = body if isinstance(body, bytes) else json.dumps({} if body is None else body).encode()
            conn.request("POST", "/api/hwreport", data, headers)
            r = conn.getresponse()
            return r.status, {k.lower(): v for k, v in r.getheaders()}, r.read()
        finally:
            conn.close()

    def test_signed_out_is_refused(self):
        status, _h, raw = self.post(signed_in=False)
        self.assertEqual(status, 401)
        self.assertNotIn(b"end of report", raw)
        self.assertEqual(self.spawned, [])
        self.assertEqual(self.calls(), [])

    def test_the_report_as_text(self):
        status, headers, raw = self.post()
        self.assertEqual(status, 200)
        self.assertEqual(headers["content-type"], "text/plain; charset=utf-8")
        self.assertEqual(headers["cache-control"], "no-store")
        # stdout alone, byte for byte.
        self.assertEqual(raw, REPORT.encode())
        self.assertNotIn(b"stderr-only", raw)
        self.assertEqual(self.calls(), [[]])

    def test_the_command_is_the_constant(self):
        for body in ({}, {"cmd": "/bin/sh"}, {"args": ["--root", "/"]}, {"action": "$(reboot)"},
                     ["x"], "x; reboot"):
            status, _h, _raw = self.post(body)
            self.assertEqual(status, 200, body)
        self.assertEqual(self.spawned, [[self.tool]] * 6)
        self.assertEqual(self.calls(), [[]] * 6)
        src = SETTINGS.read_text(encoding="utf-8")
        self.assertIn('HWREPORT_CMD = ("/usr/bin/biscuit-hwreport",)', src)
        self.assertEqual(self.s.HWREPORT_TIMEOUT, 30)
        self.run.assert_not_called()

    def test_not_in_any_log(self):
        self.post()
        self.assertTrue(self.log)          # the request line is logged
        for line in self.log:
            self.assertNotIn("end of report", line)
            self.assertNotIn("Echo Dot", line)

    def test_one_run_at_a_time(self):
        self.conf(out=REPORT, sleep=2)
        first = {}

        def go():
            first["answer"] = self.post()

        t = threading.Thread(target=go)
        t.start()
        deadline = time.monotonic() + 10
        while not self.spawned and time.monotonic() < deadline:
            time.sleep(0.02)
        status, headers, raw = self.post()
        self.assertEqual(status, 409)
        self.assertEqual(json.loads(raw), {"error": "The hardware report is already running."})
        t.join(30)
        self.assertEqual(first["answer"][0], 200)
        self.assertEqual(len(self.calls()), 1)
        self.conf(out=REPORT)
        self.assertEqual(self.post()[0], 200)

    def test_time_limit(self):
        self.patch(self.s, "HWREPORT_TIMEOUT", 1)
        self.conf(out=REPORT, sleep=30)
        t0 = time.monotonic()
        status, _h, raw = self.post()
        self.assertEqual(status, 504)
        self.assertIn("did not finish within 1 s", json.loads(raw)["error"])
        self.assertLess(time.monotonic() - t0, 10)
        self.conf(out=REPORT)
        self.assertEqual(self.post()[0], 200)

    def test_missing_and_failed(self):
        self.conf(out="half a report\n", rc=1)
        status, _h, raw = self.post()
        self.assertEqual((status, json.loads(raw)), (500, {"error": "The hardware report failed (status 1)."}))
        os.remove(self.tool)
        status, _h, raw = self.post()
        self.assertEqual(status, 404)
        self.assertIn("no hardware report tool", json.loads(raw)["error"])

    def test_size_cap(self):
        self.patch(self.s, "HWREPORT_MAX", 1000)
        self.conf(out="x" * 5000)
        status, _h, raw = self.post()
        self.assertEqual((status, len(raw)), (200, 1000))

    def test_time_limit_ends_the_whole_group(self):
        """The tool run as itself, and a child of it that keeps its output
        open is ended with it."""
        if os.name != "posix":
            self.skipTest("process groups and a sh tool are POSIX")
        self.patch(self.s.subprocess, "Popen", REAL_POPEN)
        pidfile = os.path.join(self.tmp, "child.pid")
        argsfile = os.path.join(self.tmp, "args")
        with open(self.tool, "w", encoding="utf-8") as f:
            f.write("#!/bin/sh\necho $# > '%s'\nsleep 60 &\necho $! > '%s'\nsleep 60\n" % (argsfile, pidfile))
        os.chmod(self.tool, 0o755)
        self.patch(self.s, "HWREPORT_TIMEOUT", 1)
        t0 = time.monotonic()
        status, _h, _raw = self.post({"args": ["$(id)"]})
        self.assertEqual(status, 504)
        self.assertLess(time.monotonic() - t0, 10)
        with open(argsfile) as f:
            self.assertEqual(f.read(), "0\n")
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
            self.fail("the tool's child outlived the limit")


def page():
    src = SETTINGS.read_text(encoding="utf-8")
    m = re.search(r'^PAGE = r"""(.*?)^"""', src, re.S | re.M)
    assert m, "no PAGE in biscuit-settings.py"
    return m.group(1)


def function(html, name):
    m = re.search(r"^(async )?function %s\(" % re.escape(name), html, re.M)
    assert m, "no function %s" % name
    return html[m.start():html.index("\n}\n", m.start()) + 3]


FLOW = r'''
const LOG = [];
let EXEC = "true";
const document = { execCommand(cmd) {
  LOG.push("exec:" + cmd);
  if (EXEC === "throw") throw new Error("not allowed");
  return EXEC === "true";
} };
function fakeEl(html) {
  return { html, kids: [], value: "", textContent: "",
           appendChild(c) { this.kids.push(c); return c; },
           focus() { LOG.push("focus"); }, select() { LOG.push("select"); },
           setSelectionRange(a, b) { LOG.push("range:" + a + "-" + b); } };
}
const el = (html) => fakeEl(html);
const btn = (label, opts) => ({ label, click: () => opts.onclick() });
/* COPYBOX */
const res = {};
const box = copyBox("line 1\nline 2", 4);
const [ta, acts, note] = box.kids;
const [selAll, copy] = acts.kids;
res.html = ta.html;
res.value = ta.value;
res.labels = [selAll.label, copy.label];
for (const how of ["true", "false", "throw"]) {
  LOG.length = 0; EXEC = how; note.textContent = "";
  copy.click();
  res["copy_" + how] = { log: LOG.slice(), note: note.textContent };
}
LOG.length = 0;
selAll.click();
res.selectAll = { log: LOG.slice(), note: note.textContent };

/* HWREPORT */
const OUT = [];
const location = { href: "" };
function toast(msg, bad) { OUT.push(["toast", msg, !!bad]); }
async function textModal(opts) { OUT.push(["modal", opts.title, opts.value, opts.text]); }
let ANSWER = null, CALLS = 0;
async function fetch(path, opts) {
  CALLS += 1;
  OUT.push(["fetch", path, opts.method, opts.body]);
  await new Promise((r) => setTimeout(r, 10));
  const a = ANSWER;
  return { status: a.status, ok: a.status >= 200 && a.status < 300,
           text: async () => a.text, json: async () => JSON.parse(a.text) };
}
(async () => {
  const run = async (name, answer, twice) => {
    OUT.length = 0; ANSWER = answer; location.href = "";
    if (twice) await Promise.all([hwReport(), hwReport()]); else await hwReport();
    res[name] = { out: OUT.slice(), href: location.href, running: HWREPORT_RUNNING };
  };
  await run("ok", { status: 200, text: "the report\n" });
  await run("busy", { status: 409, text: '{"error": "The hardware report is already running."}' });
  await run("out", { status: 401, text: "" });
  await run("bare", { status: 500, text: "" });
  await run("twice", { status: 200, text: "r\n" }, true);
  process.stdout.write(JSON.stringify(res));
})().catch((e) => { process.stderr.write(String(e && e.stack || e)); process.exit(1); });
'''


class PageText(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = page()
        cls.about = cls.html[cls.html.index('PAGES["about"] = async function'):]
        cls.about = cls.about[:cls.about.index("\n};\n")]

    def test_row_beside_report_a_problem(self):
        group = self.about[self.about.index('group("Source and support"'):]
        self.assertLess(group.index('title: "Report a problem"'), group.index('title: "Hardware report"'))
        # Shown whether or not the project's links are known.
        line = [x for x in group.splitlines() if 'title: "Hardware report"' in x][0]
        self.assertNotIn("links.", line)
        self.assertIn("hwReport()", line)

    def test_words(self):
        note = re.search(r"^const HWREPORT_NOTE = (.*?);\n", self.html, re.S | re.M).group(1)
        for text in ("serial number", "addresses", "the Wi-Fi name", "the device name",
                     "Read it before", "do not post the voice or set-up logs"):
            self.assertIn(text, note, text)
        self.assertIn('fetch("/api/hwreport", { method: "POST"', self.html)
        self.assertIn('"Hardware report", "about"', self.html)

    def test_copy_through_the_selected_box(self):
        box = function(self.html, "copyBox")
        self.assertIn("<textarea readonly", box)
        copy = box[box.index('btn("Copy"'):]
        self.assertLess(copy.index("selectAll()"), copy.index('document.execCommand("copy")'))
        self.assertIn('"Select the text and copy it yourself."', copy)
        self.assertNotIn("await", box)
        self.assertIn('btn("Select all"', box)
        # The page is plain HTTP: navigator.clipboard is not there to call.
        self.assertNotIn("clipboard.write", self.html)
        self.assertNotIn("clipboard.read", self.html)

    def test_flow(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")
        note = re.search(r"^const HWREPORT_NOTE = .*?;\n", self.html, re.S | re.M).group(0)
        running = re.search(r"^let HWREPORT_RUNNING = .*?;\n", self.html, re.M).group(0)
        js = ('"use strict";\n' + FLOW.replace("/* COPYBOX */", function(self.html, "copyBox"), 1)
              .replace("/* HWREPORT */", note + running + function(self.html, "hwReport"), 1))
        d = tempfile.mkdtemp(prefix="settings-hwreport-js-", dir=os.environ.get("BISCUIT_TEST_TMP"))
        self.addCleanup(shutil.rmtree, d, True)
        path = os.path.join(d, "flow.js")
        with open(path, "w", encoding="utf-8") as f:
            f.write(js)
        run = subprocess.run([node, path], capture_output=True, text=True, timeout=60)
        self.assertEqual(run.returncode, 0, run.stderr)
        o = json.loads(run.stdout)
        self.assertIn("readonly", o["html"])
        self.assertEqual(o["value"], "line 1\nline 2")
        self.assertEqual(o["labels"], ["Select all", "Copy"])
        sel = ["focus", "select", "range:0-13"]
        self.assertEqual(o["copy_true"], {"log": sel + ["exec:copy"], "note": "Copied."})
        self.assertEqual(o["copy_false"], {"log": sel + ["exec:copy"],
                                           "note": "Select the text and copy it yourself."})
        self.assertEqual(o["copy_throw"]["note"], "Select the text and copy it yourself.")
        self.assertEqual(o["selectAll"], {"log": sel, "note": ""})
        ok = o["ok"]["out"]
        self.assertEqual(ok[1], ["fetch", "/api/hwreport", "POST", "{}"])
        self.assertEqual(ok[2][:3], ["modal", "Hardware report", "the report\n"])
        self.assertIn("serial number", ok[2][3])
        self.assertFalse(o["ok"]["running"])
        self.assertEqual(o["busy"]["out"][-1], ["toast", "The hardware report is already running.", True])
        self.assertEqual(o["out"]["href"], "/login")
        self.assertFalse(any(x[0] == "modal" for x in o["out"]["out"]))
        self.assertEqual(o["bare"]["out"][-1],
                         ["toast", "The hardware report could not be made (500).", True])
        # A second tap while one runs asks nothing more.
        self.assertEqual([x[0] for x in o["twice"]["out"]].count("fetch"), 1)
        self.assertFalse(o["twice"]["running"])


if __name__ == "__main__":
    unittest.main()
