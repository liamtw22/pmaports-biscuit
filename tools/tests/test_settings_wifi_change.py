#!/usr/bin/env python3
"""The settings page's change of Wi-Fi network, page side (device-amazon-biscuit
biscuit-settings.py): the handlers of /api/wifi (connect, select, forget,
dismiss), /api/wifi/change and the "change" part of /api/wifi, and the home
page's notice (about_state's wifi_change).

Two parts.
- Handlers: the page's own Handler, served on 127.0.0.1, with biscuit-netcfg.py
  replaced by a scripted stand-in that records each call. Signed in and not
  signed in; each path; the confirm flag; the path the page showed; every
  refusal of the back end (its own texts); invalid requests; the answer
  never carrying the password; the network list's scan.
- EndToEnd: the same Handler with the real back end, as test_wifi_change.py
  sets it up (biscuit-netcfg.py copied with its paths moved into a temporary
  directory, wpa_supplicant played by fake_wpa_ctrl.py, shell fakes for ip,
  the DHCP helper, udhcpc and biscuit-setup.sh). A change made through the
  page's requests, followed by its polls until the outcome, and the outcome
  shown once.

The page is imported with importlib from its source file, as
test_settings_lock.py does it: the device modules are stand-ins. Linux (or
WSL) and python3 only; installs nothing, refuses to run as root. Run from the
repository root:

    python3 -I tools/tests/test_settings_wifi_change.py -v

(Run as a script: with -I, "-m unittest PATH" cannot import the file.)
"""

import http.client
import importlib.machinery
import importlib.util
import json
import os
import socketserver
import sys
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
DEV = REPO / "device" / "testing" / "device-amazon-biscuit"
SETTINGS = DEV / "biscuit-settings.py"
NETCFG = DEV / "biscuit-netcfg.py"
DEVICE_MODULES = ("biscuit_ring_config", "biscuit_services", "biscuit_system",
                  "biscuit_eq")
sys.path.insert(0, str(HERE))
import test_wifi_change as twc  # noqa: E402  (its Base: the real back end, faked around)

_MOD = {}
TOKEN = "signed-in-token"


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
        spec = real_spec("biscuit_settings_wifi", SETTINGS)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    _MOD["mod"] = mod
    return mod


def backend_texts():
    """REFUSALS and REASONS as biscuit-netcfg.py has them (read from its source,
    not imported: importing it here would not change anything, but the
    texts are all these tests need)."""
    if "texts" not in _MOD:
        src = NETCFG.read_text(encoding="utf-8")
        ns = {}
        for name in ("REFUSALS", "REASONS"):
            start = src.index("\n%s = {" % name) + 1
            end = src.index("\n}\n", start) + 3
            exec(src[start:end], ns)          # noqa: S102 - two dict literals
        _MOD["texts"] = (ns["REFUSALS"], ns["REASONS"])
    return _MOD["texts"]


def stub_system():
    """biscuit_system as far as these handlers use it."""
    return types.SimpleNamespace(
        release=lambda: {"name": "v-test", "build": "0-r0"},
        settings_url=lambda name, port: "http://%s.local%s/" % (
            (name or "").lower(), "" if port == 80 else ":%d" % port))


class FakeNetcfg:
    """biscuit-netcfg.py's page-facing functions, scripted. Every call is
    kept in .calls as (name, args, kwargs)."""

    def __init__(self):
        refusals, reasons = backend_texts()
        self.REFUSALS = refusals
        self.REASONS = reasons
        self.calls = []
        self.path = "live"
        self.answer = {"ok": True, "state": "started", "path": "live", "code": "",
                       "message": "Joining NewNet.", "target": "NewNet",
                       "current": "HomeNet", "job": "j1"}
        self.status = {"path": {"path": "live", "why": "driver"}, "refusal": None,
                       "job": None, "trial": None, "restart_needed": None}
        self.status_raises = None
        self.WIFI_RUNDIR = "/nonexistent/biscuit-wifi"
        self.WIFI_TRIAL_RESULT = "/nonexistent/wifi-trial.result"
        self.WIFI_RESTART_NEEDED = "/nonexistent/wifi-restart-needed"

    def _rec(self, name, *args, **kwargs):
        self.calls.append((name, args, kwargs))

    def names(self):
        return [c[0] for c in self.calls]

    # --- reads
    def wifi_status(self):
        self._rec("wifi_status")
        return {"available": True, "state": "COMPLETED", "associated": True, "connected": True,
                "ssid": "HomeNet", "ip": "192.0.2.5", "signal": 3, "freq": 2412, "band": "2.4 GHz"}

    def wifi_saved(self):
        self._rec("wifi_saved")
        return [{"id": 0, "ssid": "HomeNet", "current": True, "disabled": False}]

    def wifi_scan(self, wait=True, with_status=False):
        self._rec("wifi_scan", wait=wait, with_status=with_status)
        return {"networks": [], "scan": {"state": "complete", "cached": False,
                                         "request": "SCAN TYPE=ONLY"}}

    def wifi_change_status(self):
        self._rec("wifi_change_status")
        if self.status_raises:
            raise self.status_raises
        return json.loads(json.dumps(self.status))

    def wifi_change_path(self):
        self._rec("wifi_change_path")
        return {"path": self.path, "why": "driver"}

    def device_name(self):
        return "echo-test"

    # --- changes
    def wifi_change_join(self, ssid, psk=None, hidden=False, confirm=False):
        self._rec("wifi_change_join", ssid, psk, hidden, confirm=confirm)
        return dict(self.answer)

    def wifi_change_select(self, nid, confirm=False):
        self._rec("wifi_change_select", nid, confirm=confirm)
        return dict(self.answer)

    def wifi_change_forget(self, nid, confirm=False):
        self._rec("wifi_change_forget", nid, confirm=confirm)
        return dict(self.answer)

    def wifi_change_dismiss(self):
        self._rec("wifi_change_dismiss")
        return True

    def wifi_reconnect(self):
        self._rec("wifi_reconnect")
        return True, "Reconnecting."

    # The old (ok, message) wrappers and wpa_supplicant itself must not be
    # used by the page: any of these is a failure.
    def __getattr__(self, name):
        if name in ("wifi_connect", "wifi_select", "wifi_forget", "_wpa", "WpaCtrl"):
            raise AssertionError("the page called netcfg.%s" % name)
        raise AttributeError(name)


class Served:
    """The page's Handler on 127.0.0.1, with a signed-in session TOKEN."""

    def serve(self, s):
        for name, value in (("valid_session", lambda token, addr=None: token == TOKEN),
                            ("shipped_refused", lambda *a, **k: False)):
            patcher = mock.patch.object(s, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = mock.patch.dict(s._sessions, {TOKEN: {"user": "owner"}})
        patcher.start()
        self.addCleanup(patcher.stop)
        for name in ("warning", "info"):
            patcher = mock.patch.object(s._LOGGER, name)
            started = patcher.start()
            if name == "warning":
                self.log = started
            self.addCleanup(patcher.stop)
        patcher = mock.patch.object(s.Handler, "log_message", lambda *a: None)
        patcher.start()
        self.addCleanup(patcher.stop)

        class Server(socketserver.ThreadingTCPServer):
            daemon_threads = True
            allow_reuse_address = True

        self.srv = Server(("127.0.0.1", 0), s.Handler)
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def request(self, method, path, body=None, signed_in=True, accept="application/json"):
        """(status, decoded JSON or None, headers)."""
        conn = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=60)
        try:
            headers = {"Accept": accept}
            if signed_in is True:
                headers["Cookie"] = "biscuit_session=" + TOKEN
            elif signed_in:
                headers["Cookie"] = "biscuit_session=" + signed_in
            data = None
            if body is not None:
                data = json.dumps(body)
                headers["Content-Type"] = "application/json"
            conn.request(method, path, data, headers)
            r = conn.getresponse()
            raw = r.read()
            try:
                obj = json.loads(raw.decode() or "null")
            except ValueError:
                obj = None
            return r.status, obj, dict(r.getheaders())
        finally:
            conn.close()

    def post(self, body, **kw):
        return self.request("POST", "/api/wifi", body, **kw)


# --- part 1: the handlers, with a scripted back end --------------------------------

class Handlers(Served, unittest.TestCase):
    def setUp(self):
        self.s = settings()
        self.net = FakeNetcfg()
        for name, value in (("netcfg", self.net), ("system", stub_system())):
            patcher = mock.patch.object(self.s, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.serve(self.s)

    # --- signed in or not

    def test_not_signed_in_changes_nothing(self):
        bodies = [{"action": "connect", "ssid": "NewNet", "psk": "new-pass-1"},
                  {"action": "connect", "ssid": "NewNet", "psk": "new-pass-1", "confirm": True},
                  {"action": "select", "id": 1, "confirm": True},
                  {"action": "forget", "id": 0, "confirm": True},
                  {"action": "dismiss"}]
        for who in (False, "some-other-token"):
            for body in bodies:
                status, obj, _h = self.post(body, signed_in=who)
                self.assertEqual(status, 401, body)
                self.assertEqual(obj, {"error": "not authenticated"})
            for path in ("/api/wifi/change", "/api/wifi", "/api/wifi?scan=1"):
                status, obj, _h = self.request("GET", path, signed_in=who)
                self.assertEqual(status, 401, path)
        self.assertEqual(self.net.calls, [])

    def test_not_signed_in_browser_goes_to_sign_in(self):
        status, _obj, headers = self.request("GET", "/api/wifi/change", signed_in=False,
                                             accept="text/html")
        self.assertEqual((status, headers.get("Location")), (303, "/login"))
        self.assertEqual(self.net.calls, [])

    # --- the state the page polls

    def test_change_state(self):
        self.net.status.update(
            job={"id": "j1", "action": "join", "path": "live", "state": "running", "step": "back",
                 "outcome": "", "reason": "wrong_key", "message": "", "ssid": "NewNet",
                 "previous_ssid": "HomeNet"},
            trial={"action": "join", "result": "failed", "reason": "no_address",
                   "message": "The change did not work (the network gave no address); back on HomeNet."},
            restart_needed="a reason")
        status, obj, _h = self.request("GET", "/api/wifi/change")
        self.assertEqual(status, 200)
        self.assertEqual(obj["job"]["reason_text"], "the password was not accepted")
        self.assertEqual(obj["trial"]["reason_text"], "the network gave no address")
        self.assertEqual(obj["restart_needed"], "a reason")
        self.assertEqual(obj["settings_url"], "http://echo-test.local:8099/")
        self.assertEqual(obj["path"], {"path": "live", "why": "driver"})
        # Nothing but the back end's status: no scan, no Wi-Fi query of its own.
        self.assertEqual(self.net.names(), ["wifi_change_status"])

    def test_unknown_reason_is_shown_as_its_code(self):
        self.net.status["job"] = {"id": "j", "state": "done", "reason": "brand_new"}
        _status, obj, _h = self.request("GET", "/api/wifi/change")
        self.assertEqual(obj["job"]["reason_text"], "brand_new")

    def test_change_state_that_cannot_be_read_refuses(self):
        self.net.status_raises = OSError("HomeNet secret detail")
        status, obj, _h = self.request("GET", "/api/wifi/change")
        self.assertEqual(status, 200)
        self.assertEqual(obj["refusal"]["code"], "state")
        self.assertIn("cannot be changed now", obj["refusal"]["message"])
        self.assertIsNone(obj["job"])
        # Logged by type only: the message could hold a network name.
        logged = " ".join(str(a) for c in self.log.call_args_list for a in c[0])
        self.assertIn("OSError", logged)
        self.assertNotIn("HomeNet", logged)

    def test_wifi_page_state_carries_the_change(self):
        status, obj, _h = self.request("GET", "/api/wifi")
        self.assertEqual(status, 200)
        self.assertEqual(obj["change"]["path"]["path"], "live")
        self.assertEqual(obj["change"]["settings_url"], "http://echo-test.local:8099/")
        self.assertNotIn("wifi_scan", self.net.names())

    def test_network_list_scan_is_the_back_ends(self):
        """The list's scan is wifi_scan's (scan-only while associated); the page
        asks for nothing else of the radio."""
        status, obj, _h = self.request("GET", "/api/wifi?scan=1")
        self.assertEqual(status, 200)
        scans = [c for c in self.net.calls if c[0] == "wifi_scan"]
        self.assertEqual(scans, [("wifi_scan", (), {"wait": True, "with_status": True})])
        self.assertEqual(obj["scan"]["request"], "SCAN TYPE=ONLY")

    # --- a change

    def test_join_live(self):
        status, obj, _h = self.post({"action": "connect", "ssid": "NewNet", "psk": "new-pass-1",
                                     "path": "live"})
        self.assertEqual(status, 200)
        self.assertEqual((obj["state"], obj["path"], obj["message"]), ("started", "live", "Joining NewNet."))
        self.assertEqual(self.net.calls[-1],
                         ("wifi_change_join", ("NewNet", "new-pass-1", False), {"confirm": False}))
        self.assertNotIn("new-pass-1", json.dumps(obj))

    def test_join_restart_asks_then_confirms(self):
        self.net.path = "restart"
        self.net.answer = {"ok": False, "state": "confirm", "path": "restart", "code": "confirm",
                           "message": "Changing the Wi-Fi network needs a restart on this Echo.",
                           "target": "NewNet", "current": "HomeNet"}
        status, obj, _h = self.post({"action": "connect", "ssid": "NewNet", "psk": "new-pass-1",
                                     "path": "restart"})
        # The question is an answer, not an error.
        self.assertEqual(status, 200)
        self.assertEqual((obj["state"], obj["code"]), ("confirm", "confirm"))
        self.assertNotIn("error", obj)
        self.assertEqual(self.net.calls[-1][2], {"confirm": False})
        self.net.answer = {"ok": True, "state": "started", "path": "restart", "code": "",
                           "message": "Restarting to try NewNet.", "target": "NewNet",
                           "current": "HomeNet", "job": "j2"}
        status, obj, _h = self.post({"action": "connect", "ssid": "NewNet", "psk": "new-pass-1",
                                     "path": "restart", "confirm": True})
        self.assertEqual((status, obj["state"]), (200, "started"))
        self.assertEqual(self.net.calls[-1],
                         ("wifi_change_join", ("NewNet", "new-pass-1", False), {"confirm": True}))

    def test_confirm_is_true_only(self):
        for value in ("true", 1, "yes", [True], {"x": 1}, None):
            self.post({"action": "select", "id": 1, "confirm": value})
            self.assertEqual(self.net.calls[-1], ("wifi_change_select", (1,), {"confirm": False}), value)

    def test_open_and_hidden_join(self):
        self.post({"action": "connect", "ssid": "Cafe", "psk": "", "hidden": True})
        self.assertEqual(self.net.calls[-1], ("wifi_change_join", ("Cafe", None, True), {"confirm": False}))
        self.post({"action": "connect", "ssid": "Cafe", "psk": None})
        self.assertEqual(self.net.calls[-1], ("wifi_change_join", ("Cafe", None, False), {"confirm": False}))
        self.post({"action": "connect"})
        self.assertEqual(self.net.calls[-1], ("wifi_change_join", ("", None, False), {"confirm": False}))

    def test_select_and_forget_take_the_id_as_given(self):
        self.post({"action": "select", "id": 2})
        self.assertEqual(self.net.calls[-1], ("wifi_change_select", (2,), {"confirm": False}))
        self.post({"action": "forget", "id": "0", "confirm": True})
        self.assertEqual(self.net.calls[-1], ("wifi_change_forget", ("0",), {"confirm": True}))
        # JSON true is not the network with id 1.
        self.post({"action": "forget", "id": True})
        self.assertEqual(self.net.calls[-1], ("wifi_change_forget", (None,), {"confirm": False}))

    def test_path_the_page_showed_must_be_the_echos(self):
        self.net.path = "restart"
        for action in ({"action": "connect", "ssid": "NewNet", "psk": "new-pass-1"},
                       {"action": "select", "id": 1}, {"action": "forget", "id": 0}):
            status, obj, _h = self.post(dict(action, path="live", confirm=True))
            self.assertEqual(status, 409)
            self.assertEqual(obj["code"], "path_changed")
            self.assertIn("Reload the page", obj["error"])
        self.assertEqual(self.net.names(), ["wifi_change_path"] * 3)

    def test_every_refusal_carries_its_reason(self):
        refusals, _reasons = backend_texts()
        for code, text in sorted(refusals.items()):
            message = text % "a package job is still running" if "%s" in text else text
            self.net.answer = {"ok": False, "state": "refused", "path": "restart", "code": code,
                               "message": message, "target": "NewNet", "current": "HomeNet"}
            for body in ({"action": "connect", "ssid": "NewNet", "psk": "new-pass-1"},
                         {"action": "select", "id": 1, "confirm": True},
                         {"action": "forget", "id": 0, "confirm": True}):
                status, obj, _h = self.post(body)
                self.assertEqual(status, 409, (code, body))
                self.assertEqual((obj["ok"], obj["code"], obj["error"], obj["message"]),
                                 (False, code, message, message))

    def test_an_error_starting_the_job_is_a_refusal(self):
        self.net.answer = {"ok": False, "state": "refused", "path": "live", "code": "error",
                           "message": "Could not start the change: no python"}
        status, obj, _h = self.post({"action": "select", "id": 1})
        self.assertEqual((status, obj["error"]), (409, "Could not start the change: no python"))

    def test_invalid(self):
        for code, msg in (("invalid", "A Wi-Fi password must be 8 to 63 characters."),
                          ("no_network", "No such saved network."),
                          ("only_network", "HomeNet is the only saved network: forgetting it would "
                                           "take the Echo off Wi-Fi. Join another network first.")):
            self.net.answer = {"ok": False, "state": "invalid", "path": "", "code": code, "message": msg}
            status, obj, _h = self.post({"action": "forget", "id": 0})
            self.assertEqual((status, obj["code"], obj["error"]), (400, code, msg))

    def test_done(self):
        self.net.answer = {"ok": True, "state": "done", "path": "none", "code": "",
                           "message": "Network forgotten."}
        status, obj, _h = self.post({"action": "forget", "id": 1})
        self.assertEqual((status, obj["ok"], obj["message"]), (200, True, "Network forgotten."))
        self.net.answer = {"ok": False, "state": "done", "path": "none", "code": "save",
                           "message": "Forgotten until the next restart: the change could not be saved."}
        status, obj, _h = self.post({"action": "forget", "id": 1})
        self.assertEqual((status, obj["ok"], obj["code"]), (200, False, "save"))
        self.net.answer = {"ok": True, "state": "done", "path": "none", "code": "already",
                           "message": "Already connected to HomeNet."}
        status, obj, _h = self.post({"action": "select", "id": 0})
        self.assertEqual((status, obj["code"]), (200, "already"))

    def test_answer_never_carries_a_password(self):
        self.net.answer = dict(self.net.answer, psk="leaked-pass-1")
        _status, obj, _h = self.post({"action": "connect", "ssid": "NewNet", "psk": "leaked-pass-1"})
        self.assertNotIn("leaked-pass-1", json.dumps(obj))

    def test_dismiss(self):
        status, obj, _h = self.post({"action": "dismiss"})
        self.assertEqual((status, obj["ok"]), (200, True))
        self.assertEqual(self.net.names(), ["wifi_change_dismiss"])

    def test_reconnect_and_unknown_action(self):
        status, obj, _h = self.post({"action": "reconnect"})
        self.assertEqual((status, obj["ok"], obj["message"]), (200, True, "Reconnecting."))
        status, obj, _h = self.post({"action": "scan"})
        self.assertEqual(status, 400)
        self.assertIn("unknown Wi-Fi action", obj["error"])
        self.assertNotIn("wifi_scan", self.net.names())

    def test_home_notice_without_files(self):
        self.assertEqual(self.s.wifi_change_notice(), {"change": False, "restart_needed": None})


class Notice(unittest.TestCase):
    """The home page's notice from the three files, without a Wi-Fi query."""

    def setUp(self):
        import tempfile
        self.s = settings()
        self.d = tempfile.mkdtemp(prefix="n5-notice-")
        self.addCleanup(__import__("shutil").rmtree, self.d, True)
        self.net = types.SimpleNamespace(
            WIFI_RUNDIR=os.path.join(self.d, "run"),
            WIFI_TRIAL_RESULT=os.path.join(self.d, "wifi-trial.result"),
            WIFI_RESTART_NEEDED=os.path.join(self.d, "wifi-restart-needed"))
        os.makedirs(self.net.WIFI_RUNDIR)
        patcher = mock.patch.object(self.s, "netcfg", self.net)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_each_file(self):
        n = self.s.wifi_change_notice
        self.assertEqual(n(), {"change": False, "restart_needed": None})
        Path(self.net.WIFI_RESTART_NEEDED).write_text("\n  the reason  \nmore\n")
        self.assertEqual(n()["restart_needed"], "the reason")
        for result, shown in (("pending", True), ("trying", True), ("joined", True), ("unsaved", True),
                              ("failed", True), ("", False), ("other", False)):
            Path(self.net.WIFI_TRIAL_RESULT).write_text(
                "origin=page\naction=join\nresult=%s\nreason=\n" % result)
            self.assertEqual(n()["change"], shown, result)
        Path(self.net.WIFI_TRIAL_RESULT).write_text("origin=setup\nresult=joined\n")
        self.assertFalse(n()["change"])
        Path(self.net.WIFI_RUNDIR, "change").write_text(json.dumps({"state": "running"}))
        self.assertTrue(n()["change"])
        Path(self.net.WIFI_RUNDIR, "change").write_text("not json")
        self.assertFalse(n()["change"])


# --- part 2: the handlers with the real back end -------------------------------------

class EndToEnd(Served, twc.Base):
    """The page's requests against biscuit-netcfg.py itself (a copy with its
    paths moved, as test_wifi_change.py runs it) and a fake wpa_supplicant."""

    def setUp(self):
        super().setUp()
        self.s = settings()
        self.n.device_name = lambda: "echo-test"
        for name, value in (("netcfg", self.n), ("system", stub_system())):
            patcher = mock.patch.object(self.s, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.serve(self.s)

    def state(self):
        status, obj, _h = self.request("GET", "/api/wifi/change")
        self.assertEqual(status, 200)
        return obj

    def follow(self, timeout=40):
        """Poll as the page does until the job has finished and let go of the
        change lock (it writes "done" a moment before it exits, and the Echo
        says "busy" until then; the page keeps watching through that);
        every step seen."""
        steps = []
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            st = self.state()
            job = st["job"]
            if job:
                if not steps or steps[-1] != job["step"]:
                    steps.append(job["step"])
                if job["state"] == "done" and (st["refusal"] or {}).get("code") != "busy":
                    return job, steps
            time.sleep(0.1)
        self.fail("the job did not finish: %r" % self.n._read_job())

    def shown_once(self):
        """OK on the outcome: it is not shown again."""
        status, _obj, _h = self.post({"action": "dismiss"})
        self.assertEqual(status, 200)
        st = self.state()
        self.assertIsNone(st["job"])
        self.assertIsNone(st["trial"])
        self.assertFalse(self.s.wifi_change_notice()["change"])

    def test_live_join(self):
        self.home(live=True)
        st = self.state()
        self.assertEqual((st["path"]["path"], st["refusal"]), ("live", None))
        status, obj, _h = self.post({"action": "connect", "ssid": "NewNet", "psk": "new-pass-1",
                                     "path": "live"})
        self.assertEqual((status, obj["state"], obj["message"]), (200, "started", "Joining NewNet."))
        job, steps = self.follow()
        self.assertEqual((job["outcome"], job["message"]), ("joined", "Now on NewNet."))
        self.assertEqual(job["address"], "192.0.2.7")
        self.assertEqual(steps[-1], "done")
        self.assertTrue(set(steps) <= {"start", "join", "address", "save", "done"}, steps)
        self.assertTrue(self.s.wifi_change_notice()["change"])
        # Shown until OK, then not again.
        self.assertEqual(self.state()["job"]["outcome"], "joined")
        self.shown_once()
        self.assertNoNamesLogged()

    def test_live_wrong_password_comes_back(self):
        self.home(live=True)
        self.fake.air["NewNet"] = "wrong_key"
        status, obj, _h = self.post({"action": "connect", "ssid": "NewNet", "psk": "new-pass-1",
                                     "path": "live"})
        self.assertEqual(status, 200)
        job, _steps = self.follow()
        self.assertEqual(job["outcome"], "failed")
        self.assertEqual(job["message"],
                         "Could not join NewNet (the password was not accepted). Back on HomeNet.")
        self.assertEqual(job["reason_text"], "the password was not accepted")
        self.assertUnchanged()
        self.shown_once()

    def test_live_connect_and_forget(self):
        self.home(live=True)
        status, obj, _h = self.post({"action": "select", "id": 1, "path": "live"})
        self.assertEqual((status, obj["state"], obj["target"]), (200, "started", "Spare"))
        job, _steps = self.follow()
        self.assertEqual((job["outcome"], job["message"]), ("joined", "Now on Spare."))
        self.post({"action": "dismiss"})
        # Forget of the one it is on now: the same path.
        status, obj, _h = self.post({"action": "forget", "id": 1, "path": "live"})
        self.assertEqual((status, obj["state"]), (200, "started"))
        job, _steps = self.follow()
        self.assertEqual((job["outcome"], job["message"]), ("joined", "Forgot Spare; now on HomeNet."))

    def test_plain_forget(self):
        self.home(live=True)
        status, obj, _h = self.post({"action": "forget", "id": 1, "path": "live"})
        self.assertEqual((status, obj["state"], obj["ok"], obj["message"]),
                         (200, "done", True, "Network forgotten."))
        self.assertIsNone(self.state()["job"])

    def test_restart_path_question_and_cancel(self):
        self.home(live=False)
        status, obj, _h = self.post({"action": "connect", "ssid": "NewNet", "psk": "new-pass-1",
                                     "path": "restart"})
        self.assertEqual((status, obj["state"]), (200, "confirm"))
        self.assertIn("needs a restart", obj["message"])
        self.assertIn("tries NewNet on its own", obj["message"])
        # Cancel is no request at all: nothing was sent, written or started.
        self.assertEqual(self.changes_sent(), [])
        self.assertUnchanged()
        self.assertFalse(os.path.exists(self.result))
        self.assertIsNone(self.state()["job"])
        self.assertEqual(self.calls(), [])

    def test_restart_path_confirmed(self):
        self.home(live=False)
        status, obj, _h = self.post({"action": "connect", "ssid": "NewNet", "psk": "new-pass-1",
                                     "path": "restart", "confirm": True})
        self.assertEqual((status, obj["state"], obj["message"]), (200, "started", "Restarting to try NewNet."))
        job, steps = self.follow()
        self.assertEqual((job["outcome"], job["message"]), ("restarting", "Restarting to try NewNet."))
        # The fake restart answers at once, so a poll may miss the step itself.
        self.assertTrue(set(steps) <= {"start", "prepare", "restart", "done"}, steps)
        self.assertEqual(self.calls(), ["setup reboot-checked a Wi-Fi network change from the settings page"])
        self.assertEqual(self.changes_sent(), [])
        self.assertEqual(Path(self.trial).read_text(), "page\naction=join\n")
        # A dismiss keeps the trial's pending record (the page offers none
        # while a job is restarting).
        self.post({"action": "dismiss"})
        self.assertEqual(self.state()["trial"]["result"], "pending")

    def test_restart_path_refused_restart(self):
        self.home(live=False)
        Path(self.S, "reboot_refuse").touch()
        self.post({"action": "select", "id": 1, "path": "restart", "confirm": True})
        job, _steps = self.follow()
        self.assertEqual(job["outcome"], "refused")
        self.assertEqual(job["message"],
                         "The Echo cannot restart now (a package job is still running), so nothing was changed.")
        self.assertUnchanged()
        self.assertIsNone(self.state()["restart_needed"])
        self.shown_once()

    def test_trial_outcome_after_the_restart_shown_once(self):
        self.home(live=False)
        for result, reason, text in (
                ("failed", "no_address",
                 "The change did not work (the network gave no address); back on HomeNet."),
                ("joined", "", "Now on HomeNet.")):
            with open(self.result, "w") as f:
                f.write("origin=page\naction=join\nresult=%s\nreason=%s\n" % (result, reason))
            st = self.state()
            self.assertEqual((st["trial"]["result"], st["trial"]["message"]), (result, text))
            if reason:
                self.assertEqual(st["trial"]["reason_text"], "the network gave no address")
            self.assertTrue(self.s.wifi_change_notice()["change"])
            self.shown_once()
            self.assertFalse(os.path.exists(self.result))

    def test_refusals_through_the_page(self):
        self.home(live=True)
        cases = [
            (lambda: Path(self.n.PKG_STATUS).write_text("state=running\n"), "package_job",
             "Wait for the running update to finish."),
            (lambda: os.mkdir(self.setup_lock), "setup", "Set-up is running on this Echo."),
            (lambda: Path(self.needed).write_text("a reason\n"), "restart_needed",
             "Restart the Echo first: a reason"),
            (lambda: Path(self.reboot_flag).write_text(""), "restart_pending",
             "Restart to finish the update first."),
            (lambda: Path(self.prev).write_text(""), "change_pending",
             "Restart the Echo first: the last Wi-Fi change is not finished."),
        ]
        for make, code, text in cases:
            make()
            st = self.state()
            self.assertEqual(st["refusal"]["code"], code)
            for body in ({"action": "connect", "ssid": "NewNet", "psk": "new-pass-1", "path": "live"},
                         {"action": "select", "id": 1, "path": "live"},
                         {"action": "forget", "id": 0, "path": "live"}):
                status, obj, _h = self.post(body)
                self.assertEqual((status, obj["code"]), (409, code), body)
                self.assertIn(text, obj["error"])
            if code == "restart_needed":
                self.assertEqual(st["restart_needed"], "a reason")
                self.assertTrue(self.s.wifi_change_notice()["restart_needed"])
            for p in (self.n.PKG_STATUS, self.needed, self.reboot_flag, self.prev):
                if os.path.exists(p):
                    os.unlink(p)
            if os.path.isdir(self.setup_lock):
                os.rmdir(self.setup_lock)
        self.assertEqual(self.changes_sent(), [])
        self.assertIsNone(self.state()["job"])

    def test_not_signed_in_sends_nothing(self):
        self.home(live=True)
        for body in ({"action": "connect", "ssid": "NewNet", "psk": "new-pass-1"},
                     {"action": "select", "id": 1}, {"action": "forget", "id": 0}):
            status, _obj, _h = self.post(body, signed_in=False)
            self.assertEqual(status, 401)
        self.assertEqual(self.changes_sent(), [])
        self.assertIsNone(self.n._read_job())

    def test_network_list_while_connected_asks_scan_only(self):
        self.home(live=False)
        for _ in range(2):
            status, _obj, _h = self.request("GET", "/api/wifi?scan=1")
            self.assertEqual(status, 200)
        scans = [c for c in self.fake.log if c.startswith("SCAN") and not c.startswith("SCAN_RESULTS")]
        self.assertEqual(scans, ["SCAN TYPE=ONLY", "SCAN TYPE=ONLY"])


if __name__ == "__main__":
    if os.getuid() == 0:
        sys.exit("refusing to run as root")
    unittest.main(warnings="ignore")
