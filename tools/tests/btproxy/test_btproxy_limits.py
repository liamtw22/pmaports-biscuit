#!/usr/bin/env python3
"""The Bluetooth proxy's port (device-amazon-biscuit biscuit-btproxy.py): the
frame cap, the connection cap and the interface bind, checked against the real
ProxyConnection and ProxyServer with no Echo and no Bluetooth. The scanner
and the HCI monitor are fakes; clients are plain sockets on 127.0.0.1. Also
what Home Assistant discovers and is told (CS12): the mDNS record the proxy
writes while it is on, and its device information.

Needs only the standard library and the protobuf runtime (py3-protobuf on the
device, where the proxy runs on the same two vendored _pb2 files). Without
protobuf every case is skipped. Run from the repository root:

    python3 -I tools/tests/btproxy/test_btproxy_limits.py -v [Class[.test]]

(Run as a script: with -I, "-m unittest PATH" cannot import the file.)

The proxy is loaded from a temporary copy laid out as the package installs it
(biscuit-btproxy.py, active.py, aioesphomeapi_min/); the D-Bus module active.py
imports is replaced by an empty stub, since the passive proxy never calls it.

Every case prints PASS, FAIL or SKIP with its name, beside unittest's report.
"""

import ast
import atexit
import importlib.util
import logging
import os
import queue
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
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
DEV = REPO / "device" / "testing" / "device-amazon-biscuit"
LOOP = "127.0.0.1"
MAC = "02:00:00:00:00:01"       # made up (locally administered); what ProxyCase.server() reports
_PROXY = {}
_RETIRED = set()                # server threads of cases that have ended

# The settings page's port file and the port it means (as the voice
# assistant's own case lists them): None is no file.
PORT_CASES = [(None, 8080), ("8000\n", 8000), ("80\n", 80), ("1024", 1024), ("65535\n", 65535),
              ("", 8080), ("eighty", 8080), ("443\n", 8080), ("65536", 8080), ("-1", 8080),
              (b"\xff\xfe", 8080)]

# The release file and the name the settings page shows for it (None is no file).
RELEASE_CASES = [(None, ""), ("release=v1.1\nbuild=6-r353\n", "v1.1"),
                 ("release=v1.0.1\nbuild=6-r341\n", "v1.0.1"),
                 ("build=6-r353\nrelease=v1.1\n", "v1.1"),
                 ("release = v1.1 \n build = 6-r353 \n", "v1.1"),
                 ("release=v1.1-jr\nbuild=6-r353\n", "v1.1"), ("release=\nbuild=6-r353\n", ""),
                 ("release=v1.1-JR\nbuild=6-r353\n", ""), ("release=v1.1-jr2\nbuild=6-r353\n", ""),
                 ("release=v1.1\n", ""), ("release=v1.1\nbuild=r353\n", ""),
                 ("release=1.1\nbuild=6-r353\n", ""), (b"release=v1.1\xff\nbuild=6-r353\n", ""),
                 ("", "")]

# v1.0.x's static record, with the port its init script wrote after a change.
OLD_RECORD = """<?xml version="1.0" standalone='no'?>
<!DOCTYPE service-group SYSTEM "avahi-service.dtd">
<service-group>
  <name replace-wildcards="yes">%h Bluetooth Proxy</name>
  <service>
    <type>_esphomelib._tcp</type>
    <port>6055</port>
  </service>
</service-group>
"""


def tmpdir(prefix):
    """A temporary folder, under BISCUIT_TEST_TMP when that is set."""
    return Path(tempfile.mkdtemp(prefix=prefix, dir=os.environ.get("BISCUIT_TEST_TMP") or None))


def proxy():
    """The module under test, imported once from a copy laid out as installed."""
    if "mod" not in _PROXY:
        try:
            import google.protobuf  # noqa: F401
        except ImportError:
            raise unittest.SkipTest("the protobuf runtime is not installed")
        root = tmpdir("btproxy-tree-")
        atexit.register(shutil.rmtree, root, True)
        shutil.copy(DEV / "biscuit-btproxy.py", root / "biscuit-btproxy.py")
        shutil.copy(DEV / "biscuit-btproxy-active.py", root / "active.py")
        shutil.copytree(DEV / "btproxy", root / "aioesphomeapi_min")
        sys.modules["bluez"] = types.ModuleType("bluez")
        spec = importlib.util.spec_from_file_location(
            "biscuit_btproxy", root / "biscuit-btproxy.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        # Every path the proxy writes points into this copy for the whole run,
        # so a server thread that outlives its case never writes to /run or
        # /etc (on Windows: to \run or \etc of the current drive).
        system = root / "system"
        for name, rel in (("CONFIG", "btproxy.env"), ("STATE_DIR", "state"),
                          ("STATE", "state/state"), ("BT_BUSY_DIR", "busy"),
                          ("AVAHI_SERVICE", "avahi/biscuit-btproxy.service"),
                          ("SETTINGS_PORT_FILE", "settings-port"),
                          ("RELEASE_FILE", "release")):
            setattr(mod, name, str(system / rel))
        # serve() has no stop, so a case's server thread outlives the case. It
        # must not write its state into a later case's state file (that case
        # may be reading what main() wrote there).
        real_publish_state = mod.publish_state

        def publish_state(*args, **kwargs):
            if threading.current_thread() in _RETIRED:
                return None
            return real_publish_state(*args, **kwargs)

        mod.publish_state = publish_state
        _PROXY["mod"] = mod
    return _PROXY["mod"]


def page_system():
    """biscuit_system as the settings page imports it, from the device folder."""
    if "system" not in _PROXY:
        spec = importlib.util.spec_from_file_location("biscuit_system_under_test",
                                                      DEV / "biscuit_system.py")
        system = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(system)
        _PROXY["system"] = system
    return _PROXY["system"]


def write_case(path, content):
    """None removes the file; bytes are written as they are."""
    if content is None:
        path.unlink(missing_ok=True)
    elif isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_bytes(content.encode("ascii"))


def free_port() -> int:
    with socket.socket() as s:
        s.bind((LOOP, 0))
        return s.getsockname()[1]


def varint(value: int) -> bytes:
    out = bytearray()
    while True:
        low = value & 0x7F
        value >>= 7
        if value:
            out.append(low | 0x80)
        else:
            out.append(low)
            return bytes(out)


def frame(msg_type: int, payload: bytes = b"") -> bytes:
    return b"\x00" + varint(len(payload)) + varint(msg_type) + payload


def read_exact(sock, n):
    data = b""
    while len(data) < n:
        chunk = sock.recv(n - len(data))
        if not chunk:
            raise EOFError("closed by the server")
        data += chunk
    return data


def read_frame(sock):
    """(type, payload) of the next frame; EOFError if the server closed."""
    assert read_exact(sock, 1) == b"\x00"
    length = shift = 0
    while True:
        b = read_exact(sock, 1)[0]
        length |= (b & 0x7F) << shift
        shift += 7
        if not b & 0x80:
            break
    msg_type = shift = 0
    while True:
        b = read_exact(sock, 1)[0]
        msg_type |= (b & 0x7F) << shift
        shift += 7
        if not b & 0x80:
            break
    return msg_type, read_exact(sock, length)


def closed_within(sock, seconds) -> bool:
    """True if the server closes this connection (EOF or reset) within the time."""
    sock.settimeout(seconds)
    try:
        return sock.recv(1) == b""
    except ConnectionError:
        return True
    except socket.timeout:
        return False


class Reported:
    """Prints PASS, FAIL or SKIP and the case name after each case."""

    def run(self, result=None):
        if result is None:
            result = self.defaultTestResult()
        bad = len(result.failures) + len(result.errors)
        skipped = len(result.skipped)
        super().run(result)
        if len(result.skipped) > skipped:
            tag = "SKIP"
        elif len(result.failures) + len(result.errors) > bad:
            tag = "FAIL"
        else:
            tag = "PASS"
        print(f"{tag} {type(self).__name__}.{self._testMethodName}", flush=True)
        return result


class FakeMonitor:
    """What ProxyServer and ProxyConnection read from the HCI monitor."""

    def __init__(self):
        self.subscribed = threading.Event()
        self.q = queue.Queue()
        self.seen = 0
        self.dropped = 0


class ProxyCase(Reported, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        proxy()

    def setUp(self):
        self.bt = proxy()
        self.tmp = tmpdir("btproxy-case-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        for patcher in (mock.patch.object(self.bt, "CONFIG", str(self.tmp / "none.env")),
                        mock.patch.object(self.bt, "STATE_DIR", str(self.tmp / "state")),
                        mock.patch.object(self.bt, "STATE", str(self.tmp / "state" / "state")),
                        mock.patch.object(self.bt, "BT_BUSY_DIR", str(self.tmp / "busy")),
                        mock.patch.object(self.bt, "AVAHI_SERVICE",
                                          str(self.tmp / "avahi" / "biscuit-btproxy.service")),
                        mock.patch.object(self.bt, "SETTINGS_PORT_FILE", str(self.tmp / "settings-port")),
                        mock.patch.object(self.bt, "RELEASE_FILE", str(self.tmp / "release"))):
            patcher.start()
            self.addCleanup(patcher.stop)
        (self.tmp / "avahi").mkdir()
        self.bt._WARN.update(start=0.0, count=0)
        self.monitor = FakeMonitor()

    def config(self, **over):
        cfg = self.bt.load_config()
        cfg.update(enabled=True, bind=LOOP, port=free_port(), name="test-proxy")
        cfg.update(over)
        return cfg

    def server(self, cfg):
        srv = self.bt.ProxyServer(cfg, self.monitor)
        srv.adapter_mac = lambda: MAC
        return srv

    def serve(self, cfg):
        """ProxyServer.serve() in a thread; returns once the port answers and
        the probe connection (a Hello round trip, so the server has registered
        it) is gone again."""
        srv = self.server(cfg)
        self.server_thread(srv).start()
        deadline = time.monotonic() + 5
        while True:
            try:
                probe = socket.create_connection((LOOP, cfg["port"]), timeout=1)
                break
            except OSError:
                if time.monotonic() > deadline:
                    self.fail("the proxy did not start listening")
                time.sleep(0.05)
        try:
            self.hello(probe)
        finally:
            probe.close()
        self.wait_clients(srv, 0)
        return srv

    def wait_clients(self, srv, n, seconds=4.0):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            with srv.lock:
                if len(srv.clients) == n:
                    return
            time.sleep(0.02)
        with srv.lock:
            self.fail(f"{len(srv.clients)} clients registered, expected {n}")

    def server_thread(self, srv):
        """A thread for srv.serve(); retired (no more state writes) when the
        case ends."""
        thread = threading.Thread(target=srv.serve, args=(None,), daemon=True)
        self.addCleanup(_RETIRED.add, thread)
        return thread

    def main_until_idle(self):
        """main() with the proxy off, up to its first idle sleep (in this
        thread only; other cases' server threads keep the real clock)."""

        class Idle(Exception):
            pass

        me = threading.current_thread()
        clock = types.ModuleType("time")
        clock.__dict__.update(time.__dict__)

        def sleep(seconds):
            if threading.current_thread() is not me:
                return time.sleep(seconds)
            raise Idle

        clock.sleep = sleep
        with mock.patch.object(self.bt, "time", clock), \
                mock.patch.object(self.bt.logging, "basicConfig"):
            with self.assertRaises(Idle):
                self.bt.main()

    def connect(self, port):
        sock = socket.create_connection((LOOP, port), timeout=5)
        self.addCleanup(sock.close)
        return sock

    def hello(self, sock):
        """A Hello round trip: the server has registered and started the connection."""
        sock.sendall(frame(self.bt.MT_HELLO_REQUEST, b""))
        sock.settimeout(5)
        msg_type, _ = read_frame(sock)
        self.assertEqual(msg_type, self.bt.MT_HELLO_RESPONSE)

    def subscribe(self, sock):
        """As Home Assistant does right after connecting; then a ping, so the
        subscription has been handled. Returns the scanner states that came
        before the ping's answer."""
        sock.sendall(frame(self.bt.MT_SUBSCRIBE_BLUETOOTH_LE_ADVERTISEMENTS))
        return self.ping(sock)

    def ping(self, sock):
        """A ping round trip. Scanner states (message 126) may come first, as
        the proxy sends them unasked; they are returned, payloads in order.
        Any other message before the answer fails the case."""
        sock.sendall(frame(self.bt.MT_PING_REQUEST))
        sock.settimeout(5)
        states = []
        while True:
            msg_type, payload = read_frame(sock)
            if msg_type != 126:
                break
            states.append(payload)
        self.assertEqual(msg_type, self.bt.MT_PING_RESPONSE)
        return states

    def connection(self):
        """A ProxyConnection with no thread started, for calling drain()."""
        a, b = socket.socketpair()
        self.addCleanup(a.close)
        self.addCleanup(b.close)
        srv = self.server(self.config())
        conn = self.bt.ProxyConnection(a, "192.0.2.7", srv.cfg, self.monitor, srv)
        conn.peer = b           # what the connection sends arrives here
        return conn


class FrameCap(ProxyCase):
    """The proxy, first half: a declared length of 65537 closes the link."""

    def test_k_drain_refuses_over_cap(self):
        conn = self.connection()
        for declared in (65537, 1 << 20, 1 << 31, 1 << 63):
            conn.buf = bytearray(b"\x00" + varint(declared) + varint(7))
            with self.assertLogs("biscuit-btproxy", "WARNING"):
                self.assertFalse(conn.drain(), f"length {declared}")
        # The length alone is enough: the type need not have arrived yet.
        conn.buf = bytearray(b"\x00" + varint(65537))
        with self.assertLogs("biscuit-btproxy", "WARNING"):
            self.assertFalse(conn.drain())

    def test_k_drain_accepts_at_cap(self):
        conn = self.connection()
        conn.buf = bytearray(b"\x00" + varint(65536) + varint(9999))
        self.assertTrue(conn.drain(), "a frame announcing exactly the cap waits for its body")
        self.assertEqual(len(conn.buf), 1 + 3 + 2)
        conn.buf += b"\x00" * 65536
        self.assertTrue(conn.drain())
        self.assertEqual(len(conn.buf), 0, "the whole frame is consumed")

    def test_k_drain_ordinary_frames_unchanged(self):
        conn = self.connection()
        conn.buf = bytearray(frame(self.bt.MT_PING_REQUEST) + frame(self.bt.MT_PING_REQUEST))
        self.assertTrue(conn.drain())
        self.assertEqual(len(conn.buf), 0)
        conn.peer.settimeout(1)
        self.assertEqual(len(conn.peer.recv(4096)), 6, "two ping responses")
        conn.buf = bytearray(b"\x01\x00\x00")
        with self.assertLogs("biscuit-btproxy", "WARNING"):
            self.assertFalse(conn.drain(), "a preamble byte other than 0 closes")

    def test_k_drain_overlong_varint(self):
        conn = self.connection()
        conn.buf = bytearray(b"\x00" + b"\x80" * 11)
        with self.assertLogs("biscuit-btproxy", "WARNING"):
            self.assertFalse(conn.drain())

    def test_k_over_the_wire(self):
        cfg = self.config()
        srv = self.serve(cfg)
        sock = self.connect(cfg["port"])
        self.hello(sock)
        sock.sendall(b"\x00" + varint(65537) + varint(7))
        self.assertTrue(closed_within(sock, 3), "an over-cap header closes the connection")
        self.wait_clients(srv, 0)
        sock = self.connect(cfg["port"])
        self.hello(sock)
        sock.sendall(b"\x00" + b"\x80" * 12)
        self.assertTrue(closed_within(sock, 3), "an overlong varint closes the connection")
        self.wait_clients(srv, 0)

    def test_k_frame_at_cap_over_the_wire(self):
        """A 64 KiB frame, arriving in small pieces, is not mistaken for overflow."""
        cfg = self.config()
        srv = self.serve(cfg)
        sock = self.connect(cfg["port"])
        self.hello(sock)
        data = frame(9999, b"\x00" * 65536)
        for at in range(0, len(data), 1500):
            sock.sendall(data[at:at + 1500])
        self.ping(sock)
        self.wait_clients(srv, 1)

    def test_k_warnings_are_rate_limited(self):
        conn = self.connection()
        with self.assertLogs("biscuit-btproxy", "WARNING") as captured:
            for _ in range(50):
                conn.buf = bytearray(b"\x00" + varint(65537) + varint(7))
                self.assertFalse(conn.drain())
        self.assertLessEqual(len(captured.records), 11)
        self.assertGreaterEqual(len(captured.records), 10)


class ConnectionCap(ProxyCase):
    """The proxy, second half: with four subscribed clients a fifth is closed at
    once; with an unsubscribed one among them, the oldest such makes room; a
    connection that sends no frame is closed."""

    def test_k_fifth_client_closed_at_once(self):
        cfg = self.config()
        srv = self.serve(cfg)
        clients = [self.connect(cfg["port"]) for _ in range(4)]
        for sock in clients:
            self.hello(sock)
            self.subscribe(sock)
        self.wait_clients(srv, 4)
        fifth = self.connect(cfg["port"])
        start = time.monotonic()
        self.assertTrue(closed_within(fifth, 3), "the fifth client was not closed")
        self.assertLess(time.monotonic() - start, 1.5, "closed at once, not by a timeout")
        for sock in clients:
            self.ping(sock)         # the four are untouched
        with srv.lock:
            self.assertEqual(len(srv.clients), 4)
        # A slot freed by a departing client is usable again.
        clients[0].close()
        self.wait_clients(srv, 3)
        again = self.connect(cfg["port"])
        self.hello(again)
        self.wait_clients(srv, 4)

    def test_k_idle_clients_make_room_for_home_assistant(self):
        cfg = self.config()
        srv = self.serve(cfg)
        idle = [self.connect(cfg["port"]) for _ in range(4)]
        for sock in idle:
            self.hello(sock)        # connected, never subscribed
        self.wait_clients(srv, 4)
        with srv.lock:
            oldest = srv.clients[0]
        ha = self.connect(cfg["port"])
        self.hello(ha)
        self.subscribe(ha)
        self.assertTrue(closed_within(idle[0], 3), "the oldest unsubscribed client was not closed")
        for sock in idle[1:]:
            self.ping(sock)
        with srv.lock:
            self.assertEqual(len(srv.clients), 4)
            self.assertNotIn(oldest, srv.clients)
        # Three idle ones and Home Assistant: the next newcomer closes the
        # oldest idle one again, never the subscribed Home Assistant.
        newcomer = self.connect(cfg["port"])
        self.hello(newcomer)
        self.assertTrue(closed_within(idle[1], 3))
        self.ping(ha)
        if os.name == "nt":
            # Winsock's shutdown does not wake a reader that waits with a
            # timeout, so there the thread ends only when the peer closes. On
            # Linux, where the proxy runs, the reader gets end of file at once.
            self.skipTest("the closed connection's thread ends at once on Linux only")
        self.assertTrue(oldest.closed.wait(3), "the closed connection's thread did not end")
        oldest.pump.join(3)
        self.assertFalse(oldest.pump.is_alive(), "its advertisement thread did not end")

    def test_k_silent_connection_closed(self):
        with mock.patch.object(self.bt, "FIRST_FRAME_S", 1.0):
            cfg = self.config()
            srv = self.serve(cfg)
            silent = self.connect(cfg["port"])
            talking = self.connect(cfg["port"])
            self.hello(talking)
            self.wait_clients(srv, 2)
            start = time.monotonic()
            self.assertTrue(closed_within(silent, 5), "a connection that sent nothing was kept")
            self.assertLess(time.monotonic() - start, 4.0)
            time.sleep(1.5)
            self.ping(talking)      # one that has sent a frame stays, however quiet
            self.wait_clients(srv, 1)

    def test_k_refusals_do_not_stop_the_state_file(self):
        """The status file keeps being written (every 5 s) while a flood of
        connections is being refused."""
        cfg = self.config()
        published = []              # (clients) for this server only
        real = self.bt.publish_state

        def spy(this_cfg, monitor, scanner, clients, activep=None):
            if this_cfg is cfg:
                published.append(clients)
            return real(this_cfg, monitor, scanner, clients, activep)

        with mock.patch.object(self.bt, "publish_state", spy):
            self.serve(cfg)
            clients = [self.connect(cfg["port"]) for _ in range(4)]
            for sock in clients:
                self.hello(sock)
                self.subscribe(sock)
            before = len(published)
            with self.assertLogs("biscuit-btproxy", "WARNING") as captured:
                end = time.monotonic() + 7.5
                while time.monotonic() < end:
                    refused = socket.create_connection((LOOP, cfg["port"]), timeout=5)
                    self.assertTrue(closed_within(refused, 3))
                    refused.close()
        self.assertLessEqual(len(captured.records), 11)
        self.assertIn(4, published[before:], "no status written during the flood")


class _Recorder(socket.socket):
    """A listening socket that notes the order of setsockopt and bind."""
    calls = []

    def setsockopt(self, *args):
        _Recorder.calls.append(("setsockopt", args[0], args[1]))
        return super().setsockopt(*args)

    def bind(self, address):
        _Recorder.calls.append(("bind", address))
        return super().bind(address)


class InterfaceBind(ProxyCase):
    """Binding to the interface: the device bind comes before the address bind,
    also in the 0.0.0.0 fallback; an explicit address is left as configured."""

    def setUp(self):
        super().setUp()
        _Recorder.calls = []
        shim = types.ModuleType("socket")
        shim.__dict__.update(socket.__dict__)
        shim.socket = _Recorder
        patcher = mock.patch.object(self.bt, "socket", shim)
        patcher.start()
        self.addCleanup(patcher.stop)

    def need_bindtodevice(self):
        probe = socket.socket()
        try:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, b"lo\0")
        except (OSError, AttributeError) as err:
            self.skipTest(f"SO_BINDTODEVICE is not permitted here: {err}")
        finally:
            probe.close()

    def device_binds(self):
        option = getattr(socket, "SO_BINDTODEVICE", None)    # None on Windows
        return [c for c in _Recorder.calls
                if c[0] == "setsockopt" and option is not None and c[2] == option]

    def test_k_auto_binds_the_interface_before_the_address(self):
        self.need_bindtodevice()
        cfg = self.config(bind="auto", interface="lo")
        self.serve(cfg)
        names = [c[0] if c[0] == "bind" else c[2] for c in _Recorder.calls]
        self.assertIn(socket.SO_BINDTODEVICE, names)
        self.assertLess(names.index(socket.SO_BINDTODEVICE), names.index("bind"))
        self.assertIn(("bind", (LOOP, cfg["port"])), _Recorder.calls)

    def test_k_fallback_address_is_still_bound_to_the_interface(self):
        self.need_bindtodevice()
        cfg = self.config(bind="auto", interface="lo")
        with mock.patch.object(self.bt, "resolve_bind", return_value="0.0.0.0"):
            self.serve(cfg)
        names = [c[0] if c[0] == "bind" else c[2] for c in _Recorder.calls]
        self.assertLess(names.index(socket.SO_BINDTODEVICE), names.index("bind"))
        self.assertIn(("bind", ("0.0.0.0", cfg["port"])), _Recorder.calls)

    def test_k_explicit_address_is_not_device_bound(self):
        cfg = self.config(bind=LOOP, interface="lo")
        self.serve(cfg)
        self.assertEqual(self.device_binds(), [])

    def test_k_waits_for_an_interface_that_is_not_there(self):
        if not hasattr(socket, "SO_BINDTODEVICE"):
            self.skipTest("this system has no SO_BINDTODEVICE (Linux only)")
        cfg = self.config(bind="auto", interface="nonexist0")
        slept = []
        outcome = []

        class Stop(Exception):
            pass

        srv = self.server(cfg)

        def run():
            try:
                srv.serve(None)
                outcome.append("returned")
            except Stop:
                outcome.append("waited")
            except Exception as err:  # noqa: BLE001 - reported below
                outcome.append(repr(err))

        # serve() in its own thread, so a serve() that does not wait fails the
        # case instead of listening for ever; only its own sleeps are recorded
        # (other cases' threads sleep through the same module).
        worker = threading.Thread(target=run, daemon=True)
        real_sleep = time.sleep

        def fake_sleep(seconds):
            if threading.current_thread() is not worker:
                return real_sleep(seconds)
            slept.append(seconds)
            raise Stop

        clock = types.ModuleType("time")
        clock.__dict__.update(time.__dict__)
        clock.sleep = fake_sleep
        with mock.patch.object(self.bt, "time", clock):
            with self.assertLogs("biscuit-btproxy", "WARNING") as captured:
                worker.start()
                worker.join(10)
        self.assertFalse(worker.is_alive(), "serve() went on without the interface")
        self.assertEqual(outcome, ["waited"])
        self.assertEqual(slept, [10])
        self.assertTrue(any("waiting for nonexist0" in r.getMessage() for r in captured.records))
        self.assertNotIn("bind", [c[0] for c in _Recorder.calls],
                         "nothing is bound to an address before the interface exists")

def said(captured, text):
    """The levels of the captured log lines that contain `text` (other cases'
    server threads may log at the same time)."""
    return [r.levelname for r in captured.records if text in r.getMessage()]


def own_clock(owner, sleeps):
    """A stand-in for the proxy's `time` module: in thread `owner` only, sleep
    returns at once, adds to a fake monotonic clock and is noted in `sleeps`;
    other threads (other cases' servers) keep the real clock."""
    now = [0.0]
    clock = types.ModuleType("time")
    clock.__dict__.update(time.__dict__)

    def monotonic():
        if threading.current_thread() is owner:
            return now[0]
        return time.monotonic()

    def sleep(seconds):
        if threading.current_thread() is not owner:
            return time.sleep(seconds)
        sleeps.append(seconds)
        now[0] += seconds
        return None

    clock.monotonic = monotonic
    clock.sleep = sleep
    return clock


class Discovery(ProxyCase):
    """CS12, from the fork's commit 49d53f1: Home Assistant finds the proxy by a
    record the proxy writes while it is on, with the adapter's address as `mac`
    (Home Assistant drops a record without it), and removes while it is off. The
    proxy reports a version-shaped esphome_version, a project name and the
    settings page's port, and waits for its identity before it listens."""

    def hostname(self, name="test-echo"):
        patcher = mock.patch.object(self.bt.socket, "gethostname", return_value=name)
        patcher.start()
        self.addCleanup(patcher.stop)

    def record(self):
        return Path(self.bt.AVAHI_SERVICE)

    @staticmethod
    def parse(text):
        root = ET.fromstring(text)
        svc = root.find("service")
        txt = dict(r.text.split("=", 1) for r in svc.findall("txt-record"))
        return root, svc, txt

    def test_cs12_record_fields(self):
        self.hostname()
        text = self.bt.mdns_service(6054, "02:AB:00:00:0C:01")
        root, svc, txt = self.parse(text)
        self.assertEqual(svc.findtext("type"), "_esphomelib._tcp")
        self.assertEqual(svc.findtext("port"), "6054")
        self.assertEqual(sorted(txt), ["friendly_name", "mac", "network", "version"])
        self.assertEqual(txt["mac"], "02ab00000c01", "lower case, without colons")
        self.assertEqual(txt["version"], self.bt.ESPHOME_API_RELEASE)
        self.assertRegex(txt["version"], r"^[0-9]+\.[0-9]+\.[0-9]+$")
        self.assertEqual(txt["friendly_name"], "test-echo Bluetooth Proxy")
        self.assertEqual(txt["network"], "wifi")
        name = root.find("name")
        self.assertEqual((name.get("replace-wildcards"), name.text), ("yes", "%h Bluetooth Proxy"))
        self.assertTrue(text.endswith("</service-group>\n"))
        self.assertNotIn("\r", text)
        # A name with XML's own characters comes back whole.
        self.hostname("a&b<c>")
        self.assertEqual(self.parse(self.bt.mdns_service(6054, MAC))[2]["friendly_name"],
                         "a&b<c> Bluetooth Proxy")

    def test_cs12_record_written_whole_and_only_when_changed(self):
        self.hostname()
        cfg = self.config(port=6054)
        path = self.record()
        replaced = []
        real_replace = os.replace

        def spy(src, dst):
            replaced.append((str(src), str(dst)))
            return real_replace(src, dst)

        with mock.patch.object(self.bt.os, "replace", spy):
            self.bt.publish_mdns(cfg, MAC)
            self.assertEqual(replaced, [(str(path) + ".tmp", str(path))],
                             "written beside the record, then renamed over it")
            self.assertEqual(path.read_text(), self.bt.mdns_service(6054, MAC))
            self.assertEqual([p.name for p in path.parent.iterdir()], [path.name],
                             "no temporary file is left")
            if os.name != "nt":
                self.assertEqual(path.stat().st_mode & 0o777, 0o644)
            self.bt.publish_mdns(cfg, MAC)
            self.assertEqual(len(replaced), 1, "an unchanged record is not written again")
            path.write_text(OLD_RECORD)
            self.bt.publish_mdns(cfg, MAC)
            self.assertEqual(len(replaced), 2, "v1.0.x's record is replaced")
            _, svc, txt = self.parse(path.read_text())
            self.assertEqual((svc.findtext("port"), txt["mac"]), ("6054", "020000000001"))
            self.bt.publish_mdns(dict(cfg, port=6055), MAC)
            self.assertEqual(self.parse(path.read_text())[1].findtext("port"), "6055",
                             "another port is written")
        with mock.patch.object(self.bt, "AVAHI_SERVICE", str(self.tmp / "none" / "x.service")):
            with self.assertLogs("biscuit-btproxy", "WARNING"):
                self.bt.publish_mdns(cfg, MAC)      # no folder: a warning, no exception

    def test_cs12_unpublish_removes_the_record(self):
        path = self.record()
        path.write_text(OLD_RECORD)
        self.bt.unpublish_mdns()
        self.assertFalse(path.exists())
        self.bt.unpublish_mdns()                    # nothing there: no error

    def test_cs12_off_means_no_record(self):
        """A proxy that is off removes the record when it starts (the init
        script's stop_post removes it when it stops), and still writes its
        state file for the settings page."""
        path = self.record()
        path.write_text(OLD_RECORD)
        Path(self.bt.CONFIG).write_text("BTPROXY_ENABLED=0\n")
        self.main_until_idle()
        self.assertFalse(path.exists(), "a proxy that is off kept its record")
        self.assertIn("enabled=0", Path(self.bt.STATE).read_text().splitlines())

    def test_cs12_record_published_once_listening(self):
        self.hostname()
        cfg = self.config()
        seen = []
        real = self.bt.publish_mdns

        def spy(this_cfg, mac):
            try:
                socket.create_connection((LOOP, this_cfg["port"]), timeout=2).close()
                seen.append(("listening", mac))
            except OSError:
                seen.append(("not listening", mac))
            return real(this_cfg, mac)

        with mock.patch.object(self.bt, "publish_mdns", spy):
            self.serve(cfg)
        self.assertEqual(seen, [("listening", MAC)])
        _, svc, txt = self.parse(self.record().read_text())
        self.assertEqual((svc.findtext("port"), txt["mac"]), (str(cfg["port"]), "020000000001"))

    def test_cs12_waits_for_its_identity_before_listening(self):
        self.hostname()
        cfg = self.config()
        srv = self.bt.ProxyServer(cfg, self.monitor)
        answers = [None, None, "02:00:00:00:00:02"]
        srv._resolve_mac = mock.Mock(side_effect=lambda: answers.pop(0) if answers else "02:00:00:00:00:09")
        worker = self.server_thread(srv)
        sleeps, seen = [], []
        clock = own_clock(worker, sleeps)
        real_sleep = clock.sleep

        def sleep(seconds):
            if threading.current_thread() is worker:
                seen.append((os.path.exists(self.bt.STATE), self.record().exists()))
            return real_sleep(seconds)

        clock.sleep = sleep
        with mock.patch.object(self.bt, "time", clock), \
                self.assertLogs("biscuit-btproxy", "INFO") as captured:
            worker.start()
            deadline = time.monotonic() + 5
            while not said(captured, "listening on") and time.monotonic() < deadline:
                time.sleep(0.02)
        self.assertTrue(said(captured, "listening on"), "the proxy did not start listening")
        self.assertEqual(sleeps, [self.bt.IDENTITY_RETRY_S] * 2)
        self.assertEqual(seen, [(True, False)] * 2,
                         "the state file is there and the record is not, while it waits")
        self.assertEqual(said(captured, "waiting for the Bluetooth adapter"), ["INFO"])
        self.assertEqual(self.parse(self.record().read_text())[2]["mac"], "020000000002")
        sock = self.connect(cfg["port"])
        self.hello(sock)
        sock.sendall(frame(self.bt.MT_DEVICE_INFO_REQUEST))
        msg_type, payload = read_frame(sock)
        info = self.bt.api_pb2.DeviceInfoResponse.FromString(payload)
        self.assertEqual((info.mac_address, info.bluetooth_mac_address),
                         ("02:00:00:00:00:02", "02:00:00:00:00:02"))
        self.assertEqual(srv._resolve_mac.call_count, 3, "known once, asked no more")

    def test_cs12_identity_from_bluetoothctl(self):
        srv = self.bt.ProxyServer(self.config(), self.monitor)
        cases = [("Controller 02:00:00:AB:CD:01 test-echo [default]\n", "02:00:00:AB:CD:01"),
                 ("\tController 02:00:00:ab:cd:01 (public)\n", "02:00:00:AB:CD:01"),
                 ("Controller 00:00:00:00:00:00 test-echo\n", None),
                 ("Controller 02:00:00:ab\n", None),
                 ("Controller\n", None),
                 ("No default controller available\n", None),
                 ("", None)]
        for out, want in cases:
            with mock.patch.object(self.bt.subprocess, "run",
                                   return_value=types.SimpleNamespace(stdout=out)):
                self.assertEqual(srv._resolve_mac(), want, f"case {cases.index((out, want))}")
        for err in (OSError("not there"), subprocess.TimeoutExpired("bluetoothctl", 8)):
            with mock.patch.object(self.bt.subprocess, "run", side_effect=err):
                self.assertIsNone(srv._resolve_mac())
        srv._resolve_mac = mock.Mock(side_effect=[None, "02:00:00:00:00:03", "02:00:00:00:00:04"])
        self.assertIsNone(srv.adapter_mac(), "no stand-in while the adapter is not up")
        self.assertEqual(srv.adapter_mac(), "02:00:00:00:00:03")
        self.assertEqual(srv.adapter_mac(), "02:00:00:00:00:03", "kept once known")
        self.assertEqual(srv._resolve_mac.call_count, 2)

    def test_cs12_waits_for_an_address(self):
        cfg = self.config(bind="auto", interface="test0")
        sleeps = []
        clock = own_clock(threading.current_thread(), sleeps)
        found = mock.Mock(side_effect=[None, None, "192.0.2.5"])
        with mock.patch.object(self.bt, "time", clock), \
                mock.patch.object(self.bt, "interface_address", found), \
                self.assertLogs("biscuit-btproxy", "INFO") as captured:
            self.assertEqual(self.bt.resolve_bind(cfg), "192.0.2.5")
        self.assertEqual(sleeps, [self.bt.BIND_RETRY_S] * 2)
        self.assertEqual(said(captured, "waiting for an address on test0"), ["INFO"])
        self.assertEqual(said(captured, "has no address"), [])
        sleeps.clear()
        with mock.patch.object(self.bt, "time", own_clock(threading.current_thread(), sleeps)), \
                mock.patch.object(self.bt, "interface_address", return_value=None), \
                self.assertLogs("biscuit-btproxy", "INFO") as captured:
            self.assertEqual(self.bt.resolve_bind(cfg), "0.0.0.0")
        self.assertGreaterEqual(sum(sleeps), self.bt.BIND_WAIT_S)
        self.assertLessEqual(sum(sleeps), self.bt.BIND_WAIT_S + self.bt.BIND_RETRY_S)
        self.assertEqual(said(captured, "waiting for an address on test0"), ["INFO"])
        self.assertEqual(said(captured, "test0 has no address"), ["WARNING"])
        with mock.patch.object(self.bt, "interface_address") as asked:
            self.assertEqual(self.bt.resolve_bind(dict(cfg, bind="192.0.2.9")), "192.0.2.9")
        asked.assert_not_called()

    def test_cs12_device_info(self):
        """What Home Assistant reads, over the wire, parsed with the vendored
        DeviceInfoResponse; the port as the settings page reads it
        (biscuit_system.settings_port, compared case by case)."""
        system = page_system()
        port_file = Path(self.bt.SETTINGS_PORT_FILE)
        patcher = mock.patch.object(system, "SETTINGS_PORT_FILE", str(port_file))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.hostname()
        cfg = self.config()
        self.serve(cfg)
        sock = self.connect(cfg["port"])
        self.hello(sock)
        for content, wanted in PORT_CASES:
            write_case(port_file, content)
            sock.sendall(frame(self.bt.MT_DEVICE_INFO_REQUEST))
            msg_type, payload = read_frame(sock)
            self.assertEqual(msg_type, self.bt.MT_DEVICE_INFO_RESPONSE)
            info = self.bt.api_pb2.DeviceInfoResponse.FromString(payload)
            case = f"case {PORT_CASES.index((content, wanted))}"
            self.assertEqual(info.webserver_port, wanted, case)
            self.assertEqual(system.settings_port(), wanted, "the page reads " + case + " otherwise")
        self.assertEqual(info.name, "test-proxy")
        self.assertEqual(info.friendly_name, "test-echo Bluetooth Proxy")
        self.assertEqual((info.mac_address, info.bluetooth_mac_address), (MAC, MAC))
        self.assertEqual(info.esphome_version, self.bt.ESPHOME_API_RELEASE)
        self.assertRegex(info.esphome_version, r"^[0-9]+\.[0-9]+\.[0-9]+$")
        # Home Assistant takes the manufacturer and the model from the two
        # halves of project_name.
        self.assertEqual(info.project_name.split("."), ["postmarketOS", "Amazon Echo Dot (2016)"])
        self.assertEqual((info.manufacturer, info.model), ("postmarketOS", "Amazon Echo Dot (2016)"))
        flags = info.bluetooth_proxy_feature_flags
        self.assertEqual(flags & 0b100011, 0b100001, "passive and raw, no active connections")
        print(f"  RECORD CS12: webserver_port as the page reads it in {len(PORT_CASES)} cases", flush=True)


class Release(ProxyCase):
    """CS12, from the fork's commit 1cb945a: DeviceInfoResponse.project_version
    is the release this Echo runs, as the settings page shows it
    (biscuit_system.release() and short_release(), compared case by case), so
    Home Assistant shows it as the proxy's firmware."""

    def test_cs12_release_label_as_the_page_reads_it(self):
        system = page_system()
        path = Path(self.bt.RELEASE_FILE)
        patcher = mock.patch.object(system, "RELEASE_FILE", str(path))
        patcher.start()
        self.addCleanup(patcher.stop)
        for content, wanted in RELEASE_CASES:
            write_case(path, content)
            case = f"case {RELEASE_CASES.index((content, wanted))}"
            self.assertEqual(self.bt.release_label(), wanted, case)
            self.assertEqual(system.short_release(system.release()["name"]), wanted,
                             "the page shows " + case + " otherwise")
        print(f"  RECORD CS12: the release named as the page names it in {len(RELEASE_CASES)} cases",
              flush=True)

    def test_cs12_project_version_over_the_wire(self):
        cfg = self.config()
        self.serve(cfg)
        sock = self.connect(cfg["port"])
        self.hello(sock)
        path = Path(self.bt.RELEASE_FILE)
        for content, wanted in ((None, ""), ("release=v1.1\nbuild=6-r353\n", "v1.1")):
            write_case(path, content)
            sock.sendall(frame(self.bt.MT_DEVICE_INFO_REQUEST))
            msg_type, payload = read_frame(sock)
            self.assertEqual(msg_type, self.bt.MT_DEVICE_INFO_RESPONSE)
            info = self.bt.api_pb2.DeviceInfoResponse.FromString(payload)
            self.assertEqual(info.project_version, wanted)


class Cadence(ProxyCase):
    """CS12, from the fork's commit e018215: the gap between scans is at most
    70 s, inside Home Assistant's 90 s scanner watchdog, also for an older
    btproxy.env (the settings page's Light wrote 110 s), and the state file
    says so."""

    def test_cs12_idle_gap_capped_at_70(self):
        env = Path(self.bt.CONFIG)
        cases = [(None, 50), ("110", 70), ("71", 70), ("70", 70), ("69", 69), ("50", 50),
                 ("1", 1), ("0", 1), ("100000", 70), ("soon", 50)]
        for idle, wanted in cases:
            if idle is None:
                env.unlink(missing_ok=True)
            else:
                env.write_text("BTPROXY_ENABLED=1\nBTPROXY_SCAN_SECS=10\nBTPROXY_IDLE_SECS=%s\n" % idle)
            self.assertEqual(self.bt.load_config()["idle_secs"], wanted, f"BTPROXY_IDLE_SECS={idle}")
        self.assertEqual(self.bt.MAX_IDLE_SECS, 70)

    def test_cs12_state_file_reports_the_capped_gap(self):
        """An Echo whose btproxy.env still says 110 (proxy off, as main() runs
        it): the state file the settings page reads says 70."""
        Path(self.bt.CONFIG).write_text("BTPROXY_ENABLED=0\nBTPROXY_IDLE_SECS=110\n")
        self.main_until_idle()
        self.assertIn("idle_secs=70", Path(self.bt.STATE).read_text().splitlines())


RUNNING_ACTIVE = bytes.fromhex("080210011801")      # state RUNNING, mode and configured mode ACTIVE
IDLE_ACTIVE = bytes.fromhex("10011801")             # state IDLE (the default, not sent), both ACTIVE


class SlowSocket:
    """Takes a while over each sendall and notes whether two overlapped."""

    def __init__(self):
        self.lock = threading.Lock()
        self.busy = 0
        self.overlapped = False
        self.sent = []

    def sendall(self, data):
        with self.lock:
            self.busy += 1
            self.overlapped |= self.busy > 1
        time.sleep(0.02)
        with self.lock:
            self.sent.append(bytes(data))
            self.busy -= 1


class ScannerState(ProxyCase):
    """CS12, from the fork's commit e018215: the proxy reports its scanner's
    state (message 126) when Home Assistant subscribes, when asked to set a
    mode (message 127, answered with the truth, not obeyed), and to every
    subscriber when a GATT connection pauses or resumes scanning; the
    feature flag says so. The frame and connection caps hold for these
    messages too."""

    def test_cs12_state_bytes(self):
        pb = self.bt.api_pb2
        self.assertEqual(self.bt.SCANNER_RUNNING_ACTIVE, RUNNING_ACTIVE)
        self.assertEqual(self.bt.SCANNER_IDLE_ACTIVE, IDLE_ACTIVE)
        running = pb.BluetoothScannerStateResponse.FromString(RUNNING_ACTIVE)
        idle = pb.BluetoothScannerStateResponse.FromString(IDLE_ACTIVE)
        self.assertEqual((running.state, running.mode, running.configured_mode),
                         (pb.BLUETOOTH_SCANNER_STATE_RUNNING, pb.BLUETOOTH_SCANNER_MODE_ACTIVE,
                          pb.BLUETOOTH_SCANNER_MODE_ACTIVE))
        self.assertEqual((idle.state, idle.mode, idle.configured_mode),
                         (pb.BLUETOOTH_SCANNER_STATE_IDLE, pb.BLUETOOTH_SCANNER_MODE_ACTIVE,
                          pb.BLUETOOTH_SCANNER_MODE_ACTIVE))
        self.assertEqual(running.SerializeToString(), RUNNING_ACTIVE)
        self.assertEqual(idle.SerializeToString(), IDLE_ACTIVE)
        # The message numbers, from the vendored file's own options.
        options = sys.modules["aioesphomeapi_min.api_options_pb2"]
        for message, number in ((pb.BluetoothScannerStateResponse, self.bt.MT_BLUETOOTH_SCANNER_STATE_RESPONSE),
                                (pb.BluetoothScannerSetModeRequest, self.bt.MT_BLUETOOTH_SCANNER_SET_MODE_REQUEST)):
            self.assertEqual(message.DESCRIPTOR.GetOptions().Extensions[options.id], number)
        self.assertEqual((self.bt.MT_BLUETOOTH_SCANNER_STATE_RESPONSE,
                          self.bt.MT_BLUETOOTH_SCANNER_SET_MODE_REQUEST), (126, 127))
        self.assertEqual(self.bt.FEATURE_STATE_AND_MODE, 1 << 6)

    def test_cs12_feature_flag(self):
        cfg = self.config()
        self.serve(cfg)
        sock = self.connect(cfg["port"])
        self.hello(sock)
        sock.sendall(frame(self.bt.MT_DEVICE_INFO_REQUEST))
        msg_type, payload = read_frame(sock)
        flags = self.bt.api_pb2.DeviceInfoResponse.FromString(payload).bluetooth_proxy_feature_flags
        self.assertEqual(flags, 1 | 32 | 64, "passive, raw advertisements, state and mode")

    def test_cs12_subscribe_answers_with_the_state(self):
        cfg = self.config()
        srv = self.serve(cfg)
        sock = self.connect(cfg["port"])
        self.hello(sock)
        self.assertEqual(self.subscribe(sock), [RUNNING_ACTIVE])
        self.assertEqual(self.ping(sock), [], "sent once")
        self.wait_clients(srv, 1)

    def test_cs12_set_mode_is_answered_not_obeyed(self):
        cfg = self.config()
        srv = self.serve(cfg)
        pb = self.bt.api_pb2
        sock = self.connect(cfg["port"])
        self.hello(sock)
        for mode in (pb.BLUETOOTH_SCANNER_MODE_PASSIVE, pb.BLUETOOTH_SCANNER_MODE_ACTIVE):
            request = pb.BluetoothScannerSetModeRequest(mode=mode).SerializeToString()
            sock.sendall(frame(127, request))
            self.assertEqual(self.ping(sock), [RUNNING_ACTIVE], f"mode {mode}")
        self.assertFalse(srv.scan_paused, "a mode request changes nothing")
        self.subscribe(sock)
        srv.set_scan_paused(True)
        self.assertEqual(self.ping(sock), [IDLE_ACTIVE])
        sock.sendall(frame(127, pb.BluetoothScannerSetModeRequest(mode=1).SerializeToString()))
        self.assertEqual(self.ping(sock), [IDLE_ACTIVE], "while paused, the answer is idle")
        srv.set_scan_paused(False)
        self.assertEqual(self.ping(sock), [RUNNING_ACTIVE])

    def test_cs12_pause_tells_every_subscriber(self):
        cfg = self.config()
        srv = self.serve(cfg)
        subscribers = [self.connect(cfg["port"]) for _ in range(2)]
        for sock in subscribers:
            self.hello(sock)
            self.subscribe(sock)
        quiet = self.connect(cfg["port"])
        self.hello(quiet)
        self.wait_clients(srv, 3)
        srv.set_scan_paused(True)
        self.assertTrue(srv.scan_paused)
        for sock in subscribers:
            self.assertEqual(self.ping(sock), [IDLE_ACTIVE])
        self.assertEqual(self.ping(quiet), [], "a client that has not subscribed is not told")
        srv.set_scan_paused(False)
        for sock in subscribers:
            self.assertEqual(self.ping(sock), [RUNNING_ACTIVE])
        # A subscriber that has gone does not stop the others being told.
        subscribers[0].close()
        self.wait_clients(srv, 2)
        srv.set_scan_paused(True)
        self.assertEqual(self.ping(subscribers[1]), [IDLE_ACTIVE])

    def test_cs12_the_last_state_sent_is_the_one_the_flag_holds(self):
        """A state answer that has read the flag but not yet sent must not go
        out after the pause's newer one: the read and the encode are made under
        the send lock (the checker's probe_race.py)."""
        srv = self.server(self.config())
        sock = SlowSocket()
        conn = self.bt.ProxyConnection(sock, "192.0.2.7", srv.cfg, self.monitor, srv)
        conn.subscribed = True
        with srv.lock:
            srv.clients.append(conn)
        gate, inside = threading.Event(), threading.Event()
        real = self.bt.encode_frame
        answering = []

        def slow_encode(msg_type, payload):
            if threading.current_thread() in answering:
                inside.set()
                gate.wait(5)
            return real(msg_type, payload)

        with mock.patch.object(self.bt, "encode_frame", slow_encode):
            first = threading.Thread(target=conn.send_scanner_state)  # a subscribe's answer
            answering.append(first)
            first.start()
            self.assertTrue(inside.wait(5), "the answer did not reach its encode")
            second = threading.Thread(target=srv.set_scan_paused, args=(True,))  # a GATT connect
            second.start()
            time.sleep(0.3)
            gate.set()
            first.join(5)
            second.join(5)
        self.assertFalse(first.is_alive() or second.is_alive())
        self.assertTrue(srv.scan_paused)
        self.assertTrue(sock.sent, "nothing was sent")
        self.assertEqual(sock.sent[-1], real(self.bt.MT_BLUETOOTH_SCANNER_STATE_RESPONSE,
                                             self.bt.SCANNER_IDLE_ACTIVE),
                         "the last state sent says running while the scanner is paused")

    def test_cs12_caps_hold_for_the_new_messages(self):
        cfg = self.config()
        srv = self.serve(cfg)
        sock = self.connect(cfg["port"])
        self.hello(sock)
        # The largest frame there is, of the set-mode type: answered once.
        data = frame(127, b"\x00" * 65536)
        for at in range(0, len(data), 1500):
            sock.sendall(data[at:at + 1500])
        self.assertEqual(self.ping(sock), [RUNNING_ACTIVE])
        # One byte over the cap: closed before any answer.
        sock.sendall(b"\x00" + varint(65537) + varint(127))
        self.assertTrue(closed_within(sock, 3), "an over-cap set-mode header closes the link")
        self.wait_clients(srv, 0)
        # Four subscribed clients: a fifth is still closed at once.
        clients = [self.connect(cfg["port"]) for _ in range(4)]
        for client in clients:
            self.hello(client)
            self.assertEqual(self.subscribe(client), [RUNNING_ACTIVE])
        fifth = self.connect(cfg["port"])
        self.assertTrue(closed_within(fifth, 3), "the fifth client was not closed")
        for client in clients:
            self.ping(client)

    def test_cs12_one_frame_at_a_time(self):
        """The reader, the advertisement pump, the active module and
        set_scan_paused (from another connection's thread) send on one
        socket: their frames never interleave."""
        srv = self.server(self.config())
        slow = SlowSocket()
        conn = self.bt.ProxyConnection(slow, "192.0.2.7", srv.cfg, self.monitor, srv)

        def sender(n):
            for i in range(5):
                if (n + i) % 2:
                    conn.send(self.bt.MT_PING_RESPONSE, self.bt.PingResponse())
                else:
                    conn.send_scanner_state()

        threads = [threading.Thread(target=sender, args=(n,)) for n in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(10)
        self.assertFalse(slow.overlapped, "two frames were being sent at once")
        self.assertEqual(sorted(set(slow.sent)),
                         sorted({frame(self.bt.MT_PING_RESPONSE), frame(126, RUNNING_ACTIVE)}))
        self.assertEqual(len(slow.sent), 20)


class Packaging(Reported, unittest.TestCase):
    """CS12: no static record is shipped any more; the init script removes the
    proxy's own at stop and no longer edits it at start; one path in both."""

    def test_cs12_no_static_record(self):
        self.assertFalse((DEV / "biscuit-btproxy.avahi.service").exists())
        apk = (DEV / "APKBUILD").read_text(encoding="utf-8")
        source = apk.split('\nsource="', 1)[1].split('"', 1)[0].split()
        self.assertIn("biscuit-btproxy.initd", source)
        self.assertNotIn("biscuit-btproxy.avahi.service", source)
        self.assertNotIn("/etc/avahi/services/", apk, "the package installs no record")
        src = (DEV / "biscuit-btproxy.py").read_text(encoding="utf-8")
        path = next(node.value.value for node in ast.parse(src).body
                    if isinstance(node, ast.Assign)
                    and [getattr(t, "id", None) for t in node.targets] == ["AVAHI_SERVICE"])
        self.assertEqual(path, "/etc/avahi/services/biscuit-btproxy.service")
        initd = (DEV / "biscuit-btproxy.initd").read_text(encoding="utf-8")
        stop_post = re.search(r"^stop_post\(\) \{\n(.*?)^\}", initd, re.S | re.M)
        self.assertIsNotNone(stop_post, "the init script has a stop_post")
        self.assertIn("rm -f " + path + "\n", stop_post.group(1))
        start_pre = re.search(r"^start_pre\(\) \{\n(.*?)^\}", initd, re.S | re.M).group(1)
        self.assertNotIn("avahi", start_pre, "start_pre no longer edits a record")


class Static(Reported, unittest.TestCase):
    def test_proxy_source_is_clean(self):
        for path in (DEV / "biscuit-btproxy.py", Path(__file__)):
            raw = path.read_bytes()
            self.assertNotIn(b"\r", raw, f"{path.name} has CR bytes")
            ast.parse(raw.decode("utf-8"), str(path))


if __name__ == "__main__":
    logging.getLogger("biscuit-btproxy").addHandler(logging.NullHandler())
    unittest.main(verbosity=2)
