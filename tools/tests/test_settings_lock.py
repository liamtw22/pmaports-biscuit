#!/usr/bin/env python3
"""The settings page's sign-in limits (device-amazon-biscuit
biscuit-settings.py): the per-address limit it always had, and the limit for
the account as a whole, counted over every address together, with the USB
link never locked.

The page is imported with importlib from its source file, so its __main__
block does not run. The device modules it imports (biscuit_system and the
others, the LED agent, netcfg, the effects module) are replaced by
stand-ins. The Lock cases call throttled() and note_failure() directly; the
SignIn cases serve the page's own Handler on 127.0.0.1 (clients from other
127.x addresses; Linux) with a password check that takes 0.2 s and send it
sign-ins side by side. Standard library only. Run from the repository root:

    python3 -I tools/tests/test_settings_lock.py -v

(Run as a script: with -I, "-m unittest PATH" cannot import the file.)
"""

import http.client
import importlib.machinery
import importlib.util
import ipaddress
import json
import os
import socket
import socketserver
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
SETTINGS = REPO / "device" / "testing" / "device-amazon-biscuit" / "biscuit-settings.py"
PORTAL = SETTINGS.with_name("biscuit-portal.py")
DEVICE_MODULES = ("biscuit_ring_config", "biscuit_services", "biscuit_system",
                  "biscuit_eq")
USB_PEER = "172.16.42.2"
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
        spec = real_spec("biscuit_settings", SETTINGS)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    _MOD["mod"] = mod
    return mod


class Lock(unittest.TestCase):
    def setUp(self):
        self.s = settings()
        self.s._failures.clear()
        self.s._account_failures.clear()
        self.s._account_locked_until[0] = 0.0
        self.log = mock.patch.object(self.s._LOGGER, "warning").start()
        self.addCleanup(mock.patch.stopall)

    def test_constants(self):
        self.assertEqual(self.s.ACCOUNT_LOCK_AFTER, 10)
        self.assertEqual(self.s.ACCOUNT_WINDOW_S, 900)
        self.assertEqual(self.s.ACCOUNT_LOCK_S, 600)
        # The per-address limit is unchanged.
        self.assertEqual(self.s.LOCKOUT_AFTER, 5)
        self.assertEqual(self.s.LOCKOUT_S, 300)

    def test_nine_from_nine_addresses_do_not_lock(self):
        for i in range(9):
            self.s.note_failure("198.51.100.%d" % (i + 1))
        self.assertFalse(self.s.throttled("198.51.100.10"))
        for i in range(9):
            self.assertFalse(self.s.throttled("198.51.100.%d" % (i + 1)))
        self.log.assert_not_called()

    def test_tenth_failure_locks_every_address_but_usb(self):
        for i in range(10):
            self.s.note_failure("198.51.100.%d" % (i + 1))
        for addr in ("198.51.100.1", "198.51.100.10", "203.0.113.7",
                     "192.0.2.200", "?"):
            self.assertTrue(self.s.throttled(addr), addr)
        self.assertFalse(self.s.throttled(USB_PEER))
        self.assertFalse(self.s.throttled("172.16.42.254"))
        self.log.assert_called_once()
        self.assertIn("paused", self.log.call_args[0][0])
        # The counter starts again after a lock.
        self.assertEqual(self.s._account_failures, [])

    def test_lock_ends(self):
        with mock.patch.object(self.s, "ACCOUNT_LOCK_S", 1):
            for i in range(10):
                self.s.note_failure("198.51.100.%d" % (i + 1))
            self.assertTrue(self.s.throttled("203.0.113.7"))
            time.sleep(1.1)
            self.assertFalse(self.s.throttled("203.0.113.7"))

    def test_window(self):
        """Failures older than the window do not count."""
        with mock.patch.object(self.s, "ACCOUNT_WINDOW_S", 1):
            for i in range(9):
                self.s.note_failure("198.51.100.%d" % (i + 1))
            time.sleep(1.1)
            self.s.note_failure("198.51.100.10")
            self.assertFalse(self.s.throttled("203.0.113.7"))
            self.assertEqual(len(self.s._account_failures), 1)

    def test_per_address_limit_still_applies(self):
        for _ in range(5):
            self.s.note_failure("198.51.100.1")
        self.assertTrue(self.s.throttled("198.51.100.1"))
        self.assertFalse(self.s.throttled("198.51.100.2"))

    def test_usb_link_keeps_its_per_address_limit(self):
        """The USB link is exempt from the account lock only."""
        for _ in range(5):
            self.s.note_failure(USB_PEER)
        self.assertTrue(self.s.throttled(USB_PEER))

    def test_usb_peer(self):
        self.assertTrue(self.s._usb_peer(USB_PEER))
        self.assertFalse(self.s._usb_peer("172.16.43.2"))
        self.assertFalse(self.s._usb_peer("?"))
        self.assertFalse(self.s._usb_peer(""))


class SignIn(unittest.TestCase):
    """The limits as the page applies them, with requests that overlap."""

    RIGHT = "right password 123"

    def setUp(self):
        self.s = settings()
        try:
            with socket.socket() as sock:
                sock.bind(("127.0.0.2", 0))
        except OSError as err:
            self.skipTest(f"no 127.0.0.2 here: {err}")
        self.s._failures.clear()
        self.s._account_failures.clear()
        self.s._account_locked_until[0] = 0.0
        self.calls = []
        self.calls_lock = threading.Lock()

        def verify(user, password):
            with self.calls_lock:
                self.calls.append(user)
            time.sleep(0.2)
            return password == self.RIGHT

        for name, value in (("verify_password", verify),
                            ("shipped_refused", lambda *a, **k: False),
                            ("unseal", lambda body, addr: body),
                            ("USB_NET", ipaddress.ip_network("127.0.9.0/24"))):
            patcher = mock.patch.object(self.s, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        for name in ("warning", "info"):
            patcher = mock.patch.object(self.s._LOGGER, name)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = mock.patch.object(self.s.Handler, "log_message", lambda *a: None)
        patcher.start()
        self.addCleanup(patcher.stop)

        class Server(socketserver.ThreadingTCPServer):
            daemon_threads = True
            allow_reuse_address = True

        self.srv = Server(("127.0.0.1", 0), self.s.Handler)
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def login(self, source, password="wrong password 1"):
        conn = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=60,
                                          source_address=(source, 0))
        try:
            body = json.dumps({"username": "owner", "password": password})
            conn.request("POST", "/login", body, {"Content-Type": "application/json"})
            return conn.getresponse().status
        finally:
            conn.close()

    def burst(self, sources):
        """One sign-in from each source, all started together."""
        statuses = [None] * len(sources)

        def one(i):
            statuses[i] = self.login(sources[i])

        threads = [threading.Thread(target=one, args=(i,)) for i in range(len(sources))]
        for t in threads:
            t.start()
            time.sleep(0.005)
        for t in threads:
            t.join(120)
        return statuses

    def test_overlapping_sign_ins_from_one_address(self):
        statuses = self.burst(["127.0.0.2"] * 30)
        self.assertEqual(len(self.calls), self.s.LOCKOUT_AFTER,
                         f"{len(self.calls)} password checks from one address")
        self.assertEqual(statuses.count(401), self.s.LOCKOUT_AFTER)
        self.assertEqual(statuses.count(429), 30 - self.s.LOCKOUT_AFTER)

    def test_overlapping_sign_ins_from_many_addresses(self):
        sources = ["127.0.1.%d" % (i + 1) for i in range(30)]
        statuses = self.burst(sources)
        self.assertEqual(len(self.calls), self.s.ACCOUNT_LOCK_AFTER,
                         f"{len(self.calls)} password checks in all")
        self.assertEqual(statuses.count(429), 30 - self.s.ACCOUNT_LOCK_AFTER)
        # Locked: the right password from anywhere but the USB link waits,
        self.assertEqual(self.login("127.0.2.1", self.RIGHT), 429)
        # and over the USB link it signs in.
        self.assertEqual(self.login("127.0.9.2", self.RIGHT), 200)

    def test_signed_in_browser_during_the_lock(self):
        """The password asked again by a signed-in browser (before an update,
        an erase, an SSH change) is checked by its own address's limit only."""
        for i in range(self.s.ACCOUNT_LOCK_AFTER):
            self.s.note_failure("198.51.100.%d" % (i + 1))
        self.assertTrue(self.s.throttled("203.0.113.7"))
        handler = object.__new__(self.s.Handler)
        handler.client_address = ("203.0.113.7", 50000)
        handler._cookie_token = lambda: "tok"
        with mock.patch.dict(self.s._sessions, {"tok": {"user": "owner"}}):
            self.assertIsNone(handler._reauth({"password": self.RIGHT}))
            self.assertEqual(handler._reauth({"password": "wrong password 1"}),
                             "That is not the password.")
            for _ in range(self.s.LOCKOUT_AFTER - 1):
                handler._reauth({"password": "wrong password 1"})
            self.assertEqual(handler._reauth({"password": self.RIGHT}),
                             "Too many attempts. Wait a few minutes.")


class SignedOutBody(unittest.TestCase):
    """A signed-out POST with a body gets the whole refusal, not a reset; so
    does a sign-in that is throttled (429)."""

    def setUp(self):
        self.s = settings()
        self.ran = []
        for name, value in (("_run_fixed", lambda *a, **k: self.ran.append(a) or (0, b"")),
                            ("unseal", lambda body, addr: body)):
            patcher = mock.patch.object(self.s, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = mock.patch.object(self.s.Handler, "log_message", lambda *a: None)
        patcher.start()
        self.addCleanup(patcher.stop)

        class Server(socketserver.ThreadingTCPServer):
            daemon_threads = True
            allow_reuse_address = True

        self.srv = Server(("127.0.0.1", 0), self.s.Handler)
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def post(self, body, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=20)
        try:
            conn.request("POST", "/api/antenna", body,
                         dict({"Content-Type": "application/json", "Connection": "close"},
                              **(headers or {})))
            r = conn.getresponse()
            return r.status, r.getheader("Set-Cookie"), r.read()
        finally:
            conn.close()

    def test_body_is_read_and_the_401_arrives(self):
        body = json.dumps({"action": "set", "choice": "b", "pad": "x" * 60000})
        for _ in range(12):
            status, cookie, data = self.post(body)
            self.assertEqual(status, 401)
            self.assertEqual(json.loads(data), {"error": "not authenticated"})
            self.assertIsNone(cookie)
        self.assertEqual(self.ran, [])

    def test_body_does_not_spoil_the_next_request(self):
        """On one kept-open connection the body is not read as the next request."""
        conn = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=20)
        try:
            for _ in range(3):
                conn.request("POST", "/api/antenna", json.dumps({"action": "set", "pad": "x" * 5000}),
                             {"Content-Type": "application/json"})
                r = conn.getresponse()
                self.assertEqual((r.status, json.loads(r.read())),
                                 (401, {"error": "not authenticated"}))
        finally:
            conn.close()
        self.assertEqual(self.ran, [])

    def test_throttled_sign_in_reads_its_body(self):
        """A throttled POST /login answers 429 before checking anything, and
        on a kept-open connection its body must not be read as the next
        request (which answered 400 and ended the connection)."""
        body = json.dumps({"username": "user", "password": "x" * 5000})
        with mock.patch.object(self.s, "throttled", return_value=True):
            conn = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=20)
            try:
                for _ in range(3):
                    conn.request("POST", "/login", body, {"Content-Type": "application/json"})
                    r = conn.getresponse()
                    data = r.read()
                    self.assertEqual(r.status, 429, data[:80])
                    self.assertEqual(json.loads(data), {"error": "too many attempts; wait a few minutes"})
            finally:
                conn.close()
        self.assertEqual(self.ran, [])

    def test_larger_or_bad_length_still_answers(self):
        for length in ("70000", "-1", "abc"):
            sock = socket.create_connection(("127.0.0.1", self.srv.server_address[1]), timeout=20)
            try:
                sock.sendall(("POST /api/antenna HTTP/1.1\r\nHost: x\r\nConnection: close\r\n"
                              "Content-Length: %s\r\n\r\n{}" % length).encode())
                got = b""
                while True:
                    chunk = sock.recv(4096)
                    if not chunk:
                        break
                    got += chunk
            finally:
                sock.close()
            self.assertTrue(got.startswith(b"HTTP/1.1 401"), got[:40])
        self.assertEqual(self.ran, [])


class Length(unittest.TestCase):
    """New passwords need 10 characters, on the server and in the page."""

    def test_source(self):
        src = SETTINGS.read_text(encoding="utf-8")
        self.assertIn('if len(new) < 10 or "\\n" in new', src)
        self.assertIn("at least 10 characters, on one line", src)
        self.assertIn("if (v.next.length < 10)", src)
        self.assertNotIn("if len(new) < 8", src)
        # The Wi-Fi password keeps the WPA rule.
        self.assertIn("v.psk.length < 8", src)

    def test_portal_fields(self):
        """The setup portal's account and reset fields (its server check is
        tested in test_portal_presence.py, test_15)."""
        src = PORTAL.read_text(encoding="utf-8")
        self.assertEqual(src.count('minlength="10"'), 4)
        self.assertEqual(src.count("At least 10 characters."), 1)
        self.assertEqual(src.count("least 10 characters.</p>"), 2)
        self.assertIn('if len(password) < 10 or "\\n" in password', src)
        # The Wi-Fi passphrase field keeps the WPA rule.
        self.assertEqual(src.count('minlength="8"'), 1)


if __name__ == "__main__":
    unittest.main()
