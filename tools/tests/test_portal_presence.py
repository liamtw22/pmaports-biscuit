#!/usr/bin/env python3
"""The setup portal's confirmation at the Echo (device-amazon-biscuit
biscuit-portal.py), checked against the real handlers with no Echo: the
button presses come from a fake key device (Presence.press() called here),
time from a fake clock, and two phones are two loopback source addresses
(127.0.0.2 and 127.0.0.3). The form's encryption is replaced by a fake key
that "opens" base64-encoded JSON, so what is tested is everything the portal
does with a sealed form, not NaCl itself (SealedForReal does use NaCl when
PyNaCl is installed).

Linux only, standard library only. Run from the repository root:

    python3 -I tools/tests/test_portal_presence.py -v [Class[.test]]

(Run as a script: with -I, "-m unittest PATH" cannot import the file.)

The portal is imported with importlib from its source file, so its
__main__ block does not run. Nothing here writes outside a temporary
directory, and the server listens on 127.0.0.1 only. Bind.test_namespace
needs unprivileged user namespaces (unshare -rn) and is skipped without them.
"""

import base64
import hashlib
import http.client
import importlib.util
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
PORTAL = REPO / "device" / "testing" / "device-amazon-biscuit" / "biscuit-portal.py"
PHONE_A, PHONE_B = "127.0.0.2", "127.0.0.3"
_MOD = {}


def portal():
    """The module under test, imported once."""
    if "mod" not in _MOD:
        if not sys.platform.startswith("linux"):
            raise unittest.SkipTest("the portal runs on Linux only")
        spec = importlib.util.spec_from_file_location("biscuit_portal", PORTAL)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _MOD["mod"] = mod
    return _MOD["mod"]


class FakeKey:
    """SetupKey's interface; a "box" is base64 of the JSON text."""

    def __init__(self, available=True):
        self.available = available

    def public_b64(self):
        return ""

    def open(self, blob):
        try:
            data = json.loads(base64.b64decode(blob, validate=True).decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as err:
            raise ValueError("not a box: %s" % err)
        if not isinstance(data, dict):
            raise ValueError("payload is not an object")
        return data


class FakeTime:
    """monotonic() and sleep() for the portal; sleep() moves the clock on at
    once and records how long it was asked for. on_sleep runs once, inside
    the sleeping request, to act "while it waits"."""

    def __init__(self):
        self.now = 10000.0
        self.slept = []
        self.on_sleep = None
        self.lock = threading.Lock()

    def monotonic(self):
        with self.lock:
            return self.now

    def advance(self, seconds):
        with self.lock:
            self.now += seconds

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.advance(seconds)
        hook, self.on_sleep = self.on_sleep, None
        if hook:
            hook()

    @staticmethod
    def time():
        return time.time()


def seal(obj):
    return base64.b64encode(json.dumps(obj).encode("utf-8")).decode("ascii")


class PortalCase(unittest.TestCase):
    """One portal per test, on 127.0.0.1, bound to lo."""

    real_time = False

    def setUp(self):
        P = self.P = portal()
        self.tmp = tempfile.mkdtemp(prefix="portal-test-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        apps = os.path.join(self.tmp, "apps.json")
        with open(apps, "w", encoding="utf-8") as fh:
            json.dump({"apps": [{"id": "voice", "label": "Voice assistant",
                                 "packages": ["biscuit-voice"], "summary": "Talk."}]}, fh)
        zones = os.path.join(self.tmp, "zone1970.tab")
        with open(zones, "w", encoding="utf-8") as fh:
            fh.write("GB\t+513030-0000731\tEurope/London\n")
        self.run_dir = os.path.join(self.tmp, "run")
        os.makedirs(self.run_dir)
        self.clock = time if self.real_time else FakeTime()
        self.earcons = []
        fake_subprocess = types.SimpleNamespace(
            Popen=lambda argv, **kw: self.earcons.append(list(argv)),
            DEVNULL=subprocess.DEVNULL)
        self.account = {"needs": True, "owner": ""}
        patches = [
            mock.patch.object(P, "RUNDIR", self.run_dir),
            mock.patch.object(P, "APPS_FILE", apps),
            mock.patch.object(P, "ZONE_TAB", zones),
            mock.patch.object(P, "KEY", FakeKey()),
            mock.patch.object(P, "time", self.clock),
            mock.patch.object(P, "subprocess", fake_subprocess),
            mock.patch.object(P, "PRESENCE", P.Presence()),
            mock.patch.object(P, "SAVES", P.Throttle()),
            mock.patch.object(P, "_chime", {"last": -1e9}),
            mock.patch.object(P, "SETUP_IFACE", "lo"),
            mock.patch.object(P, "needs_account", lambda: self.account["needs"]),
            mock.patch.object(P, "owner", lambda: self.account["owner"]),
            mock.patch.object(P.Presence, "device",
                              staticmethod(lambda: "/dev/input/event-fake")),
            mock.patch.object(P.Presence, "_read", lambda self, path: None),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.server = P.Server(("127.0.0.1", 0), P.Portal)
        self.port = self.server.server_address[1]
        t = threading.Thread(target=self.server.serve_forever, daemon=True)
        t.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    # -- talking to it as a phone -------------------------------------------

    def request(self, src, method, path, body=None, timeout=30):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout,
                                          source_address=(src, 0))
        try:
            headers = {"Content-Type": "application/x-www-form-urlencoded"} if body is not None else {}
            conn.request(method, path, body=body, headers=headers)
            r = conn.getresponse()
            return r.status, r.read().decode("utf-8")
        finally:
            conn.close()

    def start(self, src):
        """Start a check as the page does: returns (id, proof)."""
        secret = os.urandom(32)
        status, text = self.request(src, "POST", "/presence/start",
                                    "hash=" + hashlib.sha512(secret).hexdigest())
        self.assertEqual(status, 200, text)
        return json.loads(text)["id"], secret.hex()

    def press(self, n=2):
        for _ in range(n):
            self.P.PRESENCE.press()

    def state(self, src, cid):
        status, text = self.request(src, "GET", "/presence?id=" + urllib.parse.quote(cid))
        return status, json.loads(text)

    def form(self, check=None, **fields):
        data = {"ssid_pick": "HomeNet", "ssid_other": "", "psk": "correct horse",
                "name": "kitchen", "user": "alice", "pass": "secretpass1",
                "pass2": "secretpass1", "heard": "1", "tz": "Europe/London",
                "region": "GB", "port": "8080", "presence": "", "proof": ""}
        if check:
            data["presence"], data["proof"] = check
        data.update(fields)
        return {k: v for k, v in data.items() if v is not None}

    def save(self, src, sealed, plain=None, raw=None):
        if raw is None:
            body = {"enc": seal(sealed)} if sealed is not None else {}
            body.update(plain or {})
            raw = urllib.parse.urlencode(body, doseq=True)
        return self.request(src, "POST", "/save", raw)

    def proven(self, src):
        """A check from src, pressed twice and older than the hold."""
        check = self.start(src)
        self.press()
        self.wait_hold()
        return check

    def wait_hold(self):
        if self.real_time:
            time.sleep(self.P.Presence.HOLD + 0.1)
        else:
            self.clock.advance(self.P.Presence.HOLD + 0.1)

    # -- what it left behind --------------------------------------------------

    def run_file(self, name):
        return os.path.join(self.run_dir, name)

    def wait_submitted(self):
        # Written just after the answer is on the wire.
        for _ in range(100):
            if os.path.exists(self.run_file("submitted")):
                return True
            time.sleep(0.02)
        return False

    def assertRefused(self, result, kind):
        status, text = result
        self.assertEqual(status, 400, text[:300])
        self.assertIn('data-kind="%s"' % kind, text)
        self.assertIn(self.P.html.escape(self.P.ERROR_TEXT[kind]), text)

    def assertAccepted(self, result):
        status, text = result
        self.assertEqual(status, 200, re.findall(r'data-kind="[a-z]+"', text) or text[:300])
        self.assertIn("<title>Connecting</title>", text)
        self.assertTrue(self.wait_submitted())

    def assertNothingWritten(self):
        for name in ("submitted", "account_user", "account_pass", "psk", "ssid_choice"):
            self.assertFalse(os.path.exists(self.run_file(name)), name)


class Confirmation(PortalCase):

    def test_01_no_check_refused(self):
        self.assertRefused(self.save(PHONE_A, self.form()), "presence")
        self.assertNothingWritten()

    def test_02_proven_check_accepted(self):
        check = self.proven(PHONE_A)
        self.assertAccepted(self.save(PHONE_A, self.form(check)))
        for name in ("account_user", "account_pass", "psk"):
            self.assertEqual(os.stat(self.run_file(name)).st_mode & 0o777, 0o600, name)
        with open(self.run_file("account_user")) as fh:
            self.assertEqual(fh.read(), "alice")
        with open(self.run_file("ssid_choice")) as fh:
            self.assertEqual(fh.read(), "HomeNet")

    def test_03_repeat_within_60s_received(self):
        check = self.proven(PHONE_A)
        self.assertAccepted(self.save(PHONE_A, self.form(check)))
        os.utime(self.run_file("account_user"), (1, 1))
        os.remove(self.run_file("submitted"))
        self.clock.advance(30)
        status, text = self.save(PHONE_A, self.form(check))
        self.assertEqual(status, 200)
        self.assertIn("<h1>Received</h1>", text)
        self.assertEqual(os.stat(self.run_file("account_user")).st_mtime, 1)
        time.sleep(0.2)
        self.assertFalse(os.path.exists(self.run_file("submitted")))

    def test_04_repeat_after_61s_refused(self):
        check = self.proven(PHONE_A)
        self.assertAccepted(self.save(PHONE_A, self.form(check)))
        self.clock.advance(61)
        self.assertRefused(self.save(PHONE_A, self.form(check)), "presence")

    def test_05_proof_from_another_phone_refused(self):
        check = self.proven(PHONE_A)
        self.assertRefused(self.save(PHONE_B, self.form(check)), "presence")
        # ...and the owner's own save still works afterwards.
        self.assertAccepted(self.save(PHONE_A, self.form(check)))

    def test_05b_copy_of_accepted_save_from_another_phone_refused(self):
        check = self.proven(PHONE_A)
        self.assertAccepted(self.save(PHONE_A, self.form(check)))
        self.assertRefused(self.save(PHONE_B, self.form(check)), "presence")

    def test_05c_wrong_secret_refused(self):
        cid, _proof = self.proven(PHONE_A)
        self.assertRefused(self.save(PHONE_A, self.form((cid, os.urandom(32).hex()))), "presence")
        self.assertRefused(self.save(PHONE_A, self.form((cid, ""))), "presence")

    def test_06_two_checks_neither_counts(self):
        a = self.start(PHONE_A)
        b = self.start(PHONE_B)
        self.press()
        self.wait_hold()
        self.assertRefused(self.save(PHONE_A, self.form(a)), "presence")
        self.assertRefused(self.save(PHONE_B, self.form(b)), "presence")
        self.assertTrue(self.state(PHONE_A, a[0])[1]["contested"])

    def test_07_check_started_later_voids_earlier_proof(self):
        b = self.start(PHONE_B)
        self.press()                         # B's check is proven...
        a = self.start(PHONE_A)              # ...and A's Start contests it
        self.wait_hold()
        self.assertRefused(self.save(PHONE_B, self.form(b)), "presence")
        status, st = self.state(PHONE_B, b[0])
        self.assertEqual(status, 200)
        self.assertTrue(st["contested"])
        self.assertFalse(st["done"])
        # A's own check started after the presses: it has none, and is contested.
        self.assertTrue(self.state(PHONE_A, a[0])[1]["contested"])
        self.assertRefused(self.save(PHONE_A, self.form(a)), "presence")

    def test_07b_second_phone_cannot_collect_first_phones_presses(self):
        a = self.start(PHONE_A)
        self.press()
        b = self.start(PHONE_B)              # after the presses
        self.press()                         # someone presses again for B
        self.wait_hold()
        self.assertRefused(self.save(PHONE_B, self.form(b)), "presence")
        self.assertRefused(self.save(PHONE_A, self.form(a)), "presence")

    def test_08_fresh_proof_waits_for_the_hold(self):
        self.assertEqual(self.P.Presence.HOLD, 20)
        check = self.start(PHONE_B)
        self.press()
        self.clock.advance(0.2)
        self.assertAccepted(self.save(PHONE_B, self.form(check)))
        self.assertEqual(len(self.clock.slept), 1)
        self.assertGreaterEqual(self.clock.slept[0], 19.8)
        self.assertLessEqual(self.clock.slept[0], 20.1)

    def test_08a_consume_itself_refuses_a_fresh_proof(self):
        presence = self.P.PRESENCE
        cid, proof = self.start(PHONE_A)
        self.press()
        self.clock.advance(19.9)
        self.assertGreater(presence.hold_left(cid), 0)
        self.assertFalse(presence.consume(cid, proof, PHONE_A))
        self.clock.advance(0.2)
        self.assertEqual(presence.hold_left(cid), 0)
        self.assertTrue(presence.consume(cid, proof, PHONE_A))
        self.assertFalse(presence.consume(cid, proof, PHONE_A))
        self.assertTrue(presence.repeat(cid, proof, PHONE_A))
        self.assertFalse(presence.repeat(cid, proof, PHONE_B))

    def test_08b_start_during_the_hold_refuses_the_save(self):
        check = self.start(PHONE_B)
        self.press()
        self.clock.advance(0.2)
        other = hashlib.sha512(os.urandom(32)).hexdigest()
        self.clock.on_sleep = lambda: self.P.PRESENCE.start(PHONE_A, other)
        self.assertRefused(self.save(PHONE_B, self.form(check)), "presence")
        self.assertGreaterEqual(sum(self.clock.slept), 19.8)
        self.assertNothingWritten()

    def test_09_only_the_sealed_form_is_read(self):
        check = self.proven(PHONE_A)
        plain = {"ssid_pick": "B", "user": "mallory", "pkg": "voice", "port": "9999",
                 "presence": "x", "proof": "y", "heard": "1"}
        self.assertAccepted(self.save(PHONE_A, self.form(check, ssid_pick="A"), plain=plain))
        with open(self.run_file("ssid_choice")) as fh:
            self.assertEqual(fh.read(), "A")
        with open(self.run_file("account_user")) as fh:
            self.assertEqual(fh.read(), "alice")
        with open(self.run_file("packages")) as fh:
            self.assertEqual(fh.read(), "")
        with open(self.run_file("settings_port")) as fh:
            self.assertEqual(fh.read(), "8080")

    def test_09a_plain_fields_never_fill_gaps(self):
        check = self.proven(PHONE_A)
        sealed = self.form(check, port=None, region=None, tz=None, name=None)
        plain = {"port": "9999", "region": "US", "tz": "Europe/London", "name": "plainname"}
        self.assertAccepted(self.save(PHONE_A, sealed, plain=plain))
        self.assertFalse(os.path.exists(self.run_file("settings_port")))
        for name, want in (("region", ""), ("timezone", "")):
            with open(self.run_file(name)) as fh:
                self.assertEqual(fh.read(), want, name)
        with open(self.run_file("device_name")) as fh:
            self.assertNotEqual(fh.read(), "plainname")

    def test_09b_packages_from_the_sealed_list_only(self):
        check = self.proven(PHONE_A)
        self.assertAccepted(self.save(PHONE_A, self.form(check, pkg=["voice", 7, "nope"])))
        with open(self.run_file("packages")) as fh:
            self.assertEqual(fh.read(), "biscuit-voice")

    def test_09c_package_not_a_list_ignored(self):
        check = self.proven(PHONE_A)
        self.assertAccepted(self.save(PHONE_A, self.form(check, pkg="voice")))
        with open(self.run_file("packages")) as fh:
            self.assertEqual(fh.read(), "")

    def test_10_unsealed_or_bad_box_refused(self):
        check = self.proven(PHONE_A)
        plain = {k: v for k, v in self.form(check).items()}
        result = self.save(PHONE_A, None, plain=plain)
        self.assertRefused(result, "seal")
        self.assertIn("phone&#x27;s own browser", result[1])
        self.assertRefused(self.save(PHONE_A, None, raw="enc=%21%21notbase64"), "crypto")
        self.assertRefused(self.save(PHONE_A, None, raw="enc=" + seal([1, 2])), "crypto")
        self.assertNothingWritten()
        # None of that used the check up.
        self.assertAccepted(self.save(PHONE_A, self.form(check)))

    def test_10b_no_key_on_the_device_refused(self):
        check = self.proven(PHONE_A)
        with mock.patch.object(self.P, "KEY", FakeKey(available=False)):
            self.assertRefused(self.save(PHONE_A, self.form(check)), "seal")
            status, page = self.request(PHONE_A, "GET", "/")
        self.assertIn(self.P.html.escape(self.P.ERROR_TEXT["seal"]), page)
        self.assertNothingWritten()

    def test_11_no_key_device_503(self):
        with mock.patch.object(self.P.Presence, "device", staticmethod(lambda: None)):
            status, text = self.request(PHONE_A, "POST", "/presence/start",
                                        "hash=" + "ab" * 64)
        self.assertEqual(status, 503)
        self.assertIn("setup cannot be finished here", json.loads(text)["error"])
        self.assertEqual(self.earcons, [])

    def test_12_saves_per_address_limited(self):
        for i in range(20):
            self.assertRefused(self.save(PHONE_A, None, raw="x=%d" % i), "seal")
            self.clock.advance(1)
        self.assertRefused(self.save(PHONE_A, None, raw="x=21"), "busy")
        self.assertRefused(self.save(PHONE_B, None, raw="x=1"), "seal")
        self.clock.advance(600)
        self.assertRefused(self.save(PHONE_A, None, raw="x=22"), "seal")

    def test_12c_body_length_outside_the_bound_refused(self):
        """A negative or too large Content-Length is answered at once with 413,
        not read until the phone closes."""
        for length in ("-1", str(64 * 1024 + 1)):
            with socket.create_connection(("127.0.0.1", self.port), timeout=3,
                                          source_address=(PHONE_A, 0)) as sock:
                sock.sendall(("POST /save HTTP/1.1\r\nHost: 192.168.4.1\r\n"
                              "Content-Type: application/x-www-form-urlencoded\r\n"
                              "Content-Length: %s\r\n\r\nx=1" % length).encode())
                try:
                    answer = sock.recv(64)
                except socket.timeout:
                    answer = b""
            self.assertTrue(answer.startswith(b"HTTP/1.0 413") or answer.startswith(b"HTTP/1.1 413"),
                            f"Content-Length {length}: {answer!r}")
        self.assertNothingWritten()

    def test_12b_two_quick_saves_not_busy(self):
        check = self.proven(PHONE_A)
        self.assertRefused(self.save(PHONE_A, self.form(check, user="root")), "user")
        self.clock.advance(0.5)
        self.assertAccepted(self.save(PHONE_A, self.form(check)))

    def test_13_start_plays_the_sound_rate_limited(self):
        self.start(PHONE_A)
        self.assertEqual(self.earcons, [["/usr/bin/biscuit-earcon", "setup_mode"]])
        self.start(PHONE_B)
        self.assertEqual(len(self.earcons), 1)
        status, _ = self.request(PHONE_A, "GET", "/chime")
        self.assertEqual(status, 429)
        self.clock.advance(3.1)
        self.start(PHONE_A)
        self.assertEqual(len(self.earcons), 2)

    def test_13b_failed_start_plays_nothing(self):
        status, _ = self.request(PHONE_A, "POST", "/presence/start", "hash=short")
        self.assertEqual(status, 400)
        self.start(PHONE_A)
        status, _ = self.request(PHONE_A, "POST", "/presence/start",
                                 "hash=" + "ab" * 64)
        self.assertEqual(status, 429)                 # START_GAP
        self.assertEqual(len(self.earcons), 1)

    def test_14_control_characters_and_long_names_refused(self):
        check = self.proven(PHONE_A)
        for ssid in ("a\nb", "a\x7fb", "a\tb", "a" * 33, "é" * 16 + "a"):
            self.assertRefused(self.save(PHONE_A, self.form(check, ssid_pick=ssid)), "ssid")
        self.assertRefused(self.save(PHONE_A, self.form(
            check, ssid_pick="__other__", ssid_other="x\x1by")), "ssid")
        for psk in ("abc\ndefghij", "\tpassword", "pass\x7fword", "short", "x" * 64):
            self.assertRefused(self.save(PHONE_A, self.form(check, psk=psk)), "auth")
        self.assertNothingWritten()
        ssid = "Häuschen WLAN über dem Dach"
        ssid += "x" * (32 - len(ssid.encode("utf-8")))
        self.assertEqual(len(ssid.encode("utf-8")), 32)
        self.assertAccepted(self.save(PHONE_A, self.form(check, ssid_pick=ssid)))
        with open(self.run_file("ssid_choice"), encoding="utf-8") as fh:
            self.assertEqual(fh.read(), ssid)

    def test_14b_device_name_cleaned_not_refused(self):
        check = self.proven(PHONE_A)
        self.assertAccepted(self.save(PHONE_A, self.form(check, name="my\necho\x00" + "y" * 60)))
        with open(self.run_file("device_name")) as fh:
            name = fh.read()
        self.assertRegex(name, r"^[A-Za-z0-9-]{1,32}$")

    def test_15_password_minimum(self):
        need = int(re.search(r"at least (\d+) characters", self.P.ERROR_TEXT["pass"]).group(1))
        check = self.proven(PHONE_A)
        short = "p" * (need - 1)
        self.assertRefused(self.save(PHONE_A, self.form(check, **{"pass": short, "pass2": short})), "pass")
        enough = "p" * need
        self.assertAccepted(self.save(PHONE_A, self.form(check, **{"pass": enough, "pass2": enough})))

    def test_16_state_of_used_and_old_checks(self):
        check = self.proven(PHONE_A)
        self.assertTrue(self.state(PHONE_A, check[0])[1]["done"])
        self.assertAccepted(self.save(PHONE_A, self.form(check)))
        st = self.state(PHONE_A, check[0])[1]
        self.assertFalse(st["done"])
        old = self.start(PHONE_B)
        self.press()
        self.clock.advance(901)
        st = self.state(PHONE_B, old[0])[1]
        self.assertTrue(st["expired"])
        self.assertFalse(st["done"])
        self.assertRefused(self.save(PHONE_B, self.form(old)), "presence")

    def test_17_unknown_check_404(self):
        status, st = self.state(PHONE_A, "nope")
        self.assertEqual(status, 404)


class Bounces(PortalCase):
    """A form the Echo bounces keeps its check: no new presses."""

    def test_mistyped_fields_then_accepted(self):
        check = self.proven(PHONE_A)
        presses = []
        with mock.patch.object(self.P.PRESENCE, "press", lambda: presses.append(1)):
            self.assertRefused(self.save(PHONE_A, self.form(check, user="root")), "user")
            self.assertRefused(self.save(PHONE_A, self.form(check, user="Bad!")), "user")
            self.assertRefused(self.save(PHONE_A, self.form(check, port="22")), "port")
            self.assertRefused(self.save(PHONE_A, self.form(check, psk="short")), "auth")
            self.assertRefused(self.save(PHONE_A, self.form(check, pass2="different1")), "mismatch")
            self.assertRefused(self.save(PHONE_A, self.form(check, heard="")), "heard")
            self.assertRefused(self.save(PHONE_A, self.form(check, ssid_pick="", ssid_other="")), "ssid")
            self.assertTrue(self.state(PHONE_A, check[0])[1]["done"])
            self.assertNothingWritten()
            self.assertAccepted(self.save(PHONE_A, self.form(check)))
        self.assertEqual(presses, [])

    def test_bounced_page_marks_the_kind(self):
        status, text = self.save(PHONE_A, self.form(user="root"))
        # No check at all: the account check runs first, the presence check last.
        self.assertRefused((status, text), "user")
        status, text = self.save(PHONE_A, self.form())
        self.assertRefused((status, text), "presence")

    def test_skip_sound_accepted(self):
        check = self.proven(PHONE_A)
        self.assertAccepted(self.save(PHONE_A, self.form(check, heard="skip")))


class JoinResults(PortalCase):
    """What biscuit-setup.sh's join() writes as its result is shown on the
    next pass: each key it can write has a text, under that key."""

    def test_each_result_is_shown(self):
        # The keys as biscuit-setup.sh spells them; a renamed or missing one
        # would leave the next pass without a reason.
        for kind in ("auth", "notfound", "dhcp", "restart", "wpsheld", "store"):
            with self.subTest(kind=kind):
                with open(self.run_file("last_error"), "w") as fh:
                    fh.write(kind)
                status, page = self.request(PHONE_A, "GET", "/")
                self.assertEqual(status, 200)
                self.assertIn('data-kind="%s"' % kind, page)
                self.assertIn(self.P.html.escape(self.P.ERROR_TEXT[kind]), page)

    def test_setup_writes_these_keys(self):
        setup = (Path(__file__).resolve().parents[2] / "device" / "testing" /
                 "device-amazon-biscuit" / "biscuit-setup.sh").read_text(encoding="utf-8")
        written = set(re.findall(r'echo "?([a-z]+)"? > "\$RUNDIR/result"', setup))
        self.assertEqual(written, {"auth", "notfound", "dhcp", "restart", "wpsheld", "store", "ok"})
        for kind in written - {"ok"}:
            self.assertIn(kind, self.P.ERROR_TEXT)


class Account(PortalCase):
    """A device that already has an account: Wi-Fi changes and resets."""

    def setUp(self):
        super().setUp()
        self.account.update(needs=False, owner="alice")

    def test_page_does_not_name_the_account(self):
        status, page = self.request(PHONE_A, "GET", "/")
        self.assertEqual(status, 200)
        self.assertNotIn("alice", page)
        self.assertIn("This Echo already has an account.", page)
        step3 = page.split('data-step="3"', 1)[1].split("</section>", 1)[0]
        self.assertIn('id="presence-start"', step3)
        self.assertIn('id="presencebox"', step3)
        self.assertIn("Apps and confirm", page)
        self.assertEqual(page.count('id="presence-start"'), 1)

    def test_wifi_change_needs_the_check(self):
        form = self.form(user=None, **{"pass": None, "pass2": None})
        self.assertRefused(self.save(PHONE_A, form), "presence")
        self.assertNothingWritten()
        check = self.proven(PHONE_A)
        self.assertAccepted(self.save(PHONE_A, self.form(check, user=None, **{"pass": None, "pass2": None})))
        self.assertFalse(os.path.exists(self.run_file("account_user")))
        self.assertFalse(os.path.exists(self.run_file("account_pass")))

    def test_reset_with_check(self):
        check = self.proven(PHONE_A)
        result = self.save(PHONE_A, self.form(check, user=None, reset="1"))
        self.assertAccepted(result)
        with open(self.run_file("account_reset")) as fh:
            self.assertEqual(fh.read(), "alice")
        with open(self.run_file("account_pass")) as fh:
            self.assertEqual(fh.read(), "secretpass1")

    def test_reset_without_check_refused(self):
        self.assertRefused(self.save(PHONE_A, self.form(user=None, reset="1")), "presence")
        self.assertNothingWritten()


class DoubleTap(PortalCase):
    """Two copies of one save at once, with the real clock and a short hold."""

    real_time = True

    def test_concurrent_copies(self):
        with mock.patch.object(self.P.Presence, "HOLD", 0.5):
            cid, proof = self.start(PHONE_A)
            self.press()
            body = urllib.parse.urlencode({"enc": seal(self.form((cid, proof)))})
            results = []

            def post():
                results.append(self.request(PHONE_A, "POST", "/save", body))

            began = time.monotonic()
            threads = [threading.Thread(target=post) for _ in range(2)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(30)
            took = time.monotonic() - began
        self.assertEqual(sorted(s for s, _ in results), [200, 200])
        titles = sorted(re.search(r"<title>([^<]*)</title>", t).group(1) for _, t in results)
        self.assertEqual(titles, ["Connecting", "Received"])
        self.assertGreaterEqual(took, 0.45)
        self.assertTrue(self.wait_submitted())

    def test_real_sleep_hold(self):
        with mock.patch.object(self.P.Presence, "HOLD", 0.5):
            check = self.start(PHONE_A)
            self.press()
            began = time.monotonic()
            self.assertAccepted(self.save(PHONE_A, self.form(check)))
            self.assertGreaterEqual(time.monotonic() - began, 0.45)


class SealedForReal(PortalCase):
    """The real SetupKey, when PyNaCl is installed (it is on the Echo)."""

    def test_nacl_box(self):
        try:
            from nacl.public import Box, PrivateKey, PublicKey
        except ImportError:
            self.skipTest("PyNaCl is not installed")
        key = self.P.SetupKey()
        with mock.patch.object(self.P, "KEY", key):
            check = self.proven(PHONE_A)
            eph = PrivateKey.generate()
            server = PublicKey(base64.b64decode(key.public_b64()))
            nonce = os.urandom(24)
            ct = Box(eph, server).encrypt(json.dumps(self.form(check)).encode(), nonce).ciphertext
            blob = ".".join(base64.b64encode(x).decode() for x in (bytes(eph.public_key), nonce, ct))
            self.assertAccepted(self.save(PHONE_A, None, raw=urllib.parse.urlencode({"enc": blob})))


class Bind(unittest.TestCase):
    """The listening socket is bound to SETUP_IFACE."""

    def test_missing_interface_raises(self):
        P = portal()
        with mock.patch.object(P, "SETUP_IFACE", "nosuchif0"):
            with self.assertRaises(OSError):
                P.Server(("127.0.0.1", 0), P.Portal)

    def test_namespace(self):
        """d0 192.0.2.1/24 and d1 198.51.100.1/24 in a fresh network
        namespace: a client from d1's address reaching 192.0.2.1 (the packet
        arrives on lo) does not reach a portal bound to d0, and reaches an
        unbound server."""
        if not shutil.which("unshare") or not shutil.which("ip"):
            self.skipTest("unshare or ip missing")
        setup = ("set -e; ip link set lo up; "
                 "ip link add d0 type dummy; ip addr add 192.0.2.1/24 dev d0; ip link set d0 up; "
                 "ip link add d1 type dummy; ip addr add 198.51.100.1/24 dev d1; ip link set d1 up; ")
        cmd = ["unshare", "-rn", "sh", "-c",
               setup + 'exec "$0" -I "$1" --bind-child', sys.executable, str(Path(__file__).resolve())]
        try:
            out = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        except (OSError, subprocess.TimeoutExpired) as err:
            self.skipTest("unshare -rn did not run: %s" % err)
        if out.returncode != 0 and "BIND-RESULT" not in out.stdout:
            self.skipTest("unshare -rn not permitted here: %s" % out.stderr.strip()[-200:])
        line = [x for x in out.stdout.splitlines() if x.startswith("BIND-RESULT ")]
        self.assertTrue(line, out.stdout + out.stderr)
        res = json.loads(line[0].split(" ", 1)[1])
        print("\n    bound to d0: %s; unbound: %s" % (res["bound"], res["unbound"]), file=sys.stderr)
        self.assertIn(res["bound"], ("refused", "timed out"))
        self.assertEqual(res["unbound"], "connected")


def bind_child():
    """Inside the namespace: one portal bound to d0, one plain server."""
    import socketserver
    P = portal()
    P.SETUP_IFACE = "d0"

    def attempt(server_cls):
        srv = server_cls(("192.0.2.1", 0), P.Portal)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            c = socket.create_connection(("192.0.2.1", port), timeout=3,
                                         source_address=("198.51.100.1", 0))
            c.close()
            return "connected"
        except ConnectionRefusedError:
            return "refused"
        except socket.timeout:
            return "timed out"
        except OSError as err:
            return "error %s" % err
        finally:
            srv.shutdown()
            srv.server_close()

    class Plain(socketserver.ThreadingTCPServer):
        daemon_threads = True
        allow_reuse_address = True

    print("BIND-RESULT " + json.dumps({"bound": attempt(P.Server), "unbound": attempt(Plain)}))


if __name__ == "__main__":
    if sys.argv[1:] == ["--bind-child"]:
        bind_child()
    else:
        unittest.main()
