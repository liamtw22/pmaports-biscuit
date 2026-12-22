#!/usr/bin/env python3
"""The Bluetooth proxy's port (device-amazon-biscuit biscuit-btproxy.py): the
frame cap, the connection cap and the interface bind, checked against the real
ProxyConnection and ProxyServer with no Echo and no Bluetooth. The scanner
and the HCI monitor are fakes; clients are plain sockets on 127.0.0.1.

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
import queue
import shutil
import socket
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
DEV = REPO / "device" / "testing" / "device-amazon-biscuit"
LOOP = "127.0.0.1"
_PROXY = {}


def proxy():
    """The module under test, imported once from a copy laid out as installed."""
    if "mod" not in _PROXY:
        try:
            import google.protobuf  # noqa: F401
        except ImportError:
            raise unittest.SkipTest("the protobuf runtime is not installed")
        root = Path(tempfile.mkdtemp(prefix="btproxy-tree-"))
        atexit.register(shutil.rmtree, root, True)
        shutil.copy(DEV / "biscuit-btproxy.py", root / "biscuit-btproxy.py")
        shutil.copy(DEV / "biscuit-btproxy-active.py", root / "active.py")
        shutil.copytree(DEV / "btproxy", root / "aioesphomeapi_min")
        sys.modules["bluez"] = types.ModuleType("bluez")
        spec = importlib.util.spec_from_file_location(
            "biscuit_btproxy", root / "biscuit-btproxy.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _PROXY["mod"] = mod
    return _PROXY["mod"]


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
        self.tmp = Path(tempfile.mkdtemp(prefix="btproxy-case-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        for patcher in (mock.patch.object(self.bt, "CONFIG", str(self.tmp / "none.env")),
                        mock.patch.object(self.bt, "STATE_DIR", str(self.tmp / "state")),
                        mock.patch.object(self.bt, "STATE", str(self.tmp / "state" / "state")),
                        mock.patch.object(self.bt, "BT_BUSY_DIR", str(self.tmp / "busy"))):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.bt._WARN.update(start=0.0, count=0)
        self.monitor = FakeMonitor()

    def config(self, **over):
        cfg = self.bt.load_config()
        cfg.update(enabled=True, bind=LOOP, port=free_port(), name="test-proxy")
        cfg.update(over)
        return cfg

    def server(self, cfg):
        srv = self.bt.ProxyServer(cfg, self.monitor)
        srv.adapter_mac = lambda: "02:00:00:00:00:01"
        return srv

    def serve(self, cfg):
        """ProxyServer.serve() in a thread; returns once the port answers and
        the probe connection (a Hello round trip, so the server has registered
        it) is gone again."""
        srv = self.server(cfg)
        threading.Thread(target=srv.serve, args=(None,), daemon=True).start()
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
        subscription has been handled."""
        sock.sendall(frame(self.bt.MT_SUBSCRIBE_BLUETOOTH_LE_ADVERTISEMENTS))
        self.ping(sock)

    def ping(self, sock):
        sock.sendall(frame(self.bt.MT_PING_REQUEST))
        sock.settimeout(5)
        msg_type, _ = read_frame(sock)
        self.assertEqual(msg_type, self.bt.MT_PING_RESPONSE)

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
        return [c for c in _Recorder.calls
                if c[0] == "setsockopt" and c[2] == socket.SO_BINDTODEVICE]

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


class Static(Reported, unittest.TestCase):
    def test_proxy_source_is_clean(self):
        for path in (DEV / "biscuit-btproxy.py", Path(__file__)):
            raw = path.read_bytes()
            self.assertNotIn(b"\r", raw, f"{path.name} has CR bytes")
            ast.parse(raw.decode("utf-8"), str(path))


if __name__ == "__main__":
    logging.getLogger("biscuit-btproxy").addHandler(logging.NullHandler())
    unittest.main(verbosity=2)
