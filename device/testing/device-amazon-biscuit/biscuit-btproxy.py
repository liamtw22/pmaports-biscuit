#!/usr/bin/env python3
"""Passive Bluetooth LE proxy for Home Assistant, speaking the ESPHome API.

Home Assistant already talks to this device over the ESPHome native API, which
is the same protocol ESPHome Bluetooth Proxies use - so forwarding BLE
advertisements needs no new integration, no MQTT and no custom component. HA
discovers a second ESPHome device and starts feeding its Bluetooth stack.

WHY THE ADVERTISEMENTS COME FROM AN HCI MONITOR SOCKET

BlueZ's D-Bus API exposes only a *parsed* view - ServiceData by UUID,
ManufacturerData by company id - which loses the original AD ordering and any
type BlueZ does not itself understand. The HCI monitor channel is what btmon
uses: passive, coexists with bluetoothd, and yields the RAW advertisement
bytes, which is what Home Assistant prefers to parse itself.

It is also plain `socket` from the standard library, so this service needs no
BlueZ binding and no aioesphomeapi. The only dependency is py3-protobuf
(1.3 MB) plus two generated _pb2 files vendored beside this script. That is
what lets the proxy live in the CORE package rather than behind the ~100 MB
voice bundle - a Bluetooth proxy is useful on a device that never runs the
voice assistant.

WHY IT DUTY-CYCLES INSTEAD OF SCANNING CONTINUOUSLY

Measured on this hardware, on 2.4 GHz Wi-Fi (channel 1, -56 dBm):

                        idle          scanning
    download            0.38/0.35 s   0.77/0.65 s      (~2x slower)
    ping rtt avg        6.7/6.3 ms    6.8/6.6 ms       (unchanged)
    ping rtt max        10.9/8.7 ms   36.9/38.6 ms     (3-4x worse)

Continuous scanning roughly HALVES 2.4 GHz Wi-Fi throughput. Median latency is
untouched, so this is airtime contention rather than congestion - the radio is
shared and BLE takes its half. On a device whose main job is voice over Wi-Fi
that is a bad permanent trade, so the scanner runs in a window/idle cycle.
A 10 s window every 60 s costs roughly a sixth of the airtime while still
refreshing every sensor well inside the timeouts Home Assistant uses.

A2DP is NOT a reason to duty-cycle: 25 s of tone with a continuous scan running
produced 0 underruns and sounded clean. Only Wi-Fi pays.
"""

import logging
import os
import queue
import re
import socket
import struct
import subprocess
import sys
import threading
import time
from xml.sax.saxutils import escape

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import active  # noqa: E402
from aioesphomeapi_min import api_pb2  # noqa: E402
from aioesphomeapi_min.api_pb2 import (  # noqa: E402
    BluetoothLERawAdvertisement,
    BluetoothLERawAdvertisementsResponse,
    AuthenticationResponse,
    DeviceInfoResponse,
    DisconnectRequest,
    DisconnectResponse,
    HelloRequest,
    HelloResponse,
    ListEntitiesDoneResponse,
    PingRequest,
    PingResponse,
)

_LOGGER = logging.getLogger("biscuit-btproxy")

# Limits on what a client of this port may do (Home Assistant uses one
# connection and sends small messages).
MAX_FRAME = 64 * 1024     # largest message accepted; a larger one closes the link
MAX_CLIENTS = 4           # simultaneous connections; see ProxyServer.serve when full
FIRST_FRAME_S = 30.0      # a new connection must send a whole frame within this
_WARN = {"start": 0.0, "count": 0}
_WARN_LOCK = threading.Lock()


def _keepalive(sock):
    """Notice a vanished peer within about a minute (30 s + 3 x 10 s)."""
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPIDLE, 30)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPINTVL, 10)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPCNT, 3)
    except (OSError, AttributeError):
        pass


def warn_limited(fmt, *args):
    """At most ten such warnings a minute: a scanner must not fill the log."""
    with _WARN_LOCK:
        now = time.monotonic()
        if now - _WARN["start"] > 60.0:
            _WARN["start"], _WARN["count"] = now, 0
        _WARN["count"] += 1
        count = _WARN["count"]
    if count <= 10:
        _LOGGER.warning(fmt, *args)
    elif count == 11:
        _LOGGER.warning("More refusals this minute; not logged")


CONFIG = "/opt/persist/btproxy.env"
STATE_DIR = "/run/biscuit-btproxy"
STATE = os.path.join(STATE_DIR, "state")

# Bluetooth proxy feature flags, from the ESPHome API.
#   PASSIVE_SCAN       = 1 << 0   forward advertisements
#   ACTIVE_CONNECTIONS = 1 << 1   let HA open GATT connections THROUGH us
#   RAW_ADVERTISEMENTS = 1 << 5   send raw AD bytes rather than parsed fields
#   STATE_AND_MODE     = 1 << 6   report whether and how the scanner is running
#
# ACTIVE_CONNECTIONS is set only when active.py loads and BTPROXY_ACTIVE is on.
# It was left off at first because it needs the whole GATT message set mapped
# onto BlueZ plus connection-slot management, and this controller's firmware has
# a documented habit of asserting. Passive remains the 80% case (BTHome,
# Xiaomi/ATC, Govee, Victron, iBeacon all broadcast) and cannot wedge anything,
# so active stays a switch rather than a hard-wired capability - and the
# advertised flag follows the switch, because claiming a capability we are not
# serving makes Home Assistant queue connections that never complete.
FEATURE_PASSIVE_SCAN = 1 << 0
FEATURE_ACTIVE_CONNECTIONS = 1 << 1
FEATURE_RAW_ADVERTISEMENTS = 1 << 5
FEATURE_STATE_AND_MODE = 1 << 6

# Shared connect exclusion with the :8080 settings portal. Mirrored in
# biscuit-netcfg.py, which documents the measurements behind the contract: this
# covers CONNECTS ONLY because concurrent LE discovery was measured NOT to
# conflict on this controller (~26 adv/s alone vs ~21 adv/s with two independent
# BlueZ discovery clients, and stopping one left the other running). The
# apparent conflict in the first test was BlueZ interleaving BR/EDR inquiry
# under an unfiltered `scan on`, which blanks LE reception for ~10 s in every
# ~16 s. This scanner uses `scan le`, so it never causes that itself.
BT_BUSY_DIR = "/run/biscuit-bt/busy"
BT_BUSY_OWNER = "btproxy"

# Home Assistant's ESPHome integration uses this field to decide whether to warn
# that the firmware is too old for Bluetooth, and it compares it as a version:
# anything that is not version-shaped raises on connect. It is the release of
# the ESPHome API this file follows, not a claim that ESPHome is running here.
ESPHOME_API_RELEASE = "2026.5.1"

# Where the settings pages listen, for Home Assistant's "Visit" link.
# Same store and same default as biscuit_system.settings_port().
SETTINGS_PORT_FILE = "/opt/persist/settings-port"
DEFAULT_SETTINGS_PORT = 8080

# The public release this build is (release=v1.1, build=6-r353), written by the
# package from the APKBUILD's _release; biscuit_system.release() reads it too.
RELEASE_FILE = "/usr/share/biscuit/release"

# The longest gap between scans. Home Assistant marks a remote scanner as not
# scanning after 90 s without an advertisement (habluetooth's
# SCANNER_WATCHDOG_TIMEOUT) and leaves it out when choosing a path to a device,
# so a whole cycle has to fit well inside that.
MAX_IDLE_SECS = 70

# How often to look for the Bluetooth adapter while it is not up yet.
IDENTITY_RETRY_S = 5.0

# How long to wait for the Wi-Fi address before listening on 0.0.0.0 (still on
# the interface only: see serve()).
BIND_WAIT_S = 180
BIND_RETRY_S = 2.0

AVAHI_SERVICE = "/etc/avahi/services/biscuit-btproxy.service"

AF_BLUETOOTH = 31
BTPROTO_HCI = 1
HCI_CHANNEL_MONITOR = 2
HCI_DEV_NONE = 0xFFFF

MONITOR_OP_EVENT = 0x0003
HCI_EV_LE_META = 0x3E
LE_SUB_ADV_REPORT = 0x02
LE_SUB_EXT_ADV_REPORT = 0x0D


def interface_address(iface):
    """The interface's IPv4 address, or None if it has none right now."""
    try:
        import fcntl
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            # SIOCGIFADDR
            packed = fcntl.ioctl(s.fileno(), 0x8915,
                                 struct.pack("256s", iface.encode()[:15]))
            return socket.inet_ntoa(packed[20:24])
        finally:
            s.close()
    except OSError:
        return None


def resolve_bind(cfg):
    """The address to listen on.

    "auto" means the configured interface's own IPv4. At boot Wi-Fi can come up
    after this service, so give it BIND_WAIT_S to get an address. Only if it
    still has none, fall back to 0.0.0.0 and SAY SO. serve() has bound the
    socket to the interface before it asks, so even then only connections that
    arrive on that interface reach the proxy.
    """
    want = str(cfg.get("bind", "auto")).strip()
    if want and want != "auto":
        return want
    iface = str(cfg.get("interface", "wlan0")).strip() or "wlan0"
    deadline = time.monotonic() + BIND_WAIT_S
    logged = False
    while True:
        addr = interface_address(iface)
        if addr:
            return addr
        if time.monotonic() >= deadline:
            break
        if not logged:
            _LOGGER.info("waiting for an address on %s", iface)
            logged = True
        time.sleep(BIND_RETRY_S)
    _LOGGER.warning("%s has no address after %d s; listening on 0.0.0.0, "
                    "on %s only", iface, BIND_WAIT_S, iface)
    return "0.0.0.0"


def settings_port():
    """The settings page's port, as the page reads it (biscuit_system.settings_port):
    80 or a port from 1024 to 65535, 8080 when none is stored or the stored one
    is unusable. The voice assistant reports the same port the same way
    (lva-src/satellite.py, _settings_port). The page's list of reserved ports is
    not repeated: the page never stores one of them."""
    try:
        with open(SETTINGS_PORT_FILE, encoding="ascii") as f:
            port = int(f.read().strip() or DEFAULT_SETTINGS_PORT)
    except (OSError, ValueError):
        return DEFAULT_SETTINGS_PORT
    return port if port == 80 or 1024 <= port <= 65535 else DEFAULT_SETTINGS_PORT


def release_label():
    """The release this Echo runs, as the settings page shows it (v1.1), or ""
    when the file names none: the same checks as biscuit_system.release(),
    and a fork's suffix left out as biscuit_system.short_release() does
    (v1.1-jr -> v1.1)."""
    fields = {}
    try:
        with open(RELEASE_FILE, encoding="utf-8", errors="replace") as f:
            for line in f:
                key, _, value = line.partition("=")
                fields[key.strip()] = value.strip()
    except OSError:
        return ""
    name, build = fields.get("release", ""), fields.get("build", "")
    if (re.fullmatch(r"v[0-9]+\.[0-9]+(\.[0-9]+)?(-[a-z]+)?", name)
            and re.fullmatch(r"[0-9][0-9.]*-r[0-9]+", build)):
        return re.sub(r"-[a-z]+$", "", name)
    return ""


def friendly_name():
    return "%s Bluetooth Proxy" % socket.gethostname()


def load_config():
    """Settings, with defaults chosen from the airtime measurements above."""
    cfg = {
        "enabled": False,
        "scan_secs": 10,
        "idle_secs": 50,
        "port": 6054,
        # Which address to listen on. "auto" resolves the configured network
        # interface's own address, which is what linux_voice_assistant already
        # does for its API on 6053.
        #
        # This used to be a hard-coded 0.0.0.0, which also exposed the proxy on
        # the USB gadget network, on the setup hotspot, and on anything else
        # that ever comes up - for a service that relays the owner's home BLE
        # advertisements and has no authentication of its own. Binding the LAN
        # interface does not authenticate it, but it stops it appearing on
        # networks nobody chose to put it on.
        "bind": "auto",
        "interface": "wlan0",
        "name": "biscuit-btproxy",
        # Active is opt-in on top of the proxy being on. It holds connections,
        # which suspends scanning entirely, and this controller's connection
        # ceiling is unmeasured - so it should be a decision, not a default.
        "active": False,
        "max_connections": active.DEFAULT_LIMIT,
    }
    try:
        with open(CONFIG) as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                k = k.strip().lower().replace("btproxy_", "")
                v = v.strip().strip('"').strip("'")
                if k in ("bind", "interface"):
                    if v:
                        cfg[k] = v
                elif k in ("scan_secs", "idle_secs", "port", "max_connections"):
                    try:
                        cfg[k] = max(1, int(v))
                    except ValueError:
                        pass
                elif k in ("enabled", "active"):
                    cfg[k] = v.lower() in ("1", "yes", "true", "on")
                elif k == "name":
                    if v:
                        cfg["name"] = v
    except OSError:
        pass
    # Also an older btproxy.env's longer gap (the settings page's Light wrote
    # 110 s): every reader of the state file sees the gap the scanner keeps.
    cfg["idle_secs"] = min(cfg["idle_secs"], MAX_IDLE_SECS)
    return cfg


# ---------------------------------------------------------------- framing ---
#
# ESPHome plaintext frame: 0x00, varint payload length, varint message type,
# payload. There is an encrypted (Noise) variant too, but the assistant on this
# device already serves the API in plaintext and Home Assistant accepts it, so
# there is nothing to gain from carrying a crypto dependency here.


def _varint(value):
    out = bytearray()
    while True:
        b = value & 0x7F
        value >>= 7
        if value:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def _read_varint(buf, pos):
    """Return (value, new_pos), or (None, pos) if the buffer is short."""
    result = shift = 0
    while pos < len(buf):
        b = buf[pos]
        pos += 1
        result |= (b & 0x7F) << shift
        if not b & 0x80:
            return result, pos
        shift += 7
        if shift > 63:
            raise ValueError("varint too long")
    return None, pos


def encode_frame(msg_type, payload):
    return bytes([0]) + _varint(len(payload)) + _varint(msg_type) + payload


# Message type ids from the ESPHome API. Hard-coded rather than imported from
# aioesphomeapi.core so this service does not need that package at all; they are
# protocol constants and do not move.
MT_HELLO_REQUEST = 1
MT_HELLO_RESPONSE = 2
# Types 3/4 are named Authentication* in the generated protobuf, though the
# ESPHome docs call this the connect phase.
MT_CONNECT_REQUEST = 3
MT_CONNECT_RESPONSE = 4
MT_DISCONNECT_REQUEST = 5
MT_DISCONNECT_RESPONSE = 6
MT_PING_REQUEST = 7
MT_PING_RESPONSE = 8
MT_DEVICE_INFO_REQUEST = 9
MT_DEVICE_INFO_RESPONSE = 10
MT_LIST_ENTITIES_REQUEST = 11
MT_LIST_ENTITIES_DONE_RESPONSE = 19
MT_SUBSCRIBE_STATES_REQUEST = 20
MT_SUBSCRIBE_BLUETOOTH_LE_ADVERTISEMENTS = 66
MT_BLUETOOTH_LE_RAW_ADVERTISEMENTS_RESPONSE = 93
MT_UNSUBSCRIBE_BLUETOOTH_LE_ADVERTISEMENTS = 87
MT_BLUETOOTH_SCANNER_STATE_RESPONSE = 126
MT_BLUETOOTH_SCANNER_SET_MODE_REQUEST = 127

# BluetoothScannerStateResponse: state = 1, mode = 2, configured_mode = 3, as
# fixed bytes (the tests decode them with the vendored api_pb2's message):
# RUNNING (2) or IDLE (0, the default, so not sent), and ACTIVE (1) for both
# modes.
#
# Home Assistant shows "No scanning" for a proxy that does not report this.
# The mode is always active, because that is what `bluetoothctl scan le` runs
# (LE Set Scan Parameters type 1, and scan responses arrive), and BlueZ offers no
# passive equivalent through it. So a request for another mode is answered with
# the truth rather than obeyed, which Home Assistant's Auto mode copes with: its
# short active windows simply find the scanner already active.
SCANNER_RUNNING_ACTIVE = bytes((0x08, 2, 0x10, 1, 0x18, 1))
SCANNER_IDLE_ACTIVE = bytes((0x10, 1, 0x18, 1))


# ------------------------------------------------------- advertisements -----


def parse_le_adv_reports(body):
    """Yield (address_int, address_type, rssi, ad_bytes) from an LE Meta event.

    Layout after the 0x3E/len/subevent/num_reports header, per report:
        event_type(1) addr_type(1) addr(6, little-endian) data_len(1)
        data(data_len) rssi(1, signed)

    The HCI address is little-endian; Home Assistant wants the MAC as a big
    -endian integer, so it is reversed here rather than in the encoder.
    """
    if len(body) < 4 or body[0] != HCI_EV_LE_META:
        return
    if body[2] != LE_SUB_ADV_REPORT:
        # Extended reports (0x0D) have a different layout. This controller is
        # BT 4.0 and does not emit them; ignoring is safer than mis-parsing.
        return
    num = body[3]
    pos = 4
    for _ in range(num):
        if pos + 9 > len(body):
            return
        addr_type = body[pos + 1]
        addr = body[pos + 2:pos + 8]
        dlen = body[pos + 8]
        pos += 9
        if pos + dlen + 1 > len(body):
            return
        data = bytes(body[pos:pos + dlen])
        pos += dlen
        rssi = struct.unpack_from("<b", body, pos)[0]
        pos += 1
        addr_int = int.from_bytes(bytes(reversed(addr)), "big")
        yield addr_int, addr_type, rssi, data


class MonitorReader(threading.Thread):
    """Read raw LE advertising reports off the HCI monitor channel.

    Passive: it observes what the controller already reports and never sends a
    command, so it cannot disturb bluetoothd, an A2DP stream or a pairing
    session. Advertisements are dropped when nobody is subscribed, so an
    unsubscribed proxy costs nothing but a blocked recv.
    """

    daemon = True

    def __init__(self):
        super().__init__(name="hci-monitor")
        self.q = queue.Queue(maxsize=2000)
        self.subscribed = threading.Event()
        self.seen = 0
        self.dropped = 0
        self._stop = threading.Event()

    def stop(self):
        self._stop.set()

    def run(self):
        try:
            s = socket.socket(AF_BLUETOOTH, socket.SOCK_RAW | socket.SOCK_CLOEXEC,
                              BTPROTO_HCI)
            s.bind((HCI_DEV_NONE, HCI_CHANNEL_MONITOR))
        except OSError as err:
            _LOGGER.error("cannot open the HCI monitor socket: %s", err)
            return
        _LOGGER.info("HCI monitor open")
        s.settimeout(1.0)
        while not self._stop.is_set():
            try:
                data = s.recv(4096)
            except socket.timeout:
                continue
            except OSError as err:
                _LOGGER.error("monitor read failed: %s", err)
                return
            if len(data) < 6:
                continue
            opcode, _index, plen = struct.unpack_from("<HHH", data, 0)
            if opcode != MONITOR_OP_EVENT:
                continue
            body = data[6:6 + plen]
            for adv in parse_le_adv_reports(body):
                self.seen += 1
                if not self.subscribed.is_set():
                    continue
                try:
                    self.q.put_nowait(adv)
                except queue.Full:
                    # A stalled client must not grow this without bound. Losing
                    # an advertisement is harmless - they repeat.
                    self.dropped += 1


def bt_busy_holders(ignore=None):
    """Owners currently holding the connect flag, skipping dead ones.

    A flag file is named after its owner and holds that owner's PID, so a holder
    that crashed mid-connect does not silence the scanner forever.
    """
    held = []
    try:
        names = os.listdir(BT_BUSY_DIR)
    except OSError:
        return held
    for name in names:
        if name == ignore:
            continue
        path = os.path.join(BT_BUSY_DIR, name)
        try:
            with open(path) as fh:
                pid = int(fh.read().strip() or "0")
        except (OSError, ValueError):
            pid = 0
        if pid > 0 and not os.path.exists("/proc/%d" % pid):
            try:
                os.unlink(path)
            except OSError:
                pass
            continue
        held.append(name)
    return held


def bt_busy_set(held):
    """Publish or clear this process's connect flag."""
    path = os.path.join(BT_BUSY_DIR, BT_BUSY_OWNER)
    try:
        if held:
            os.makedirs(BT_BUSY_DIR, exist_ok=True)
            with open(path, "w") as fh:
                fh.write(str(os.getpid()))
        else:
            os.unlink(path)
    except OSError:
        pass


class Scanner(threading.Thread):
    """Drive LE discovery in a window/idle cycle.

    bluetoothctl is used rather than BlueZ over D-Bus because it is already
    installed, needs no binding, and this is the one place where being a
    subprocess costs nothing - it runs once per cycle, not per advertisement.

    Discovery is what makes the controller report advertisements; the monitor
    socket only observes. Some advertisements do arrive with no discovery
    running, because bluetoothd keeps its own passive scan for reconnects - but
    that is not something to rely on, hence the explicit cycle.
    """

    daemon = True

    def __init__(self, scan_secs, idle_secs, monitor):
        super().__init__(name="scanner")
        self.scan_secs = scan_secs
        self.idle_secs = idle_secs
        self.monitor = monitor
        self.cycles = 0
        self._stop = threading.Event()
        self._paused = threading.Event()

    def stop(self):
        self._stop.set()

    def set_paused(self, paused):
        if paused:
            self._paused.set()
        else:
            self._paused.clear()

    def run(self):
        while not self._stop.is_set():
            # Suspended while a GATT connection is open - see
            # ProxyServer.set_scan_paused.
            if self._paused.is_set():
                self._stop.wait(1.0)
                continue
            # The settings portal is pairing or connecting. Discovery raised
            # underneath a connection attempt is what produces
            # le-connection-abort-by-local, so stay off the air until it is
            # done. See bt_busy_holders for why this covers connects only.
            if bt_busy_holders(ignore=BT_BUSY_OWNER):
                self._stop.wait(1.0)
                continue
            # Only burn airtime when Home Assistant is actually listening.
            if not self.monitor.subscribed.is_set():
                self._stop.wait(2.0)
                continue
            self.cycles += 1
            try:
                subprocess.run(
                    ["bluetoothctl", "--timeout", str(self.scan_secs), "scan", "le"],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    timeout=self.scan_secs + 15, check=False)
            except (OSError, subprocess.TimeoutExpired) as err:
                _LOGGER.warning("scan cycle failed: %s", err)
            self._stop.wait(self.idle_secs)


def publish_state(cfg, monitor, scanner, clients, activep=None):
    """A small status file, the shape the ring and volume services already use."""
    nl = chr(10)
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        tmp = STATE + ".tmp"
        with open(tmp, "w") as f:
            f.write("enabled=%s%s" % ("1" if cfg["enabled"] else "0", nl))
            f.write("scan_secs=%d%s" % (cfg["scan_secs"], nl))
            f.write("idle_secs=%d%s" % (cfg["idle_secs"], nl))
            f.write("port=%d%s" % (cfg["port"], nl))
            f.write("bind=%s%s" % (cfg.get("bind", "auto"), nl))
            f.write("interface=%s%s" % (cfg.get("interface", "wlan0"), nl))
            f.write("clients=%d%s" % (clients, nl))
            f.write("subscribed=%s%s" % ("1" if monitor.subscribed.is_set() else "0", nl))
            f.write("adverts_seen=%d%s" % (monitor.seen, nl))
            f.write("adverts_dropped=%d%s" % (monitor.dropped, nl))
            f.write("scan_cycles=%d%s" % (scanner.cycles if scanner else 0, nl))
            # The settings page and the Home Assistant switch both read their
            # state from here rather than from the config, so that what they
            # show is what the service is doing, not what it was last asked.
            f.write("active=%s%s" % ("1" if activep is not None else "0", nl))
            f.write("connections=%d%s"
                    % (len(activep.connected) if activep is not None else 0, nl))
            f.write("max_connections=%d%s"
                    % (activep.limit if activep is not None else 0, nl))
        os.rename(tmp, STATE)
    except OSError:
        pass


class ProxyConnection(threading.Thread):
    """One Home Assistant connection."""

    daemon = True

    def __init__(self, sock, addr, cfg, monitor, server):
        super().__init__(name="conn")
        self.sock = sock
        self.addr = addr
        self.cfg = cfg
        self.monitor = monitor
        self.server = server
        self.subscribed = False
        self.buf = bytearray()
        self.framed = False             # a whole frame has arrived
        self.closed = threading.Event()
        self.pump = None
        # One frame at a time on this socket: the reader thread, the
        # advertisement pump, the active module and set_scan_paused (from
        # another connection's thread) all send on it.
        self._send_lock = threading.Lock()

    def close(self):
        """End this connection from another thread: its recv returns at once."""
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def send(self, msg_type, msg):
        data = encode_frame(msg_type, msg.SerializeToString())
        with self._send_lock:
            self.sock.sendall(data)

    def send_scanner_state(self):
        # Read the flag and encode under the send lock, so an answer that read
        # "running" cannot go out after the newer "idle" of a pause.
        with self._send_lock:
            state = SCANNER_IDLE_ACTIVE if self.server.scan_paused else SCANNER_RUNNING_ACTIVE
            self.sock.sendall(encode_frame(MT_BLUETOOTH_SCANNER_STATE_RESPONSE, state))

    def device_info(self):
        info = DeviceInfoResponse()
        info.name = self.cfg["name"]
        info.friendly_name = friendly_name()
        mac = self.server.adapter_mac()
        info.mac_address = mac
        info.bluetooth_mac_address = mac
        info.esphome_version = ESPHOME_API_RELEASE
        # A project name also tells Home Assistant that firmware updates are
        # this project's business, so it never suggests updating ESPHome.
        info.project_name = "postmarketOS.Amazon Echo Dot (2016)"
        info.model = "Amazon Echo Dot (2016)"
        info.manufacturer = "postmarketOS"
        # Home Assistant shows it as the firmware, beside the API release.
        info.project_version = release_label()
        # This is what puts "Visit" on the device page in Home Assistant.
        info.webserver_port = settings_port()
        flags = FEATURE_PASSIVE_SCAN | FEATURE_RAW_ADVERTISEMENTS | FEATURE_STATE_AND_MODE
        if self.cfg.get("active"):
            flags |= FEATURE_ACTIVE_CONNECTIONS
        info.bluetooth_proxy_feature_flags = flags
        return info

    def run(self):
        _LOGGER.info("client connected: %s", self.addr)
        started = time.monotonic()
        try:
            self.sock.settimeout(1.0)
            self.pump = threading.Thread(target=self.pump_advertisements, daemon=True)
            self.pump.start()
            while True:
                try:
                    data = self.sock.recv(4096)
                except socket.timeout:
                    if not self.framed and time.monotonic() - started > FIRST_FRAME_S:
                        warn_limited("no message from %s within %d s; closing",
                                     self.addr, FIRST_FRAME_S)
                        break
                    continue
                if not data:
                    break
                self.buf += data
                if not self.drain():
                    break
                if len(self.buf) > MAX_FRAME + 32:
                    break
        except OSError as err:
            _LOGGER.debug("client %s: %s", self.addr, err)
        finally:
            _LOGGER.info("client disconnected: %s", self.addr)
            self.subscribed = False
            self.closed.set()
            try:
                self.sock.close()
            except OSError:
                pass
            if self.server.active is not None:
                self.server.active.client_gone(self)
            self.server.drop(self)

    def drain(self):
        """Parse whole frames out of the buffer. False means close the link."""
        while True:
            if len(self.buf) < 3:
                return True
            if self.buf[0] != 0:
                warn_limited("frame desync from %s; closing", self.addr)
                return False
            try:
                length, pos = _read_varint(self.buf, 1)
                if length is None:
                    return True
                if length > MAX_FRAME:
                    warn_limited("frame of %d bytes from %s; closing", length, self.addr)
                    return False
                msg_type, pos = _read_varint(self.buf, pos)
            except ValueError:                  # a varint longer than 64 bits
                warn_limited("bad frame header from %s; closing", self.addr)
                return False
            if msg_type is None:
                return True
            if len(self.buf) < pos + length:
                return True
            payload = bytes(self.buf[pos:pos + length])
            del self.buf[:pos + length]
            self.framed = True
            if not self.handle(msg_type, payload):
                return False

    def handle(self, msg_type, payload):
        if msg_type == MT_HELLO_REQUEST:
            req = HelloRequest.FromString(payload)
            _LOGGER.debug("hello from %s", req.client_info)
            self.send(MT_HELLO_RESPONSE, HelloResponse(
                api_version_major=1, api_version_minor=10, name=self.cfg["name"]))
        elif msg_type == MT_CONNECT_REQUEST:
            self.send(MT_CONNECT_RESPONSE, AuthenticationResponse())
        elif msg_type == MT_DEVICE_INFO_REQUEST:
            self.send(MT_DEVICE_INFO_RESPONSE, self.device_info())
        elif msg_type == MT_LIST_ENTITIES_REQUEST:
            # A proxy exposes no entities of its own; HA still expects the done.
            self.send(MT_LIST_ENTITIES_DONE_RESPONSE, ListEntitiesDoneResponse())
        elif msg_type == MT_SUBSCRIBE_STATES_REQUEST:
            pass
        elif msg_type == MT_PING_REQUEST:
            self.send(MT_PING_RESPONSE, PingResponse())
        elif msg_type == MT_DISCONNECT_REQUEST:
            self.send(MT_DISCONNECT_RESPONSE, DisconnectResponse())
            return False
        elif msg_type == MT_SUBSCRIBE_BLUETOOTH_LE_ADVERTISEMENTS:
            _LOGGER.info("Home Assistant subscribed to advertisements")
            self.subscribed = True
            self.monitor.subscribed.set()
            # Home Assistant takes this as proof the subscription landed, and
            # keeps resubscribing and warning until it arrives.
            self.send_scanner_state()
        elif msg_type == MT_BLUETOOTH_SCANNER_SET_MODE_REQUEST:
            self.send_scanner_state()
        elif msg_type == MT_UNSUBSCRIBE_BLUETOOTH_LE_ADVERTISEMENTS:
            _LOGGER.info("Home Assistant unsubscribed")
            self.subscribed = False
            self.server.refresh_subscription()
        elif self.server.active is not None:
            # Everything GATT-shaped belongs to the active module. It answers
            # False for anything it does not own, so an unknown message is
            # ignored here rather than mistaken for one of its own.
            return self.server.active.handle(self, msg_type, payload) or True
        return True

    def pump_advertisements(self):
        """Forward advertisements in batches.

        Batched because the field is repeated and a busy room produces hundreds
        of reports a second; one frame per advertisement would spend more time
        in syscalls than on the radio.
        """
        while not self.closed.is_set():
            if not self.subscribed:
                time.sleep(0.2)
                continue
            batch = []
            deadline = time.monotonic() + 0.25
            while time.monotonic() < deadline and len(batch) < 32:
                try:
                    batch.append(self.monitor.q.get(timeout=0.1))
                except queue.Empty:
                    break
            if not batch:
                continue
            msg = BluetoothLERawAdvertisementsResponse()
            for addr, addr_type, rssi, data in batch:
                a = msg.advertisements.add()
                a.address = addr
                a.address_type = addr_type
                a.rssi = rssi
                a.data = data
            try:
                self.send(MT_BLUETOOTH_LE_RAW_ADVERTISEMENTS_RESPONSE, msg)
            except OSError:
                return


class ProxyServer:
    """Accept Home Assistant connections and hold the shared scanner state."""

    def __init__(self, cfg, monitor, scanner=None):
        self.cfg = cfg
        self.monitor = monitor
        self.scanner = scanner
        self.clients = []
        self.lock = threading.Lock()
        self._mac = None
        self.active = None
        self.scan_paused = False
        if cfg.get("active"):
            # Imported lazily via the module so a passive-only device never
            # loads jeepney or opens a bus connection.
            self.active = active.ActiveProxy(
                api_pb2,
                limit=int(cfg.get("max_connections") or active.DEFAULT_LIMIT),
                on_scan_pause=self.set_scan_paused)
            _LOGGER.info("active connections enabled (limit %d)", self.active.limit)

    def set_scan_paused(self, paused):
        """Scanning and connecting cannot overlap on this radio.

        A connection attempt while the adapter is discovering fails every time
        with le-connection-abort-by-local. So the scanner is suspended for as
        long as any connection is open, and resumes when the last one closes -
        advertisements simply stop arriving for that period, which Home
        Assistant tolerates far better than connections that will not open.

        The same flag is published for the settings portal, so a user pressing
        "Scan" for a speaker while Home Assistant holds a GATT connection defers
        instead of tearing it down. Every subscribed client is told the
        scanner's new state (idle while paused).
        """
        if self.scanner is not None:
            self.scanner.set_paused(paused)
        bt_busy_set(paused)
        self.scan_paused = paused
        with self.lock:
            subscribers = [c for c in self.clients if c.subscribed]
        for conn in subscribers:
            try:
                conn.send_scanner_state()
            except OSError:
                pass

    def adapter_mac(self):
        """The Bluetooth adapter's address, or None until it is up.

        Home Assistant keys an ESPHome device on mac_address and treats any
        other value at the same address as a different device, refusing it
        until the user repairs the entry. So this has to be the same answer on
        every boot, and it has to differ from the wlan0 address the voice
        assistant reports. That rules out a stand-in while bluetoothd is still
        coming up, which on this device is about 40 s after boot: serve() waits
        for the real address instead.

        This kernel exposes no address file under /sys/class/bluetooth/hci0,
        hence bluetoothctl.
        """
        if self._mac is None:
            self._mac = self._resolve_mac()
        return self._mac

    def _resolve_mac(self):
        try:
            out = subprocess.run(["bluetoothctl", "show"], capture_output=True,
                                 text=True, timeout=8).stdout
        except (OSError, subprocess.TimeoutExpired):
            return None
        for line in out.splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[0] == "Controller":
                mac = parts[1].upper()
                if len(mac) == 17 and mac != "00:00:00:00:00:00":
                    return mac
        return None

    def wait_for_identity(self):
        """Block until the adapter's address is known."""
        logged = False
        while self.adapter_mac() is None:
            if not logged:
                _LOGGER.info("waiting for the Bluetooth adapter")
                logged = True
            time.sleep(IDENTITY_RETRY_S)

    def drop(self, conn):
        with self.lock:
            if conn in self.clients:
                self.clients.remove(conn)
        self.refresh_subscription()

    def refresh_subscription(self):
        """Stop scanning when the last subscriber goes away.

        This is what makes the airtime cost proportional: with nobody
        subscribed the scanner idles and Wi-Fi gets its throughput back.
        """
        with self.lock:
            any_sub = any(c.subscribed for c in self.clients)
        if any_sub:
            self.monitor.subscribed.set()
        else:
            self.monitor.subscribed.clear()

    def serve(self, scanner):
        # Before the waits: the settings page waits for this file after a toggle.
        publish_state(self.cfg, self.monitor, scanner, 0, self.active)
        self.wait_for_identity()
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        iface = str(self.cfg.get("interface", "wlan0")).strip() or "wlan0"
        if str(self.cfg.get("bind", "auto")).strip() in ("", "auto"):
            # Only packets that arrive on the configured interface reach the
            # proxy, also when the address below is the 0.0.0.0 fallback.
            while True:
                try:
                    srv.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE,
                                   iface.encode() + b"\0")
                    break
                except OSError as err:          # ENODEV: the interface is not there yet
                    _LOGGER.warning("waiting for %s before listening (%s)", iface, err)
                    time.sleep(10)
        host = resolve_bind(self.cfg)
        srv.bind((host, self.cfg["port"]))
        srv.listen(4)
        srv.settimeout(2.0)
        # Only now: Home Assistant connects as soon as it sees the record.
        publish_mdns(self.cfg, self.adapter_mac())
        _LOGGER.info("listening on %s:%d as %s (%s)",
                     host, self.cfg["port"], self.cfg["name"], self.adapter_mac())
        last_state = 0.0
        while True:
            try:
                sock, addr = srv.accept()
            except socket.timeout:
                sock = None
            except OSError as err:
                _LOGGER.error("accept failed: %s", err)
                return
            if sock is not None:
                conn = idle = None
                with self.lock:
                    if len(self.clients) >= MAX_CLIENTS:
                        # Full: the oldest connection that has not subscribed
                        # to advertisements makes room. Home Assistant
                        # subscribes as soon as it connects.
                        idle = next((c for c in self.clients if not c.subscribed), None)
                        if idle is not None:
                            self.clients.remove(idle)
                    if len(self.clients) < MAX_CLIENTS:
                        conn = ProxyConnection(sock, addr[0], self.cfg, self.monitor, self)
                        self.clients.append(conn)
                if idle is not None:
                    warn_limited("too many clients; closing the unsubscribed one from %s", idle.addr)
                    idle.close()
                if conn is None:
                    sock.close()
                    warn_limited("too many clients; refused %s", addr[0])
                else:
                    _keepalive(sock)
                    conn.start()
            now = time.monotonic()
            if now - last_state > 5.0:
                last_state = now
                with self.lock:
                    n = len(self.clients)
                publish_state(self.cfg, self.monitor, scanner, n, self.active)


def mdns_service(port, mac):
    """The avahi service file that makes Home Assistant offer this proxy.

    Home Assistant drops an _esphomelib._tcp record with no `mac` TXT entry
    (mdns_missing_mac in its config flow), so a static file cannot do this: the
    address is this device's own. `version` and `friendly_name` are what real
    ESPHome devices send alongside it.
    """
    nl = chr(10)
    txt = (("version", ESPHOME_API_RELEASE),
           ("mac", mac.replace(":", "").lower()),
           ("friendly_name", friendly_name()),
           ("network", "wifi"))
    return nl.join(
        ['<?xml version="1.0" standalone=\'no\'?>',
         '<!DOCTYPE service-group SYSTEM "avahi-service.dtd">',
         "<!-- Written by biscuit-btproxy, removed while it is off. -->",
         "<service-group>",
         '  <name replace-wildcards="yes">%h Bluetooth Proxy</name>',
         "  <service>",
         "    <type>_esphomelib._tcp</type>",
         "    <port>%d</port>" % port]
        + ["    <txt-record>%s=%s</txt-record>" % (k, escape(v)) for k, v in txt]
        + ["  </service>", "</service-group>", ""])


def publish_mdns(cfg, mac):
    """Advertise the proxy. avahi notices changes in its directory by itself.

    This image ships the avahi daemon but no avahi CLI tools, and a file avoids
    supervising a subprocess whose only job is to sit there. Rewritten only when
    it differs, so a service restart is not announced to the network.
    """
    want = mdns_service(cfg["port"], mac)
    try:
        with open(AVAHI_SERVICE) as f:
            if f.read() == want:
                return
    except OSError:
        pass
    try:
        tmp = AVAHI_SERVICE + ".tmp"
        with open(tmp, "w") as f:
            f.write(want)
        os.chmod(tmp, 0o644)
        os.replace(tmp, AVAHI_SERVICE)
    except OSError as err:
        _LOGGER.warning("cannot advertise over mDNS (%s); add this device "
                        "by address in Home Assistant", err)


def unpublish_mdns():
    """A proxy that is off should not be offered to Home Assistant."""
    try:
        os.unlink(AVAHI_SERVICE)
    except OSError:
        pass


def main():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s")
    cfg = load_config()

    monitor = MonitorReader()
    if not cfg["enabled"]:
        # Stay running but inert, so enabling from :8080 or Home Assistant is a
        # service restart rather than a runlevel change, and the state file
        # still exists for the settings page to read.
        _LOGGER.info("disabled in %s; idling", CONFIG)
        unpublish_mdns()
        publish_state(cfg, monitor, None, 0)
        while True:
            time.sleep(3600)

    monitor.start()
    scanner = Scanner(cfg["scan_secs"], cfg["idle_secs"], monitor)
    scanner.start()
    _LOGGER.info("passive proxy up: %ds scan every %ds",
                 cfg["scan_secs"], cfg["scan_secs"] + cfg["idle_secs"])
    try:
        ProxyServer(cfg, monitor, scanner).serve(scanner)
    finally:
        scanner.stop()
        monitor.stop()


if __name__ == "__main__":
    main()
