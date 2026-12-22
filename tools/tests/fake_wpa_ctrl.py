#!/usr/bin/env python3
"""A scriptable stand-in for wpa_supplicant 2.11's control socket, for the host
tests of the settings page's change of Wi-Fi network (test_wifi_change.py,
test-wifi-page-trial.sh). Not packaged. Standard library only.

It answers on a unix datagram socket, as wpa_supplicant does, the commands
biscuit-netcfg.py sends: PING, ATTACH, DETACH, STATUS, LIST_NETWORKS,
ADD_NETWORK, SET_NETWORK, GET_NETWORK, ENABLE_NETWORK, DISABLE_NETWORK,
SELECT_NETWORK, REMOVE_NETWORK, SAVE_CONFIG, SCAN (plain and TYPE=ONLY),
SCAN_RESULTS, SIGNAL_POLL, RECONNECT, REASSOCIATE. Each is modelled on what
2.11 does, as far as these tests need it:

- ADD_NETWORK adds a network disabled; ENABLE_NETWORK while connected starts
  no join; SELECT_NETWORK disables every other network and joins the one
  selected; DISABLE_NETWORK or REMOVE_NETWORK of the current network
  disconnects, and then the best enabled network is joined.
- A quoted value is every byte between the first and the LAST double quote,
  with no escapes (wpa_config_parse_string, wpa_config_parse_psk); a
  passphrase must be 8 to 63 bytes without control characters.
- A plain SCAN while COMPLETED runs the network selection: an enabled network
  of higher priority on the air is switched to. SCAN TYPE=ONLY does not.
- SAVE_CONFIG writes the file (mode 0644, as wpa_supplicant's 0022 umask
  makes it).

How a join to a network ends is scripted by its name ("air"): ok (joined,
and the fake DHCP gives an address), no_dhcp (joined, no address), wrong_key
(CTRL-EVENT-SSID-TEMP-DISABLED reason=WRONG_KEY, then the next best),
never (stays ASSOCIATING), absent (not on the air: NETWORK-NOT-FOUND). A
name not listed is absent. Further switches: silent_on (a command prefix;
from that command on nothing is answered), save_fail, join_delay.

The fake DHCP client and ip of the tests read STATE_DIR/link ("COMPLETED yes"
when joined to a network whose air gives an address) and keep the address in
STATE_DIR/addr; this fake writes link only. Every command received is kept
in .log, and every scan request with the state it came in, in .scans.

As a program (for the shell test, standing in for wpa_supplicant -B):

    fake_wpa_ctrl.py --ctrl-dir DIR --state-dir DIR --conf FILE \
        [--air NAME=BEHAVIOUR]... [--save-fail]

loads the networks from FILE, joins the best one and serves until killed;
it writes STATE_DIR/pid and STATE_DIR/state (the wpa_state, for wpa_cli).
"""

import argparse
import os
import select
import socket
import sys
import threading
import time

ON_AIR = ("ok", "no_dhcp", "wrong_key", "never")


def parse_string(value):
    """bytes of a "quoted" or hex value, or None (wpa_config_parse_string)."""
    if value.startswith('"'):
        end = value.rfind('"')
        if end <= 0 or end != len(value) - 1:
            return None
        return value[1:end].encode("utf-8", "surrogateescape")
    try:
        return bytes.fromhex(value) if len(value) % 2 == 0 and value else None
    except ValueError:
        return None


def quote_or_hex(raw):
    """How wpa_supplicant writes a name: quoted when printable ASCII."""
    if all(32 <= b < 127 for b in raw):
        return '"' + raw.decode("ascii") + '"'
    return raw.hex()


def parse_conf(text):
    """(globals, [ {"fields": [(k, v)], "disabled": bool, "priority": int} ])."""
    head, nets, cur = [], [], None
    for raw in text.splitlines():
        line = raw.strip()
        if cur is None:
            if line.startswith("network={"):
                cur = {"fields": [], "disabled": False, "priority": 0}
            elif line and not line.startswith("#"):
                head.append(line)
            continue
        if line == "}":
            nets.append(cur)
            cur = None
            continue
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        if key == "disabled":
            cur["disabled"] = value.strip() != "0"
        elif key == "priority":
            cur["priority"] = int(value)
        else:
            cur["fields"].append((key, value))
    return head, nets


class FakeWpa:
    def __init__(self, ctrl_dir, state_dir, conf=None, iface="wlan0"):
        self.path = os.path.join(ctrl_dir, iface)
        self.state_dir = state_dir
        self.conf = conf
        self.globals = ["ctrl_interface=/var/run/wpa_supplicant", "update_config=1"]
        self.nets = {}
        self.order = []
        self.next_id = 0
        self.current = None
        self.pending = None          # (id, due)
        self.state = "DISCONNECTED"
        self.temp_disabled = set()
        self.air = {}
        self.join_delay = 0.2
        self.silent_on = None
        self.silent = False
        self.save_fail = False
        self.scan_busy = False
        self.log = []
        # As a program: every command is also appended here at once, a
        # passphrase replaced by "[value]".
        self.cmd_file = None
        self.scans = []
        self.saves = 0
        self.monitors = set()
        self.lock = threading.RLock()
        self._last_nf = 0.0
        # Nothing moves by itself while frozen (a state set by a test stays).
        self.frozen = False
        self._stop = False
        self._thread = None
        self.sock = None
        os.makedirs(ctrl_dir, exist_ok=True)
        os.makedirs(state_dir, exist_ok=True)

    # --- set-up from a test -------------------------------------------------

    def load_conf(self, text):
        head, nets = parse_conf(text)
        self.globals = head or self.globals
        for n in nets:
            nid = self.next_id
            self.next_id += 1
            self.nets[nid] = n
            self.order.append(nid)
        return self

    def add(self, ssid, psk=None, priority=0, disabled=False, extra=()):
        fields = [("ssid", quote_or_hex(ssid.encode("utf-8")))]
        if psk is None:
            fields.append(("key_mgmt", "NONE"))
        else:
            fields.append(("psk", '"%s"' % psk))
        fields.extend(extra)
        nid = self.next_id
        self.next_id += 1
        self.nets[nid] = {"fields": fields, "disabled": disabled, "priority": priority}
        self.order.append(nid)
        return nid

    def connect_now(self, nid):
        """Already joined to NID (as after the boot), without events."""
        with self.lock:
            self.current = nid
            self.pending = None
            self.state = "COMPLETED"
            self._write_link()

    def name(self, nid):
        for k, v in self.nets[nid]["fields"]:
            if k == "ssid":
                return parse_string(v)
        return None

    def field(self, nid, key):
        for k, v in self.nets[nid]["fields"]:
            if k == key:
                return v
        return None

    def ids_named(self, name):
        if isinstance(name, str):
            name = name.encode("utf-8")
        return [i for i in self.order if self.name(i) == name]

    def behaviour(self, nid):
        name = self.name(nid) or b""
        return self.air.get(name.decode("utf-8", "surrogateescape"), "absent")

    def conf_text(self):
        out = "\n".join(self.globals) + "\n"
        for nid in self.order:
            n = self.nets[nid]
            out += "network={\n"
            for k, v in n["fields"]:
                out += "\t%s=%s\n" % (k, v)
            if n["priority"]:
                out += "\tpriority=%d\n" % n["priority"]
            if n["disabled"]:
                out += "\tdisabled=1\n"
            out += "}\n"
        return out

    # --- the radio ------------------------------------------------------------

    def _write_link(self):
        dhcp = "no"
        if self.state == "COMPLETED" and self.current is not None and \
                self.behaviour(self.current) == "ok":
            dhcp = "yes"
        try:
            with open(os.path.join(self.state_dir, "link"), "w") as f:
                f.write("%s %s\n" % (self.state, dhcp))
            with open(os.path.join(self.state_dir, "state"), "w") as f:
                f.write(self.state + "\n")
        except OSError:
            pass

    def _event(self, text):
        msg = ("<3>" + text).encode("utf-8", "surrogateescape")
        for addr in list(self.monitors):
            try:
                self.sock.sendto(msg, addr)
            except OSError:
                self.monitors.discard(addr)

    def _disconnect(self):
        if self.current is not None or self.pending is not None:
            self._event("CTRL-EVENT-DISCONNECTED bssid=02:00:00:00:00:01 reason=3 locally_generated=1")
        self.current = None
        self.pending = None
        self.state = "DISCONNECTED"
        self._write_link()

    def _best(self, exclude=()):
        cands = [i for i in self.order
                 if not self.nets[i]["disabled"] and i not in self.temp_disabled
                 and i not in exclude and self.behaviour(i) in ON_AIR]
        if not cands:
            return None
        top = max(self.nets[i]["priority"] for i in cands)
        return [i for i in cands if self.nets[i]["priority"] == top][0]

    def _start_join(self, nid):
        self.current = None
        self.pending = (nid, time.monotonic() + self.join_delay)
        self.state = "ASSOCIATING"
        self._write_link()

    def tick(self):
        with self.lock:
            if self.frozen:
                return
            now = time.monotonic()
            if self.pending and now >= self.pending[1]:
                nid = self.pending[0]
                self.pending = None
                if nid not in self.nets:
                    self.state = "DISCONNECTED"
                else:
                    how = self.behaviour(nid)
                    if how in ("ok", "no_dhcp"):
                        self.current = nid
                        self.state = "COMPLETED"
                        self._event("CTRL-EVENT-CONNECTED - Connection to 02:00:00:00:00:01 "
                                    "completed [id=%d id_str=]" % nid)
                    elif how == "wrong_key":
                        self.state = "DISCONNECTED"
                        self.temp_disabled.add(nid)
                        self._event('CTRL-EVENT-SSID-TEMP-DISABLED id=%d ssid="%s" auth_failures=1 '
                                    'duration=10 reason=WRONG_KEY'
                                    % (nid, (self.name(nid) or b"").decode("utf-8", "replace")))
                    elif how == "never":
                        self.pending = (nid, float("inf"))
                        self.state = "ASSOCIATING"
                self._write_link()
            if self.state in ("DISCONNECTED", "SCANNING") and not self.pending:
                best = self._best()
                if best is not None:
                    self._start_join(best)
                elif any(not n["disabled"] for n in self.nets.values()):
                    if self.state != "SCANNING":
                        self.state = "SCANNING"
                        self._write_link()
                    if now - self._last_nf >= 0.5:
                        self._last_nf = now
                        self._event("CTRL-EVENT-NETWORK-NOT-FOUND")

    # --- the commands ---------------------------------------------------------

    def handle(self, cmd, addr):
        with self.lock:
            self.log.append(cmd)
            if self.cmd_file:
                shown = cmd
                if cmd.startswith("SET_NETWORK") and len(cmd.split(" ")) > 2 and cmd.split(" ")[2] == "psk":
                    shown = " ".join(cmd.split(" ")[:3]) + " [value]"
                with open(self.cmd_file, "a", encoding="utf-8", errors="replace") as f:
                    f.write(shown + "\n")
            if self.silent_on and cmd.startswith(self.silent_on):
                self.silent = True
            if self.silent:
                return None
            word, _, rest = cmd.partition(" ")
            fn = getattr(self, "c_" + word.replace("-", "_"), None)
            if fn is None:
                return "UNKNOWN COMMAND\n"
            return fn(rest, addr)

    def c_PING(self, rest, addr):
        return "PONG\n"

    def c_ATTACH(self, rest, addr):
        self.monitors.add(addr)
        return "OK\n"

    def c_DETACH(self, rest, addr):
        self.monitors.discard(addr)
        return "OK\n"

    def c_STATUS(self, rest, addr):
        out = []
        nid = self.current if self.current is not None else (self.pending[0] if self.pending else None)
        if self.state == "COMPLETED" and self.current is not None:
            out += ["bssid=02:00:00:00:00:01", "freq=2437"]
        if nid is not None and nid in self.nets:
            out += ["ssid=" + (self.name(nid) or b"").decode("utf-8", "replace"), "id=%d" % nid,
                    "mode=station", "key_mgmt=WPA2-PSK"]
        out.append("wpa_state=" + self.state)
        if os.path.exists(os.path.join(self.state_dir, "addr")):
            with open(os.path.join(self.state_dir, "addr")) as f:
                out.append("ip_address=" + f.read().strip())
        out.append("address=02:00:00:00:00:aa")
        return "\n".join(out) + "\n"

    def c_LIST_NETWORKS(self, rest, addr):
        out = ["network id / ssid / bssid / flags"]
        for nid in self.order:
            flags = ""
            if nid == self.current:
                flags += "[CURRENT]"
            if self.nets[nid]["disabled"]:
                flags += "[DISABLED]"
            if nid in self.temp_disabled:
                flags += "[TEMP-DISABLED]"
            out.append("%d\t%s\tany\t%s" % (nid, (self.name(nid) or b"").decode("utf-8", "replace"), flags))
        return "\n".join(out) + "\n"

    def c_ADD_NETWORK(self, rest, addr):
        nid = self.next_id
        self.next_id += 1
        self.nets[nid] = {"fields": [], "disabled": True, "priority": 0}
        self.order.append(nid)
        return "%d\n" % nid

    def _nid(self, text):
        try:
            nid = int(text)
        except ValueError:
            return None
        return nid if nid in self.nets else None

    def c_SET_NETWORK(self, rest, addr):
        parts = rest.split(" ", 2)
        if len(parts) != 3:
            return "FAIL\n"
        nid = self._nid(parts[0])
        key, value = parts[1], parts[2]
        if nid is None:
            return "FAIL\n"
        n = self.nets[nid]
        if key == "ssid":
            raw = parse_string(value)
            if raw is None or not 0 < len(raw) <= 32:
                return "FAIL\n"
        elif key == "psk":
            if value.startswith('"'):
                raw = parse_string(value)
                if raw is None or not 8 <= len(raw) <= 63 or any(b < 32 or b == 127 for b in raw):
                    return "FAIL\n"
            elif not (len(value) == 64 and all(c in "0123456789abcdefABCDEF" for c in value)):
                return "FAIL\n"
        elif key == "priority":
            try:
                n["priority"] = int(value)
            except ValueError:
                return "FAIL\n"
            return "OK\n"
        elif key == "disabled":
            n["disabled"] = value != "0"
            return "OK\n"
        elif not value:
            return "FAIL\n"
        n["fields"] = [(k, v) for k, v in n["fields"] if k != key] + [(key, value)]
        return "OK\n"

    def c_GET_NETWORK(self, rest, addr):
        parts = rest.split(" ")
        if len(parts) != 2:
            return "FAIL\n"
        nid = self._nid(parts[0])
        if nid is None:
            return "FAIL\n"
        if parts[1] == "priority":
            return "%d" % self.nets[nid]["priority"]
        if parts[1] == "disabled":
            return "1" if self.nets[nid]["disabled"] else "0"
        value = self.field(nid, parts[1])
        if value is None:
            return "FAIL\n"
        return "*" if parts[1] == "psk" else value

    def c_ENABLE_NETWORK(self, rest, addr):
        ids = list(self.order) if rest == "all" else [self._nid(rest)]
        if None in ids:
            return "FAIL\n"
        for nid in ids:
            self.nets[nid]["disabled"] = False
            self.temp_disabled.discard(nid)
        return "OK\n"

    def c_DISABLE_NETWORK(self, rest, addr):
        nid = self._nid(rest)
        if nid is None:
            return "FAIL\n"
        self.nets[nid]["disabled"] = True
        if nid == self.current or (self.pending and self.pending[0] == nid):
            self._disconnect()
        return "OK\n"

    def c_SELECT_NETWORK(self, rest, addr):
        nid = self._nid(rest)
        if nid is None:
            return "FAIL\n"
        for other in self.order:
            self.nets[other]["disabled"] = other != nid
        self.temp_disabled.discard(nid)
        if self.current == nid and self.state == "COMPLETED":
            return "OK\n"
        self._disconnect()
        if self.behaviour(nid) in ON_AIR:
            self._start_join(nid)
        return "OK\n"

    def c_REMOVE_NETWORK(self, rest, addr):
        nid = self._nid(rest)
        if nid is None:
            return "FAIL\n"
        if nid == self.current or (self.pending and self.pending[0] == nid):
            self._disconnect()
        del self.nets[nid]
        self.order.remove(nid)
        self.temp_disabled.discard(nid)
        return "OK\n"

    def c_SAVE_CONFIG(self, rest, addr):
        if self.save_fail or not self.conf:
            return "FAIL\n"
        self.saves += 1
        tmp = self.conf + ".fake-save"
        with open(tmp, "w", encoding="utf-8", errors="surrogateescape") as f:
            f.write(self.conf_text())
        os.chmod(tmp, 0o644)
        os.replace(tmp, self.conf)
        return "OK\n"

    def c_SCAN(self, rest, addr):
        self.scans.append((("SCAN " + rest).strip(), self.state))
        if self.scan_busy:
            return "FAIL-BUSY\n"
        if rest == "" and self.state == "COMPLETED" and self.current is not None:
            best = self._best()
            if best is not None and best != self.current and \
                    self.nets[best]["priority"] > self.nets[self.current]["priority"]:
                self._disconnect()
                self._start_join(best)
        self._event("CTRL-EVENT-SCAN-RESULTS")
        return "OK\n"

    def c_SCAN_RESULTS(self, rest, addr):
        out = ["bssid / frequency / signal level / flags / ssid"]
        for i, (name, how) in enumerate(sorted(self.air.items())):
            if how in ON_AIR:
                out.append("02:00:00:00:01:%02x\t2437\t-%d\t[WPA2-PSK-CCMP][ESS]\t%s" % (i, 50 + i, name))
        return "\n".join(out) + "\n"

    def c_SIGNAL_POLL(self, rest, addr):
        return "RSSI=-50\nLINKSPEED=65\nNOISE=9999\nFREQUENCY=2437\n"

    def c_RECONNECT(self, rest, addr):
        return "OK\n"

    c_REASSOCIATE = c_RECONNECT
    c_DISCONNECT = c_RECONNECT

    # --- the socket -------------------------------------------------------------

    def start(self):
        try:
            os.unlink(self.path)
        except OSError:
            pass
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        self.sock.bind(self.path)
        self._write_link()
        self._thread = threading.Thread(target=self.serve, daemon=True)
        self._thread.start()
        return self

    def serve(self):
        while not self._stop:
            r, _w, _x = select.select([self.sock], [], [], 0.05)
            if r:
                try:
                    data, addr = self.sock.recvfrom(8192)
                except OSError:
                    continue
                reply = self.handle(data.decode("utf-8", "surrogateescape"), addr)
                if reply is not None and addr:
                    try:
                        self.sock.sendto(reply.encode("utf-8", "surrogateescape"), addr)
                    except OSError:
                        pass
            self.tick()

    def stop(self):
        self._stop = True
        if self._thread:
            self._thread.join(2)
        if self.sock:
            self.sock.close()
        try:
            os.unlink(self.path)
        except OSError:
            pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ctrl-dir", required=True)
    ap.add_argument("--state-dir", required=True)
    ap.add_argument("--conf", required=True)
    ap.add_argument("--air", action="append", default=[])
    ap.add_argument("--save-fail", action="store_true")
    ap.add_argument("--silent-on", default=None)
    a = ap.parse_args()
    fake = FakeWpa(a.ctrl_dir, a.state_dir, conf=a.conf)
    with open(a.conf, encoding="utf-8", errors="surrogateescape") as f:
        fake.load_conf(f.read())
    for item in a.air:
        name, _, how = item.rpartition("=")
        fake.air[name] = how
    fake.save_fail = a.save_fail
    fake.silent_on = a.silent_on
    fake.join_delay = 0.05
    fake.cmd_file = os.path.join(a.state_dir, "commands")
    # The first selection now, so that the state is final when this returns
    # control (the shell waits for the socket).
    with fake.lock:
        best = fake._best()
        if best is not None and fake.behaviour(best) in ("ok", "no_dhcp"):
            fake.connect_now(best)
        else:
            fake._write_link()
    with open(os.path.join(a.state_dir, "pid"), "w") as f:
        f.write("%d\n" % os.getpid())
    fake.start()
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
