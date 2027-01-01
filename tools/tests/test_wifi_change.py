#!/usr/bin/env python3
"""The settings page's change of Wi-Fi network, back end (device-amazon-biscuit
biscuit-netcfg.py, "Changing the Wi-Fi network"): which path a change takes,
every refusal, the live path with its way back, the restart path up to the
restart, the merge wifi.start asks for after a trial that worked, the
network list's scan in each wpa_state, and the records the page reads.

biscuit-netcfg.py is copied into a temporary directory with its paths and
time limits moved there (the copy is what the detached job runs, too), and
loaded with importlib. wpa_supplicant is fake_wpa_ctrl.py, serving its
control socket from a thread of this process; ip, biscuit-wlan-dhcp, udhcpc,
pkill and biscuit-setup.sh are small shell fakes; biscuit_system is a stand-in
module. Linux (or WSL) and python3 only; installs nothing, refuses to run as
root. Run from the repository root:

    python3 -I tools/tests/test_wifi_change.py -v
"""

import importlib.util
import json
import os
import pwd
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
NETCFG = REPO / "device" / "testing" / "device-amazon-biscuit" / "biscuit-netcfg.py"
sys.path.insert(0, str(HERE))
import fake_wpa_ctrl  # noqa: E402

ME = pwd.getpwuid(os.getuid()).pw_name

HOME_CONF = """ctrl_interface=/var/run/wpa_supplicant
update_config=1
country=US
network={
\tssid="HomeNet"
\tpsk="home-pass-1"
}
network={
\tssid="Spare"
\tpsk="spare-pass-1"
\tdisabled=1
}
"""

# Quotes, spaces, a backslash, a dollar sign and a hash.
ODD_PSK = 'a "q#uoted" pass\\word $HOME'

FAKES = {
    "ip": r"""#!/bin/sh
S=@S@
case "$*" in
*"addr show"*)
	[ -f "$S/addr" ] && echo "3: wlan0    inet $(cat "$S/addr")/24 brd 192.0.2.255 scope global wlan0"
	exit 0 ;;
*flush*)
	echo "ip $*" >> "$S/calls"
	[ -f "$S/addr_sticky" ] || rm -f "$S/addr"
	# Another client binding just after this flush (biscuit-wlan-dhcp's
	# listener restarting its client on the same CONNECTED), once.
	[ -f "$S/rebind" ] && mv -f "$S/rebind" "$S/addr" ;;
esac
exit 0
""",
    "biscuit-wlan-dhcp": r"""#!/bin/sh
S=@S@
echo "helper $*" >> "$S/calls"
[ -f "$S/helper_broken" ] && exit 5
case "$1" in
stop) rm -f "$S/addr" ;;
restart|start|start-bg)
	[ "$1" = restart ] && rm -f "$S/addr"
	# A server that answers only a later discover (dhcp_on_renew).
	[ -f "$S/dhcp_on_renew" ] && { echo "dhcp-done 0"; exit 0; }
	grep -q '^COMPLETED yes' "$S/link" 2>/dev/null && echo 192.0.2.7 > "$S/addr" ;;
renew)
	grep -q '^COMPLETED yes' "$S/link" 2>/dev/null && echo 192.0.2.9 > "$S/addr" ;;
esac
echo "dhcp-done 0"
""",
    "udhcpc": r"""#!/bin/sh
S=@S@
echo "udhcpc $*" >> "$S/calls"
grep -q '^COMPLETED yes' "$S/link" 2>/dev/null && echo 192.0.2.8 > "$S/addr"
exit 0
""",
    "pkill": r"""#!/bin/sh
echo "pkill $*" >> @S@/calls
exit 0
""",
    "biscuit-setup.sh": r"""#!/bin/sh
S=@S@
echo "setup $*" >> "$S/calls"
if [ -f "$S/reboot_refuse" ]; then
	printf '%s: a package job is still running\n' "$2" > @RN@
	exit 1
fi
exit 0
""",
}


def mode_of(path):
    return os.stat(path).st_mode & 0o777


class Base(unittest.TestCase):
    N = 0

    def setUp(self):
        Base.N += 1
        self.d = tempfile.mkdtemp(prefix="n5-", dir="/tmp")
        d = self.d
        for sub in ("ctrl", "client", "etc", "persist", "run", "bin", "state", "log", "pkg"):
            os.makedirs(os.path.join(d, sub))
        self.S = os.path.join(d, "state")
        self.conf = os.path.join(d, "etc", "wpa_supplicant.conf")
        self.prev = self.conf + ".prev"
        self.fix = os.path.join(d, "fix")
        self.trial = os.path.join(d, "persist", "wifi-trial")
        self.result = os.path.join(d, "persist", "wifi-trial.result")
        self.guard = os.path.join(d, "run", "wifi-trial.active")
        self.needed = os.path.join(d, "run", "wifi-restart-needed")
        self.trial_restart = os.path.join(d, "run", "wifi-trial.restart")
        self.antenna_trial = os.path.join(d, "run", "biscuit-antenna.trial")
        self.setup_lock = os.path.join(d, "run", "biscuit-setup.lock")
        self.reboot_flag = os.path.join(d, "pkg", "reboot-required")
        self.log = os.path.join(d, "log", "wifi-start.log")
        self.provisioned = os.path.join(d, "persist", "provisioned")
        with open(self.provisioned, "w") as f:
            f.write(ME + "\n")
        bin_ = os.path.join(d, "bin")
        for name, text in FAKES.items():
            p = os.path.join(bin_, name)
            with open(p, "w") as f:
                f.write(text.replace("@S@", self.S).replace("@RN@", self.needed))
            os.chmod(p, 0o755)
        self.setup_script = os.path.join(bin_, "biscuit-setup.sh")
        self._path = os.environ.get("PATH", "")
        os.environ["PATH"] = bin_ + ":" + self._path
        consts = {
            "WPA_CTRL_DIR": os.path.join(d, "ctrl"),
            "WPA_CLIENT_DIR": os.path.join(d, "client"),
            "WPA_CONF": self.conf,
            "WPA_CONF_PREV": self.prev,
            "PROVISIONED": self.provisioned,
            "PKG_RUNDIR": os.path.join(d, "pkg"),
            "DISCONNECT_FIX": self.fix,
            "WIFI_TRIAL": self.trial,
            "WIFI_TRIAL_GUARD": self.guard,
            "WIFI_TRIAL_RESULT": self.result,
            "WIFI_RESTART_NEEDED": self.needed,
            "WIFI_TRIAL_RESTART": self.trial_restart,
            "ANTENNA_TRIAL": self.antenna_trial,
            "SETUP_LOCK": self.setup_lock,
            "SETUP_SCRIPT": self.setup_script,
            "WLAN_DHCP": os.path.join(bin_, "biscuit-wlan-dhcp"),
            "WIFI_LOG": self.log,
            "WIFI_RUNDIR": os.path.join(d, "run", "biscuit-wifi"),
            "REBOOT_FLAG": self.reboot_flag,
            "JOIN_WAIT": 3,
            "ADDR_WAIT": 2,
            "BACK_WAIT": 5,
            "DHCP_CALL_WAIT": 10,
            "CTRL_TIMEOUT": 1.0,
        }
        text = NETCFG.read_text(encoding="utf-8")
        for name, value in consts.items():
            text, n = re.subn(r"(?m)^%s = .*$" % name, "%s = %r" % (name, value), text)
            self.assertEqual(n, 1, "constant %s not found once in biscuit-netcfg.py" % name)
        self.copy = os.path.join(d, "netcfg.py")
        with open(self.copy, "w", encoding="utf-8") as f:
            f.write(text)
        self.unsafe = None
        self.damaged = False
        self.system = types.SimpleNamespace(
            boot_unsafe=lambda: self.unsafe, boot_damaged=lambda: self.damaged,
            REBOOT_FLAG=self.reboot_flag)
        self._saved_system = sys.modules.get("biscuit_system")
        sys.modules["biscuit_system"] = self.system
        spec = importlib.util.spec_from_file_location("netcfg_t%d" % Base.N, self.copy)
        self.n = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.n)
        self.fake = fake_wpa_ctrl.FakeWpa(os.path.join(d, "ctrl"), self.S, conf=self.conf)
        self.procs = []

    def tearDown(self):
        rec = self.n._read_job()
        if rec and rec.get("pid"):
            try:
                os.kill(int(rec["pid"]), signal.SIGKILL)
            except OSError:
                pass
        for p in self.procs:
            try:
                p.kill()
                p.wait(2)
            except OSError:
                pass
        self.fake.stop()
        os.environ["PATH"] = self._path
        if self._saved_system is None:
            sys.modules.pop("biscuit_system", None)
        else:
            sys.modules["biscuit_system"] = self._saved_system
        shutil.rmtree(self.d, ignore_errors=True)

    # --- helpers ----------------------------------------------------------------

    def home(self, live=True, start=True, conf=HOME_CONF):
        """HomeNet joined with an address, Spare saved and disabled on disk,
        NewNet on the air."""
        with open(self.conf, "w") as f:
            f.write(conf)
        os.chmod(self.conf, 0o600)
        self.before = Path(self.conf).read_bytes()
        self.fake.load_conf(conf)
        self.fake.air.update({"HomeNet": "ok", "Spare": "ok", "NewNet": "ok"})
        self.fake.connect_now(self.fake.ids_named("HomeNet")[0])
        with open(os.path.join(self.S, "addr"), "w") as f:
            f.write("192.0.2.5\n")
        if live:
            with open(self.fix, "w") as f:
                f.write("Y\n")
        if start:
            self.fake.start()

    def set_const(self, **values):
        """Constants of the copy changed, for the detached job (which runs
        the copy) and for this process."""
        text = Path(self.copy).read_text(encoding="utf-8")
        for name, value in values.items():
            text, n = re.subn(r"(?m)^%s = .*$" % name, "%s = %r" % (name, value), text)
            self.assertEqual(n, 1, name)
            setattr(self.n, name, value)
        Path(self.copy).write_text(text, encoding="utf-8")

    def wait_job(self, timeout=40):
        # Done, and the lock let go: the job writes "done" a moment before it
        # exits, and until then a new change is refused as busy.
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            job = self.n.wifi_change_status()["job"]
            if job and job["state"] == "done" and not self.n._change_running():
                return job
            time.sleep(0.1)
        self.fail("the job did not finish: %r" % self.n._read_job())

    def changes_sent(self):
        """Commands that change something in wpa_supplicant."""
        reads = ("STATUS", "LIST_NETWORKS", "GET_NETWORK", "PING", "ATTACH",
                 "DETACH", "SCAN_RESULTS", "SIGNAL_POLL")
        return [c for c in self.fake.log if not c.startswith(reads)]

    def calls(self):
        try:
            return Path(self.S, "calls").read_text().splitlines()
        except OSError:
            return []

    def mem(self):
        """{name: (disabled, priority)} of the fake's networks, and the current name."""
        out = {}
        for i in self.fake.order:
            out.setdefault(self.fake.name(i).decode(), []).append(
                (self.fake.nets[i]["disabled"], self.fake.nets[i]["priority"]))
        cur = self.fake.name(self.fake.current).decode() if self.fake.current is not None else None
        return out, cur

    def assertUnchanged(self):
        self.assertEqual(Path(self.conf).read_bytes(), self.before)
        self.assertEqual(mode_of(self.conf), 0o600)
        self.assertFalse(os.path.exists(self.prev))
        self.assertFalse(os.path.exists(self.trial))

    def assertNoNamesLogged(self):
        try:
            text = Path(self.log).read_text()
        except OSError:
            return
        for name in ("HomeNet", "Spare", "NewNet", "OddNet"):
            self.assertNotIn(name, text)


# --- which path ---------------------------------------------------------------

class Path_(Base):
    def test_parameter_Y_is_live(self):
        with open(self.fix, "w") as f:
            f.write("Y\n")
        self.assertEqual(self.n.wifi_change_path(), {"path": "live", "why": "driver"})

    def test_parameter_N_is_restart(self):
        with open(self.fix, "w") as f:
            f.write("N\n")
        self.assertEqual(self.n.wifi_change_path()["path"], "restart")

    def test_parameter_absent_is_restart(self):
        self.assertEqual(self.n.wifi_change_path(), {"path": "restart", "why": "driver"})

    def test_switched_off(self):
        with open(self.fix, "w") as f:
            f.write("Y\n")
        self.n.WIFI_LIVE_SWITCH = False
        self.assertEqual(self.n.wifi_change_path(), {"path": "restart", "why": "switched_off"})

    def test_the_constant_ships_on(self):
        self.assertIs(self.n.WIFI_LIVE_SWITCH, True)


# --- refusals ---------------------------------------------------------------------

class Refusals(Base):
    def check(self, code, live=True, contains=None):
        r = self.n.wifi_change_join("NewNet", "new-pass-1", confirm=True)
        self.assertEqual((r["ok"], r["state"], r["code"]), (False, "refused", code), r)
        if contains:
            self.assertIn(contains, r["message"])
        self.assertEqual(self.changes_sent(), [])
        self.assertUnchanged()
        self.assertIsNone(self.n._read_job())
        # The same refusal for the other two actions and in the status.
        for r in (self.n.wifi_change_select(1, confirm=True),):
            self.assertEqual(r["code"], code)
        self.assertEqual(self.n.wifi_change_status()["refusal"]["code"], code)
        return r

    def test_no_wifi(self):
        self.home(start=False)
        r = self.n.wifi_change_join("NewNet", "new-pass-1")
        self.assertEqual((r["state"], r["code"]), ("refused", "no_wifi"))

    def test_busy(self):
        self.home()
        fd = self.n._try_lock()
        try:
            self.check("busy", contains="Another Wi-Fi change")
        finally:
            os.close(fd)

    def test_trial_running(self):
        self.home()
        p = subprocess.Popen(["sh", "-c", "sleep 30", "wifi.start"])
        self.procs.append(p)
        time.sleep(0.2)
        with open(self.guard, "w") as f:
            f.write("%d\n" % p.pid)
        self.check("trial")

    def test_guard_of_a_process_that_is_not_wifi_start(self):
        self.home()
        p = subprocess.Popen(["sh", "-c", "sleep 30"])
        self.procs.append(p)
        with open(self.guard, "w") as f:
            f.write("%d\n" % p.pid)
        self.assertIsNone(self.n.wifi_change_refusal("live"))

    def test_setup(self):
        self.home()
        os.mkdir(self.setup_lock)
        self.check("setup", contains="Set-up is running")

    def test_change_pending(self):
        self.home()
        shutil.copy(self.conf, self.prev)
        r = self.n.wifi_change_join("NewNet", "new-pass-1", confirm=True)
        self.assertEqual(r["code"], "change_pending")
        self.assertEqual(self.changes_sent(), [])

    def test_package_job(self):
        self.home()
        with open(os.path.join(self.d, "pkg", "status"), "w") as f:
            f.write("state=running\naction=add\n")
        self.check("package_job", contains="Wait for the running update")

    def test_boot_unsafe(self):
        self.home()
        self.unsafe = "boot partitions out of step"
        self.check("boot_unsafe", contains="Do not restart yet: boot partitions out of step")

    def test_boot_damaged(self):
        self.home()
        self.damaged = True
        self.check("boot_damaged", contains="boot partition may be damaged")

    def test_checks_unavailable(self):
        self.home()

        def boom():
            raise OSError("unreadable")
        self.system.boot_unsafe = boom
        self.check("checks")

    def test_restart_to_finish_pending(self):
        self.home()
        Path(self.reboot_flag).touch()
        self.check("restart_pending", contains="Restart to finish the update")

    def test_restart_needed(self):
        self.home()
        with open(self.needed, "w") as f:
            f.write("the network the Echo had did not come back\n")
        self.check("restart_needed", contains="did not come back")

    def test_no_owner_on_the_restart_path(self):
        self.home(live=False)
        with open(self.provisioned, "w") as f:
            f.write("no-such-account-n5\n")
        self.check("no_owner")

    def test_owner_not_needed_on_the_live_path(self):
        self.home()
        os.unlink(self.provisioned)
        self.assertIsNone(self.n.wifi_change_refusal("live"))

    def test_no_restart_script(self):
        self.home(live=False)
        os.chmod(self.setup_script, 0o644)
        self.check("no_restart")

    def test_antenna_trial(self):
        # biscuit-antenna try: no Wi-Fi change until keep, revert or its end.
        self.home()
        with open(self.antenna_trial, "w") as f:
            f.write("id=100.42\nchoice=b\nprevious=a\ndeadline=190\n")
        r = self.check("antenna", contains="Confirm or undo the antenna change first.")
        self.assertEqual(r["message"], self.n.REFUSALS["antenna"])

    def test_antenna_trial_on_the_restart_path(self):
        self.home(live=False)
        Path(self.antenna_trial).touch()
        self.check("antenna")

    def test_no_antenna_trial(self):
        self.home()
        self.assertIsNone(self.n.wifi_change_refusal("live"))
        Path(self.antenna_trial).touch()
        self.assertEqual(self.n.wifi_change_refusal("live")["code"], "antenna")
        # Kept or undone: the file goes, and so does the refusal.
        os.unlink(self.antenna_trial)
        self.assertIsNone(self.n.wifi_change_refusal("live"))

    def test_refused_before_the_question(self):
        # The restart path, unconfirmed, and set-up running: the refusal, not
        # the question.
        self.home(live=False)
        os.mkdir(self.setup_lock)
        r = self.n.wifi_change_join("NewNet", "new-pass-1")
        self.assertEqual(r["state"], "refused")

    def test_every_refusal_has_page_words(self):
        for code, text in self.n.REFUSALS.items():
            self.assertTrue(text and text[0].isupper(), code)


class Invalid(Base):
    def setUp(self):
        super().setUp()
        self.home()

    def test_inputs(self):
        for ssid, psk in (("", "new-pass-1"), ("NewNet", "short7!"), ("NewNet", "x" * 64),
                          ("New\nNet", "new-pass-1"), ("NewNet", "new\tpass-1"), ("N" * 33, None)):
            r = self.n.wifi_change_join(ssid, psk)
            self.assertEqual((r["ok"], r["state"], r["code"]), (False, "invalid", "invalid"), (ssid, psk))
        self.assertEqual(self.changes_sent(), [])

    def test_no_such_network(self):
        for fn in (self.n.wifi_change_select, self.n.wifi_change_forget):
            r = fn(99)
            self.assertEqual((r["state"], r["code"]), ("invalid", "no_network"))
            r = fn("x")
            self.assertEqual(r["state"], "invalid")

    def test_select_the_current_one(self):
        r = self.n.wifi_change_select(0)
        self.assertEqual((r["ok"], r["state"], r["code"]), (True, "done", "already"))
        self.assertEqual(self.changes_sent(), [])

    def test_forget_a_network_the_echo_is_not_on(self):
        r = self.n.wifi_change_forget(1)
        self.assertEqual((r["ok"], r["state"]), (True, "done"), r)
        self.assertEqual(self.changes_sent(), ["REMOVE_NETWORK 1", "SAVE_CONFIG"])
        self.assertEqual(Path(self.conf).read_text(), HOME_CONF.split("network={\n\tssid=\"Spare\"")[0])
        self.assertEqual(mode_of(self.conf), 0o600)

    def test_plain_forget_refused_while_setup_runs(self):
        os.mkdir(self.setup_lock)
        r = self.n.wifi_change_forget(1)
        self.assertEqual(r["code"], "setup")
        self.assertEqual(self.changes_sent(), [])

    def test_forget_the_only_network(self):
        self.fake.stop()
        self.fake = fake_wpa_ctrl.FakeWpa(os.path.join(self.d, "ctrl"), self.S, conf=self.conf)
        only = HOME_CONF.split("network={\n\tssid=\"Spare\"")[0]
        self.home(conf=only)
        r = self.n.wifi_change_forget(0, confirm=True)
        self.assertEqual((r["state"], r["code"]), ("invalid", "only_network"))
        self.assertEqual(self.changes_sent(), [])

    def test_old_wrappers(self):
        ok, msg = self.n.wifi_connect("", "x")
        self.assertFalse(ok)
        ok, msg = self.n.wifi_select(0)
        self.assertTrue(ok)
        self.assertIn("Already", msg)


# --- the live path -------------------------------------------------------------

EXPECT_JOINED = """ctrl_interface=/var/run/wpa_supplicant
update_config=1
country=US
network={
\tssid="HomeNet"
\tpsk="home-pass-1"
}
network={
\tssid="Spare"
\tpsk="spare-pass-1"
}
network={
\tssid="NewNet"
\tpsk="new-pass-1"
\tpriority=1
}
"""


class Live(Base):
    def setUp(self):
        super().setUp()
        self.home()

    def test_join_works(self):
        r = self.n.wifi_change_join("NewNet", "new-pass-1")
        self.assertEqual((r["ok"], r["state"], r["path"]), (True, "started", "live"), r)
        self.assertEqual((r["target"], r["current"]), ("NewNet", "HomeNet"))
        job = self.wait_job()
        self.assertEqual((job["outcome"], job["reason"], job["restart_needed"]), ("joined", "", False), job)
        self.assertEqual(job["message"], "Now on NewNet.")
        self.assertEqual(job["now_ssid"], "NewNet")
        self.assertEqual(job["address"], "192.0.2.7")
        self.assertEqual(Path(self.conf).read_text(), EXPECT_JOINED)
        self.assertEqual(mode_of(self.conf), 0o600)
        mem, cur = self.mem()
        self.assertEqual(cur, "NewNet")
        self.assertEqual(mem, {"HomeNet": [(False, 0)], "Spare": [(False, 0)], "NewNet": [(False, 1)]})
        sent = self.changes_sent()
        # Saved once, at the end; selected in memory before.
        self.assertEqual(sent.count("SAVE_CONFIG"), 1)
        self.assertEqual(sent[-1], "SAVE_CONFIG")
        self.assertLess(sent.index("SELECT_NETWORK 2"), sent.index("SAVE_CONFIG"))
        # An address obtained after the change: flushed once on NewNet, then
        # the helper's restart.
        calls = self.calls()
        self.assertEqual(calls[:2], ["ip -4 addr flush dev wlan0", "helper restart"])
        self.assertFalse(os.path.exists(self.needed))
        self.assertNoNamesLogged()
        self.assertIn("settings: Wi-Fi change (join, live path): joined", Path(self.log).read_text())

    def test_join_replaces_an_entry_of_the_same_name(self):
        self.fake.add("NewNet", "old-wrong-1")      # id 2, saved before
        r = self.n.wifi_change_join("NewNet", "new-pass-1")
        self.assertEqual(r["state"], "started")
        job = self.wait_job()
        self.assertEqual(job["outcome"], "joined")
        ids = self.fake.ids_named("NewNet")
        self.assertEqual(ids, [3])
        self.assertEqual(self.fake.field(3, "psk"), '"new-pass-1"')
        self.assertEqual(Path(self.conf).read_text(), EXPECT_JOINED)

    def way_back(self, reason, air=None, **fake):
        if air:
            self.fake.air["NewNet"] = air
        for k, v in fake.items():
            setattr(self.fake, k, v)
        r = self.n.wifi_change_join("NewNet", "new-pass-1")
        self.assertEqual(r["state"], "started")
        job = self.wait_job()
        self.assertEqual((job["outcome"], job["reason"], job["restart_needed"]), ("failed", reason, False), job)
        self.assertIn("Back on HomeNet", job["message"])
        self.assertUnchanged()
        mem, cur = self.mem()
        self.assertEqual(cur, "HomeNet")
        # The new entry is gone; Spare is as it was in memory (disabled, as on disk).
        self.assertEqual(mem, {"HomeNet": [(False, 0)], "Spare": [(True, 0)]})
        self.assertNotIn("SAVE_CONFIG", self.changes_sent())
        self.assertEqual(job["address"], "192.0.2.7")
        self.assertFalse(os.path.exists(self.needed))
        self.assertNoNamesLogged()
        return job

    def test_wrong_key(self):
        job = self.way_back("wrong_key", air="wrong_key")
        self.assertIn("password was not accepted", job["message"])

    def test_not_found(self):
        self.way_back("not_found", air="absent")

    def test_no_lease(self):
        self.way_back("no_address", air="no_dhcp")

    def test_join_never_completes(self):
        self.way_back("no_join", air="never")

    def test_address_that_cannot_be_flushed(self):
        Path(self.S, "addr_sticky").touch()
        r = self.n.wifi_change_join("NewNet", "new-pass-1")
        self.assertEqual(r["state"], "started")
        job = self.wait_job()
        # The old address is never taken for a new one; the way back cannot
        # prove one either.
        self.assertEqual((job["outcome"], job["reason"]), ("restart_needed", "flush"))
        self.assertUnchanged()

    def test_socket_stops_answering_after_the_select(self):
        self.fake.silent_on = "SELECT_NETWORK"
        self.n.wifi_change_join("NewNet", "new-pass-1")
        job = self.wait_job()
        self.assertEqual((job["outcome"], job["reason"], job["restart_needed"]),
                         ("restart_needed", "no_answer", True))
        self.assertIn("stopped answering", Path(self.needed).read_text())
        self.assertIn("Restart the Echo", job["message"])
        self.assertUnchanged()
        st = self.n.wifi_change_status()
        self.assertEqual(st["restart_needed"].split(";")[0],
                         "Wi-Fi stopped answering during a network change from the settings page")
        self.assertEqual(st["refusal"]["code"], "restart_needed")
        # Wi-Fi answers again; a plain Forget would save what memory holds.
        self.fake.silent_on = None
        self.fake.silent = False
        r = self.n.wifi_change_forget(1)
        self.assertEqual((r["state"], r["code"]), ("refused", "restart_needed"), r)
        self.assertNotIn("REMOVE_NETWORK 1", self.fake.log)
        self.assertNotIn("SAVE_CONFIG", self.fake.log)
        self.assertUnchanged()

    def test_socket_stops_answering_before_any_change(self):
        self.fake.silent_on = "ADD_NETWORK"
        self.n.wifi_change_join("NewNet", "new-pass-1")
        job = self.wait_job()
        self.assertEqual((job["outcome"], job["reason"], job["restart_needed"]),
                         ("failed", "no_answer", False))
        self.assertFalse(os.path.exists(self.needed))
        self.assertUnchanged()

    def test_way_back_fails(self):
        # HomeNet is gone from the air as soon as the Echo leaves it.
        self.fake.air["HomeNet"] = "absent"
        self.fake.air["NewNet"] = "wrong_key"
        self.n.wifi_change_join("NewNet", "new-pass-1")
        job = self.wait_job()
        self.assertEqual((job["outcome"], job["reason"], job["restart_needed"]),
                         ("restart_needed", "wrong_key", True))
        self.assertIn("did not come back", job["message"])
        self.assertTrue(os.path.exists(self.needed))
        self.assertUnchanged()
        mem, _cur = self.mem()
        self.assertEqual(mem, {"HomeNet": [(False, 0)], "Spare": [(True, 0)]})

    def test_helper_broken_falls_back_to_udhcpc(self):
        Path(self.S, "helper_broken").touch()
        self.n.wifi_change_join("NewNet", "new-pass-1")
        job = self.wait_job()
        self.assertEqual(job["outcome"], "joined")
        self.assertEqual(job["address"], "192.0.2.8")
        self.assertIn("udhcpc -i wlan0 -b -q -t 4 -T 3", self.calls())

    def test_save_config_fails(self):
        self.fake.save_fail = True
        self.n.wifi_change_join("NewNet", "new-pass-1")
        job = self.wait_job()
        self.assertEqual((job["outcome"], job["reason"]), ("unsaved", "save"))
        self.assertIn("could not be saved", job["message"])
        self.assertEqual(Path(self.conf).read_bytes(), self.before)
        self.assertEqual(mode_of(self.conf), 0o600)

    def test_connect_on_a_saved_network(self):
        r = self.n.wifi_change_select(1)
        self.assertEqual((r["state"], r["path"], r["target"]), ("started", "live", "Spare"))
        job = self.wait_job()
        self.assertEqual(job["outcome"], "joined", job)
        mem, cur = self.mem()
        self.assertEqual(cur, "Spare")
        self.assertEqual(mem, {"HomeNet": [(False, 0)], "Spare": [(False, 1)]})
        self.assertEqual(Path(self.conf).read_text(), """ctrl_interface=/var/run/wpa_supplicant
update_config=1
country=US
network={
\tssid="HomeNet"
\tpsk="home-pass-1"
}
network={
\tssid="Spare"
\tpsk="spare-pass-1"
\tpriority=1
}
""")
        self.assertEqual(mode_of(self.conf), 0o600)

    def test_connect_on_a_saved_network_that_fails(self):
        self.fake.air["Spare"] = "wrong_key"
        self.n.wifi_change_select(1)
        job = self.wait_job()
        self.assertEqual((job["outcome"], job["reason"]), ("failed", "wrong_key"))
        self.assertUnchanged()
        mem, cur = self.mem()
        self.assertEqual((cur, mem), ("HomeNet", {"HomeNet": [(False, 0)], "Spare": [(True, 0)]}))

    def test_forget_the_current_network(self):
        r = self.n.wifi_change_forget(0)
        self.assertEqual((r["state"], r["path"]), ("started", "live"), r)
        job = self.wait_job()
        self.assertEqual((job["outcome"], job["now_ssid"]), ("joined", "Spare"), job)
        self.assertEqual(job["message"], "Forgot HomeNet; now on Spare.")
        self.assertEqual(Path(self.conf).read_text(), """ctrl_interface=/var/run/wpa_supplicant
update_config=1
country=US
network={
\tssid="Spare"
\tpsk="spare-pass-1"
}
""")
        self.assertEqual(mode_of(self.conf), 0o600)

    def test_forget_the_current_network_with_no_other_on_the_air(self):
        self.fake.air["Spare"] = "absent"
        self.n.wifi_change_forget(0)
        job = self.wait_job()
        self.assertEqual(job["outcome"], "failed")
        self.assertIn("HomeNet was kept", job["message"])
        self.assertUnchanged()
        mem, cur = self.mem()
        self.assertEqual((cur, mem), ("HomeNet", {"HomeNet": [(False, 0)], "Spare": [(True, 0)]}))

    def test_odd_passphrase(self):
        self.fake.air["OddNet"] = "ok"
        r = self.n.wifi_change_join("OddNet", ODD_PSK)
        self.assertEqual(r["state"], "started")
        job = self.wait_job()
        self.assertEqual(job["outcome"], "joined")
        sets = [c for c in self.fake.log if c.startswith("SET_NETWORK 2 psk ")]
        self.assertEqual(sets, ['SET_NETWORK 2 psk "%s"' % ODD_PSK])
        self.assertEqual(fake_wpa_ctrl.parse_string(self.fake.field(2, "psk")), ODD_PSK.encode())
        self.assertIn('\tpsk="%s"\n' % ODD_PSK, Path(self.conf).read_text())
        # And read back from the file as wpa_supplicant reads it.
        _head, nets = self.n._parse_conf(Path(self.conf).read_text())
        odd = [n for n in nets if n["name"] == b"OddNet"][0]
        self.assertIn(("psk", '"%s"' % ODD_PSK), odd["fields"])

    def test_started_twice(self):
        self.fake.join_delay = 1.5
        r1 = self.n.wifi_change_join("NewNet", "new-pass-1")
        r2 = self.n.wifi_change_join("NewNet", "new-pass-1")
        r3 = self.n.wifi_change_select(1)
        self.assertEqual(r1["state"], "started")
        self.assertEqual((r2["state"], r2["code"]), ("refused", "busy"))
        self.assertEqual((r3["state"], r3["code"]), ("refused", "busy"))
        job = self.wait_job()
        self.assertEqual(job["outcome"], "joined")
        self.assertEqual([c for c in self.fake.log if c == "ADD_NETWORK"], ["ADD_NETWORK"])
        # Once it is done, another may start.
        r4 = self.n.wifi_change_select(0)
        self.assertEqual(r4["state"], "started")
        self.assertEqual(self.wait_job()["outcome"], "joined")

    def test_started_twice_at_the_same_moment(self):
        self.fake.join_delay = 1.5
        out = []
        go = threading.Event()

        def one():
            go.wait()
            out.append(self.n.wifi_change_join("NewNet", "new-pass-1"))
        ts = [threading.Thread(target=one) for _ in range(4)]
        for t in ts:
            t.start()
        go.set()
        for t in ts:
            t.join(20)
        states = sorted(r["state"] for r in out)
        self.assertEqual(states, ["refused", "refused", "refused", "started"], out)
        self.wait_job()
        self.assertEqual(self.fake.log.count("ADD_NETWORK"), 1)

    def test_scan_while_a_change_runs(self):
        self.fake.join_delay = 1.5
        self.n.wifi_change_join("NewNet", "new-pass-1")
        found = self.n.wifi_scan(with_status=True)
        self.assertEqual(found["scan"]["state"], "busy")
        self.assertEqual(self.fake.scans, [])
        self.wait_job()

    def test_outlives_the_request_and_the_server(self):
        # Long enough for the checks below to see the job running (the join
        # may take up to JOIN_WAIT, 3 s here).
        self.fake.join_delay = 2.0
        code = (
            "import importlib.util, json, sys, types\n"
            "sys.modules['biscuit_system'] = types.SimpleNamespace(boot_unsafe=lambda: None, "
            "boot_damaged=lambda: False, REBOOT_FLAG=%r)\n"
            "spec = importlib.util.spec_from_file_location('nc', %r)\n"
            "m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)\n"
            "print(json.dumps(m.wifi_change_join('NewNet', 'new-pass-1')), flush=True)\n"
            "import time; time.sleep(30)\n" % (self.reboot_flag, self.copy))
        server = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE,
                                  start_new_session=True)
        self.procs.append(server)
        answer = json.loads(server.stdout.readline())
        self.assertEqual(answer["state"], "started")
        # The server and everything in its session go, as a stop of the
        # settings service would end them.
        os.killpg(server.pid, signal.SIGKILL)
        server.wait(5)
        # The job is in a session of its own, and still running.
        end = time.monotonic() + 5
        while not (self.n._read_job() or {}).get("pid") and time.monotonic() < end:
            time.sleep(0.05)
        pid = int(self.n._read_job()["pid"])
        self.assertEqual(os.getsid(pid), pid)
        self.assertNotEqual(os.getsid(pid), server.pid)
        self.assertEqual(self.n._read_job()["state"], "running")
        job = self.wait_job()
        self.assertEqual(job["outcome"], "joined")

    def test_interrupted_job(self):
        self.n._write_job({"id": "x", "action": "join", "path": "live", "state": "running",
                           "pid": 1, "started": time.monotonic(), "ssid": "NewNet",
                           "previous_ssid": "HomeNet"})
        job = self.n.wifi_change_status()["job"]
        self.assertEqual((job["state"], job["outcome"]), ("done", "interrupted"))
        self.assertIn("Restart the Echo", job["message"])
        self.assertEqual(self.n.wifi_change_status()["refusal"]["code"], "restart_needed")
        self.n.wifi_change_dismiss()
        self.assertIsNone(self.n._read_job())
        # The refusal stays once the record is gone.
        self.assertIn("stopped before it finished", Path(self.needed).read_text())
        self.assertEqual(self.n.wifi_change_status()["refusal"]["code"], "restart_needed")


# --- the restart path ----------------------------------------------------------

class Restart(Base):
    def setUp(self):
        super().setUp()
        self.home(live=False)

    def test_question_first_and_nothing_sent(self):
        r = self.n.wifi_change_join("NewNet", "new-pass-1")
        self.assertEqual((r["ok"], r["state"], r["path"], r["code"]), (False, "confirm", "restart", "confirm"))
        self.assertIn("needs a restart", r["message"])
        self.assertIn("tries NewNet on its own", r["message"])
        self.assertIn("back on HomeNet", r["message"])
        self.assertEqual(self.changes_sent(), [])
        self.assertUnchanged()
        self.assertFalse(os.path.exists(self.result))
        self.assertEqual(self.calls(), [])
        # The old function the page calls today gets the question as an error.
        ok, msg = self.n.wifi_connect("NewNet", "new-pass-1")
        self.assertFalse(ok)
        self.assertIn("needs a restart", msg)

    def test_switched_off_takes_the_restart_path(self):
        with open(self.fix, "w") as f:
            f.write("Y\n")
        self.n.WIFI_LIVE_SWITCH = False
        r = self.n.wifi_change_join("NewNet", "new-pass-1")
        self.assertEqual((r["state"], r["path"]), ("confirm", "restart"))

    def confirmed(self, fn, *args):
        r = fn(*args, confirm=True)
        self.assertEqual((r["ok"], r["state"], r["path"]), (True, "started", "restart"), r)
        job = self.wait_job()
        self.assertEqual(self.changes_sent(), [])
        return job

    def assertTrial(self, trial_text, action):
        self.assertEqual(Path(self.prev).read_bytes(), self.before)
        self.assertEqual(mode_of(self.prev), 0o600)
        self.assertEqual(Path(self.conf).read_text(), trial_text)
        self.assertEqual(mode_of(self.conf), 0o600)
        self.assertEqual(Path(self.trial).read_text(), "page\naction=%s\n" % action)
        self.assertEqual(Path(self.result).read_text(),
                         "origin=page\naction=%s\nresult=pending\nreason=\n" % action)
        self.assertEqual(self.calls(), ["setup reboot-checked a Wi-Fi network change from the settings page"])
        for p in (self.prev, self.conf, self.trial, self.result):
            self.assertFalse(os.path.exists(p + ".tmp"))
        self.assertNoNamesLogged()

    def test_join_confirmed(self):
        job = self.confirmed(self.n.wifi_change_join, "NewNet", "new-pass-1")
        self.assertEqual((job["outcome"], job["message"]), ("restarting", "Restarting to try NewNet."))
        self.assertTrial("""ctrl_interface=/var/run/wpa_supplicant
update_config=1
country=US
network={
\tssid="NewNet"
\tpsk="new-pass-1"
}
""", "join")
        self.assertEqual(self.n.wifi_trial_result()["result"], "pending")

    def test_hidden_open_network(self):
        self.confirmed(self.n.wifi_change_join, "NewNet", None, True)
        self.assertIn('network={\n\tssid="NewNet"\n\tscan_ssid=1\n\tkey_mgmt=NONE\n}\n',
                      Path(self.conf).read_text())

    def test_odd_passphrase(self):
        self.confirmed(self.n.wifi_change_join, "NewNet", ODD_PSK)
        self.assertIn('\tpsk="%s"\n' % ODD_PSK, Path(self.conf).read_text())

    def test_select_confirmed(self):
        job = self.confirmed(self.n.wifi_change_select, 1)
        self.assertEqual(job["outcome"], "restarting")
        self.assertTrial("""ctrl_interface=/var/run/wpa_supplicant
update_config=1
country=US
network={
\tssid="Spare"
\tpsk="spare-pass-1"
}
""", "select")

    def test_forget_confirmed(self):
        job = self.confirmed(self.n.wifi_change_forget, 0)
        self.assertEqual(job["message"], "Restarting without HomeNet.")
        self.assertTrial("""ctrl_interface=/var/run/wpa_supplicant
update_config=1
country=US
network={
\tssid="Spare"
\tpsk="spare-pass-1"
}
""", "forget")

    def test_restart_refused_undoes_everything(self):
        Path(self.S, "reboot_refuse").touch()
        job = self.confirmed(self.n.wifi_change_join, "NewNet", "new-pass-1")
        self.assertEqual((job["outcome"], job["reason"]), ("refused", "restart"))
        self.assertEqual(job["restart_why"], "a package job is still running")
        self.assertIn("cannot restart now (a package job is still running)", job["message"])
        self.assertUnchanged()
        self.assertFalse(os.path.exists(self.result))
        self.assertFalse(os.path.exists(self.needed))
        self.assertEqual(self.changes_sent(), [])

    def test_restart_needed_of_another_cause_is_kept(self):
        # Written by something else while the job ran: not this change's.
        Path(self.S, "reboot_refuse").touch()
        with open(self.setup_script, "a") as f:
            f.write("")
        with open(self.setup_script) as f:
            text = f.read()
        with open(self.setup_script, "w") as f:
            f.write(text.replace("printf '%s: a package job is still running\\n' \"$2\"",
                                 "printf 'setup could not switch\\n'"))
        job = self.confirmed(self.n.wifi_change_join, "NewNet", "new-pass-1")
        self.assertEqual(job["outcome"], "refused")
        self.assertEqual(Path(self.needed).read_text(), "setup could not switch\n")
        self.assertUnchanged()

    def test_store_fails(self):
        os.chmod(os.path.join(self.d, "persist"), 0o500)
        try:
            job = self.confirmed(self.n.wifi_change_join, "NewNet", "new-pass-1")
        finally:
            os.chmod(os.path.join(self.d, "persist"), 0o700)
        self.assertEqual((job["outcome"], job["reason"]), ("failed", "store"))
        self.assertUnchanged()
        self.assertEqual(self.calls(), [])


# --- the merge after a trial that worked (wifi.start) ------------------------

KEPT = """ctrl_interface=/var/run/wpa_supplicant
update_config=1
country=US
network={
\tssid="HomeNet"
\tpsk="home-pass-1"
\tpriority=3
}
network={
\tssid="Spare"
\tpsk="%s"
\tdisabled=1
}
network={
\tssid="NewNet"
\tpsk="old-wrong-1"
}
""" % ODD_PSK

TRIED = """ctrl_interface=/var/run/wpa_supplicant
update_config=1
country=US
network={
\tssid="NewNet"
\tpsk="new-pass-1"
}
"""


class Merge(Base):
    def setUp(self):
        super().setUp()
        with open(self.conf, "w") as f:
            f.write(TRIED)
        os.chmod(self.conf, 0o600)
        with open(self.prev, "w") as f:
            f.write(KEPT)
        os.chmod(self.prev, 0o600)
        self.fake.load_conf(TRIED)
        self.fake.air.update({"HomeNet": "ok", "Spare": "ok", "NewNet": "ok"})
        self.fake.connect_now(0)

    def test_join(self):
        self.fake.start()
        self.assertEqual(self.n._trial_merge("join"), (0, "added 2"))
        self.assertFalse(os.path.exists(self.prev))
        self.assertEqual(mode_of(self.conf), 0o600)
        self.assertEqual(Path(self.conf).read_text(), """ctrl_interface=/var/run/wpa_supplicant
update_config=1
country=US
network={
\tssid="NewNet"
\tpsk="new-pass-1"
\tpriority=4
}
network={
\tssid="HomeNet"
\tpsk="home-pass-1"
\tpriority=3
}
network={
\tssid="Spare"
\tpsk="%s"
}
""" % ODD_PSK)
        mem, cur = self.mem()
        self.assertEqual(cur, "NewNet")
        self.assertEqual(mem, {"NewNet": [(False, 4)], "HomeNet": [(False, 3)], "Spare": [(False, 0)]})
        # Nothing that leaves the link: no select, no disable, no scan.
        for c in self.changes_sent():
            self.assertFalse(c.startswith(("SELECT_NETWORK", "DISABLE_NETWORK", "SCAN",
                                           "REMOVE_NETWORK", "REASSOCIATE", "RECONNECT")), c)
        self.assertEqual(self.changes_sent()[-1], "SAVE_CONFIG")

    def test_select(self):
        self.fake.start()
        self.assertEqual(self.n._trial_merge("select"), (0, "added 2"))
        self.assertEqual(self.fake.ids_named("NewNet"), [0])

    def test_forget_adds_nothing(self):
        self.fake.start()
        self.assertEqual(self.n._trial_merge("forget"), (0, "added 0"))
        self.assertEqual(Path(self.conf).read_text(), TRIED)
        self.assertFalse(os.path.exists(self.prev))

    def test_save_config_fails(self):
        self.fake.save_fail = True
        self.fake.start()
        self.assertEqual(self.n._trial_merge("join"), (1, "save"))
        self.assertEqual(Path(self.prev).read_text(), KEPT)
        self.assertEqual(Path(self.conf).read_text(), TRIED)

    def test_no_answer(self):
        self.fake.silent_on = "ADD_NETWORK"
        self.fake.start()
        rc, why = self.n._trial_merge("join")
        self.assertEqual(rc, 1)
        self.assertIn(why, ("no_answer", "add"))
        self.assertTrue(os.path.exists(self.prev))

    def test_not_connected(self):
        self.fake.current = None
        self.fake.state = "SCANNING"
        self.fake.frozen = True
        self.fake.start()
        self.assertEqual(self.n._trial_merge("join"), (1, "not_connected"))
        self.assertTrue(os.path.exists(self.prev))

    def test_as_a_program(self):
        self.fake.start()
        p = subprocess.run([sys.executable, "-I", self.copy, "wifi-trial-merge", "join"],
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(p.stdout.splitlines()[-1], "merge-done 0")
        for name in ("HomeNet", "Spare", "NewNet"):
            self.assertNotIn(name, p.stdout + p.stderr)
        p = subprocess.run([sys.executable, "-I", self.copy, "wifi-trial-merge", "join"],
                           capture_output=True, text=True, timeout=30)
        self.assertEqual((p.returncode, p.stdout.splitlines()[-1]), (1, "merge-done 1 kept"))
        p = subprocess.run([sys.executable, "-I", self.copy, "wifi-trial-merge", "bogus"],
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, 2)


# --- the network list's scan ----------------------------------------------------

class Scan(Base):
    def setUp(self):
        super().setUp()
        self.home()

    def test_each_state(self):
        expect = {"DISCONNECTED": "SCAN", "INACTIVE": "SCAN", "SCANNING": "SCAN",
                  "AUTHENTICATING": "SCAN TYPE=ONLY", "ASSOCIATING": "SCAN TYPE=ONLY",
                  "ASSOCIATED": "SCAN TYPE=ONLY", "4WAY_HANDSHAKE": "SCAN TYPE=ONLY",
                  "GROUP_HANDSHAKE": "SCAN TYPE=ONLY", "COMPLETED": "SCAN TYPE=ONLY",
                  "INTERFACE_DISABLED": "SCAN TYPE=ONLY"}
        self.fake.frozen = True
        for state, request in expect.items():
            with self.fake.lock:
                self.fake.state = state
            del self.fake.scans[:]
            t0 = time.monotonic()
            found = self.n.wifi_scan(with_status=True)
            self.assertEqual(self.fake.scans, [(request, state)], state)
            self.assertEqual(found["scan"]["request"], request)
            # The wait ends, on the results event.
            self.assertEqual(found["scan"]["state"], "complete", state)
            self.assertLess(time.monotonic() - t0, 5)
            self.assertIn("NewNet", [n["ssid"] for n in found["networks"]])

    def test_no_switch_to_a_higher_priority_network(self):
        # Spare, saved, enabled and of higher priority, comes into range while
        # the Echo is on HomeNet: the list's scan must not move it.
        sid = self.fake.ids_named("Spare")[0]
        with self.fake.lock:
            self.fake.nets[sid]["disabled"] = False
            self.fake.nets[sid]["priority"] = 5
        for _ in range(2):
            self.n.wifi_scan(with_status=True)
        time.sleep(0.5)
        self.assertEqual(self.mem()[1], "HomeNet")
        self.assertEqual(self.fake.state, "COMPLETED")
        # (The fake does switch on a plain SCAN, as 2.11 does.)
        with self.n.WpaCtrl() as c:
            c.cmd("SCAN")
        end = time.monotonic() + 5
        while self.mem()[1] != "Spare" and time.monotonic() < end:
            time.sleep(0.05)
        self.assertEqual(self.mem()[1], "Spare")

    def test_busy_reply_still_waits(self):
        self.fake.scan_busy = True
        found = self.n.wifi_scan(with_status=True)
        self.assertIn(found["scan"]["state"], ("timeout", "complete"))


# --- what the page reads ----------------------------------------------------------

class Records(Base):
    def setUp(self):
        super().setUp()
        self.home()

    def write(self, result, reason="", action="join"):
        with open(self.result, "w") as f:
            f.write("origin=page\naction=%s\nresult=%s\nreason=%s\n" % (action, result, reason))

    def test_trial_results(self):
        self.assertIsNone(self.n.wifi_trial_result())
        self.write("joined")
        self.assertEqual(self.n.wifi_trial_result(),
                         {"action": "join", "result": "joined", "reason": "", "message": "Now on HomeNet.",
                          "restarting": False})
        self.write("failed", "no_address")
        t = self.n.wifi_trial_result()
        self.assertEqual(t["message"], "The change did not work (the network gave no address); back on HomeNet.")
        self.write("unsaved", "merge")
        self.assertIn("could not be put back", self.n.wifi_trial_result()["message"])
        self.write("pending")
        self.assertEqual(self.n.wifi_trial_result()["message"], "The change is being tried.")
        self.n.wifi_change_dismiss()
        self.assertTrue(os.path.exists(self.result))     # pending stays
        self.write("failed", "interrupted")
        self.n.wifi_change_dismiss()
        self.assertFalse(os.path.exists(self.result))

    def test_a_setup_marker_record_is_not_the_pages(self):
        with open(self.result, "w") as f:
            f.write("origin=setup\nresult=joined\n")
        self.assertIsNone(self.n.wifi_trial_result())

    def test_status_shape(self):
        st = self.n.wifi_change_status()
        self.assertEqual(set(st), {"path", "refusal", "job", "trial", "restart_needed"})
        self.assertEqual(st["path"]["path"], "live")
        self.assertIsNone(st["refusal"])
        self.assertIsNone(st["job"])
        self.n.wifi_change_join("NewNet", "new-pass-1")
        job = self.wait_job()
        self.assertEqual(set(job), {"id", "action", "path", "state", "step", "outcome", "reason",
                                    "restart_needed", "restart_why", "message", "ssid",
                                    "previous_ssid", "now_ssid", "address", "waiting"})
        self.assertIs(job["waiting"], False)
        self.n.wifi_change_dismiss()
        self.assertIsNone(self.n.wifi_change_status()["job"])

    def test_quote(self):
        self.assertEqual(self.n._wpa_quote(ODD_PSK), '"' + ODD_PSK + '"')
        self.assertEqual(self.n._ssid_value("Café"), "Café".encode().hex())
        self.assertEqual(self.n._ssid_bytes('"a"b"'), b'a"b')
        self.assertEqual(self.n._ssid_bytes("436166c3a9"), "Café".encode())
        self.assertEqual(self.n._conf_value_line('\tpsk="a"#b" # comment  '), ("psk", '"a"#b"'))
        self.assertEqual(self.n._conf_value_line("\tpriority=3 # x"), ("priority", "3"))


# --- review fixes: refusals of a plain Forget, the way back, the address -------

THREE_CONF = HOME_CONF + """network={
\tssid="Third"
\tpsk="third-pass-1"
}
"""


class PlainRefusals(Base):
    """Forget of a network the Echo is not on: every refusal that keeps its
    save from writing the wrong thing, with nothing sent and the file as it
    was."""

    def setUp(self):
        super().setUp()
        self.home(conf=THREE_CONF)
        self.fake.air["Third"] = "ok"

    def refused(self, code, contains=None):
        r = self.n.wifi_change_forget(2)
        self.assertEqual((r["ok"], r["state"], r["code"]), (False, "refused", code), r)
        if contains:
            self.assertIn(contains, r["message"])
        self.assertEqual(self.changes_sent(), [])
        self.assertEqual(Path(self.conf).read_bytes(), self.before)
        return r

    def test_change_pending(self):
        # A page trial ended "unsaved": the kept file stays for the next start.
        shutil.copy(self.conf, self.prev)
        self.refused("change_pending")
        self.assertEqual(Path(self.prev).read_bytes(), self.before)

    def test_trial(self):
        p = subprocess.Popen(["sh", "-c", "sleep 30", "wifi.start"])
        self.procs.append(p)
        time.sleep(0.2)
        with open(self.guard, "w") as f:
            f.write("%d\n" % p.pid)
        self.refused("trial")

    def test_busy(self):
        fd = self.n._try_lock()
        try:
            self.refused("busy")
        finally:
            os.close(fd)

    def test_restart_needed(self):
        with open(self.needed, "w") as f:
            f.write("the network the Echo had did not come back\n")
        self.refused("restart_needed", "did not come back")

    def test_cut_off_job(self):
        self.n._write_job({"id": "x", "action": "join", "path": "live", "state": "running",
                           "step": "join", "pid": 1, "started": time.monotonic(),
                           "ssid": "NewNet", "previous_ssid": "HomeNet"})
        self.refused("restart_needed", "stopped before it finished")

    def test_failed_trial_restarting(self):
        Path(self.trial_restart).touch()
        r = self.refused("trial", "about to restart once more")
        self.assertEqual(r["message"], self.n.REFUSALS["trial_restart"])

    def test_antenna_trial(self):
        Path(self.antenna_trial).touch()
        self.refused("antenna", "Confirm or undo the antenna change first.")


class LiveReview(Base):
    def test_way_back_keeps_the_others_enabled(self):
        # Third is saved and enabled before the change; Spare is disabled on
        # disk. After a way back Third is enabled again in memory, so a
        # following plain Forget saves it enabled.
        self.home(conf=THREE_CONF)
        self.fake.air["Third"] = "ok"
        self.fake.air["NewNet"] = "wrong_key"
        self.n.wifi_change_join("NewNet", "new-pass-1")
        job = self.wait_job()
        self.assertEqual((job["outcome"], job["reason"]), ("failed", "wrong_key"), job)
        mem, cur = self.mem()
        self.assertEqual(cur, "HomeNet")
        self.assertEqual(mem, {"HomeNet": [(False, 0)], "Spare": [(True, 0)], "Third": [(False, 0)]})
        self.assertEqual(Path(self.conf).read_bytes(), self.before)
        r = self.n.wifi_change_forget(1)
        self.assertEqual((r["ok"], r["state"]), (True, "done"), r)
        text = Path(self.conf).read_text()
        self.assertNotIn("Spare", text)
        self.assertIn('network={\n\tssid="Third"\n\tpsk="third-pass-1"\n}\n', text)
        self.assertIn('network={\n\tssid="HomeNet"\n\tpsk="home-pass-1"\n}\n', text)
        self.assertNotIn("disabled", text)

    def test_job_killed_after_the_select(self):
        # The job dies after SELECT_NETWORK (killed): memory holds the others
        # disabled. A plain Forget is refused until a restart, also after
        # the page dismissed the outcome; nothing is saved.
        self.home(conf=THREE_CONF)
        self.fake.air["Third"] = "ok"
        self.fake.join_delay = 60
        self.n.wifi_change_join("NewNet", "new-pass-1")
        end = time.monotonic() + 10
        while time.monotonic() < end and not (
                (self.n._read_job() or {}).get("pid") and
                any(c.startswith("SELECT_NETWORK") for c in self.fake.log)):
            time.sleep(0.05)
        os.kill(int(self.n._read_job()["pid"]), signal.SIGKILL)
        end = time.monotonic() + 5
        while self.n._change_running() and time.monotonic() < end:
            time.sleep(0.05)
        st = self.n.wifi_change_status()
        self.assertEqual((st["job"]["outcome"], st["refusal"]["code"]), ("interrupted", "restart_needed"))
        mem, _cur = self.mem()
        self.assertTrue(mem["HomeNet"][0][0] and mem["Third"][0][0], mem)   # disabled in memory
        for r in (self.n.wifi_change_forget(2), self.n.wifi_change_forget(1),
                  self.n.wifi_change_join("NewNet", "new-pass-1"), self.n.wifi_change_select(0)):
            self.assertEqual((r["state"], r["code"]), ("refused", "restart_needed"), r)
        self.n.wifi_change_dismiss()
        self.assertIsNone(self.n._read_job())
        r = self.n.wifi_change_forget(2)
        self.assertEqual((r["state"], r["code"]), ("refused", "restart_needed"), r)
        self.assertNotIn("SAVE_CONFIG", self.fake.log)
        self.assertFalse(any(c.startswith("REMOVE_NETWORK") for c in self.fake.log))
        self.assertEqual(Path(self.conf).read_bytes(), self.before)

    def test_listener_binds_the_same_address_just_after_the_flush(self):
        # The new network's server hands out the address the Echo had; the
        # helper's listener adds it just after the job's flush.
        self.home()
        Path(self.S, "rebind").write_text("192.0.2.5\n")
        self.n.wifi_change_join("NewNet", "new-pass-1")
        job = self.wait_job()
        self.assertEqual((job["outcome"], job["address"]), ("joined", "192.0.2.7"), job)
        self.assertEqual(self.calls()[:3], ["ip -4 addr flush dev wlan0", "ip -4 addr flush dev wlan0",
                                            "helper restart"])
        self.assertEqual(Path(self.conf).read_text(), EXPECT_JOINED)

    def test_listener_binds_another_address_just_after_the_flush(self):
        self.home()
        Path(self.S, "rebind").write_text("192.0.2.66\n")
        self.n.wifi_change_join("NewNet", "new-pass-1")
        job = self.wait_job()
        self.assertEqual((job["outcome"], job["address"]), ("joined", "192.0.2.7"), job)

    def test_slow_server_answers_after_the_renew(self):
        self.set_const(ADDR_RENEW=0.5, ADDR_WAIT=3)
        self.home()
        Path(self.S, "dhcp_on_renew").touch()
        self.n.wifi_change_join("NewNet", "new-pass-1")
        job = self.wait_job()
        self.assertEqual((job["outcome"], job["address"]), ("joined", "192.0.2.9"), job)
        self.assertEqual([c for c in self.calls() if c.startswith("helper")],
                         ["helper restart", "helper renew"])

    def test_no_renew_before_its_time(self):
        self.home()
        self.n.wifi_change_join("NewNet", "new-pass-1")
        self.wait_job()
        self.assertNotIn("helper renew", self.calls())

    def test_priority_before_the_others_are_enabled(self):
        self.home()
        self.n.wifi_change_join("NewNet", "new-pass-1")
        self.assertEqual(self.wait_job()["outcome"], "joined")
        sent = self.changes_sent()
        sel = sent.index("SELECT_NETWORK 2")
        prio = sent.index("SET_NETWORK 2 priority 1")
        enables = [i for i, c in enumerate(sent) if c.startswith("ENABLE_NETWORK") and i > sel]
        self.assertTrue(enables)
        self.assertLess(prio, min(enables))

    def test_change_while_on_no_network(self):
        self.home()
        with self.fake.lock:
            self.fake.air["HomeNet"] = "absent"
            self.fake.air["Spare"] = "absent"
            self.fake._disconnect()
        os.unlink(os.path.join(self.S, "addr"))
        self.fake.air["NewNet"] = "wrong_key"
        r = self.n.wifi_change_join("NewNet", "new-pass-1")
        self.assertEqual((r["state"], r["current"]), ("started", ""), r)
        job = self.wait_job()
        self.assertEqual((job["outcome"], job["reason"]), ("failed", "wrong_key"), job)
        self.assertEqual(job["message"], "Could not join NewNet (the password was not accepted).")
        mem, _cur = self.mem()
        self.assertEqual(mem, {"HomeNet": [(False, 0)], "Spare": [(True, 0)]})
        self.assertNotIn("SAVE_CONFIG", self.fake.log)
        self.assertUnchanged()

    def test_finished_trial_outcome_goes_with_a_new_change(self):
        self.home()
        with open(self.result, "w") as f:
            f.write("origin=page\naction=join\nresult=failed\nreason=no_address\n")
        os.mkdir(self.setup_lock)
        self.n.wifi_change_join("NewNet", "new-pass-1")
        self.assertTrue(os.path.exists(self.result))      # refused: kept
        os.rmdir(self.setup_lock)
        self.n.wifi_change_join("NewNet", "new-pass-1")
        self.wait_job()
        self.assertIsNone(self.n.wifi_trial_result())
        self.assertFalse(os.path.exists(self.result))

    def test_pending_trial_record_is_not_removed(self):
        self.home()
        with open(self.result, "w") as f:
            f.write("origin=page\naction=join\nresult=pending\nreason=\n")
        self.n.wifi_change_join("NewNet", "new-pass-1")
        self.wait_job()
        self.assertEqual(self.n.wifi_trial_result()["result"], "pending")

    def test_forget_of_a_network_being_joined_is_a_change(self):
        # In the key handshake on HomeNet (not COMPLETED): a Forget of it
        # leaves the link, so it is never the plain one.
        self.home(live=False)
        with self.fake.lock:
            self.fake.frozen = True
            self.fake.current = None
            self.fake.pending = (0, float("inf"))
            self.fake.state = "4WAY_HANDSHAKE"
        r = self.n.wifi_change_forget(0)
        self.assertEqual((r["state"], r["path"]), ("confirm", "restart"), r)
        self.assertEqual(self.changes_sent(), [])
        self.assertUnchanged()

    def test_forget_of_the_only_network_being_joined(self):
        only = HOME_CONF.split("network={\n\tssid=\"Spare\"")[0]
        self.home(conf=only)
        with self.fake.lock:
            self.fake.frozen = True
            self.fake.current = None
            self.fake.pending = (0, float("inf"))
            self.fake.state = "ASSOCIATING"
        r = self.n.wifi_change_forget(0, confirm=True)
        self.assertEqual((r["state"], r["code"]), ("invalid", "only_network"), r)
        self.assertEqual(self.changes_sent(), [])

    def test_text_that_is_not_text(self):
        self.home()
        for ssid, psk in (("New\ud800Net", "new-pass-1"), ("NewNet", "new-\udc80pass-1")):
            r = self.n.wifi_change_join(ssid, psk)
            self.assertEqual((r["state"], r["code"]), ("invalid", "invalid"), r)
        self.assertEqual(self.changes_sent(), [])

    def test_no_answer_wording(self):
        self.home()
        self.fake.silent_on = "SELECT_NETWORK"
        self.n.wifi_change_join("NewNet", "new-pass-1")
        self.wait_job()
        self.assertNotIn("were not changed", Path(self.needed).read_text())
        self.assertIn("a restart starts on the saved networks", Path(self.needed).read_text())

    # The outcome of a live job that ends in "restart needed" (verification V1).

    def test_no_answer_outcome_claims_no_way_back(self):
        # The job stopped where Wi-Fi went silent: it never tried HomeNet again.
        self.home()
        self.fake.silent_on = "SELECT_NETWORK"
        self.n.wifi_change_join("NewNet", "new-pass-1")
        job = self.wait_job()
        self.assertEqual((job["outcome"], job["reason"]), ("restart_needed", "no_answer"), job)
        self.assertEqual(job["message"],
                         "Wi-Fi stopped answering while the Echo was changing to NewNet. Restart "
                         "the Echo: it starts on its saved networks.")
        self.assertNotIn("did not come back", job["message"])

    def test_no_answer_outcome_of_a_forget(self):
        self.home()
        self.fake.silent_on = "DISABLE_NETWORK"
        r = self.n.wifi_change_forget(0)
        self.assertEqual((r["state"], r["path"]), ("started", "live"), r)
        job = self.wait_job()
        self.assertEqual((job["outcome"], job["reason"]), ("restart_needed", "no_answer"), job)
        self.assertEqual(job["message"],
                         "Wi-Fi stopped answering while the Echo was leaving HomeNet for another "
                         "saved network. Restart the Echo: it starts on its saved networks.")
        self.assertUnchanged()

    def test_forget_whose_way_back_fails_names_what_it_tried(self):
        # Spare joins but gives no address, and HomeNet is gone from the air as
        # soon as the Echo leaves it.
        self.home()
        self.fake.air["HomeNet"] = "absent"
        self.fake.air["Spare"] = "no_dhcp"
        r = self.n.wifi_change_forget(0)
        self.assertEqual((r["state"], r["path"]), ("started", "live"), r)
        job = self.wait_job()
        self.assertEqual((job["outcome"], job["reason"], job["restart_needed"]),
                         ("restart_needed", "no_address", True), job)
        self.assertEqual(job["message"],
                         "Could not leave HomeNet for another saved network (the network gave no "
                         "address), and HomeNet did not come back. Restart the Echo: it starts on "
                         "its saved networks.")
        self.assertNotIn("Could not join HomeNet", job["message"])
        self.assertUnchanged()


class RestartReview(Base):
    def setUp(self):
        super().setUp()
        self.home(live=False)

    def test_kept_file_cannot_be_written(self):
        # The record is written first; the kept file then fails: nothing is
        # left, not even the record.
        os.mkdir(self.prev + ".tmp")
        r = self.n.wifi_change_join("NewNet", "new-pass-1", confirm=True)
        self.assertEqual(r["state"], "started")
        job = self.wait_job()
        self.assertEqual((job["outcome"], job["reason"]), ("failed", "store"))
        self.assertEqual(job["message"], "The change could not be saved, so nothing was changed.")
        self.assertEqual(Path(self.conf).read_bytes(), self.before)
        self.assertFalse(os.path.exists(self.prev))
        self.assertFalse(os.path.exists(self.trial))
        self.assertFalse(os.path.exists(self.result))
        self.assertEqual(self.calls(), [])

    def test_write_order(self):
        # The record, the kept file, the file tried, the marker: run in this
        # process to see the order (the detached job runs the same code).
        order = []
        real = self.n._durable_write

        def spy(path, data, mode=0o600):
            order.append(path)
            return real(path, data, mode)
        self.n._durable_write = spy
        rec = {"id": "x", "action": "join", "path": "restart", "state": "running",
               "step": "start", "ssid": "NewNet", "previous_ssid": "HomeNet",
               "started": time.monotonic()}
        self.n._write_job(rec)
        self.n._restart_job({"action": "join", "ssid": "NewNet", "psk": "new-pass-1",
                             "ssid_hex": b"NewNet".hex(), "path": "restart"}, rec)
        self.assertEqual(order, [self.result, self.prev, self.conf, self.trial])
        self.assertEqual(self.n._read_job()["outcome"], "restarting")

    def test_trial_file_cannot_be_written(self):
        os.mkdir(self.conf + ".tmp")
        self.n.wifi_change_join("NewNet", "new-pass-1", confirm=True)
        job = self.wait_job()
        self.assertEqual((job["outcome"], job["reason"]), ("failed", "store"))
        self.assertEqual(Path(self.conf).read_bytes(), self.before)
        for p in (self.prev, self.trial, self.result):
            self.assertFalse(os.path.exists(p), p)
        self.assertEqual(self.calls(), [])

    def test_cut_off_after_the_marker(self):
        # The job is gone after it wrote the marker: the next restart makes
        # the trial, and the words say so.
        Path(self.trial).write_text("page\naction=join\n")
        shutil.copy(self.conf, self.prev)
        self.n._write_job({"id": "x", "action": "join", "path": "restart", "state": "running",
                           "step": "restart", "pid": 1, "started": time.monotonic(),
                           "ssid": "NewNet", "previous_ssid": "HomeNet"})
        job = self.n.wifi_change_status()["job"]
        self.assertEqual(job["outcome"], "interrupted")
        self.assertIn("When the Echo restarts it tries NewNet", job["message"])
        self.assertNotIn("it starts on its saved networks", job["message"])
        self.n.wifi_change_dismiss()
        self.assertIn("the next restart tries it", Path(self.needed).read_text())

    def test_cut_off_before_the_marker(self):
        self.n._write_job({"id": "x", "action": "join", "path": "restart", "state": "running",
                           "step": "prepare", "pid": 1, "started": time.monotonic(),
                           "ssid": "NewNet", "previous_ssid": "HomeNet"})
        job = self.n.wifi_change_status()["job"]
        self.assertIn("it starts on its saved networks", job["message"])

    def test_waiting_at_the_restart(self):
        p = subprocess.Popen(["sh", "-c", "sleep 30", "wifi-change-job"])
        self.procs.append(p)
        rec = {"id": "x", "action": "join", "path": "restart", "state": "running",
               "step": "restart", "pid": p.pid, "started": time.monotonic() - 60,
               "updated": time.monotonic() - 30, "ssid": "NewNet", "previous_ssid": "HomeNet"}
        self.n._write_job(rec)
        self.assertIs(self.n.wifi_change_status()["job"]["waiting"], True)
        rec["updated"] = time.monotonic()
        self.n._write_job(rec)
        self.assertIs(self.n.wifi_change_status()["job"]["waiting"], False)

    def test_forget_question_words(self):
        r = self.n.wifi_change_forget(0)
        self.assertEqual(r["state"], "confirm")
        self.assertIn("if it joins none, or the one it joins gives it no address, it restarts once "
                      "more and HomeNet is kept", r["message"])
        self.assertNotIn("none of them", r["message"])


KEPT_RAW = (b'ctrl_interface=/var/run/wpa_supplicant\nupdate_config=1\n'
            b'network={\n\tssid="Caf\xe9"\n\tpsk="caf\xe9-pass-1"\n}\n')


class MergeReview(Base):
    # Merge's set-up (not a subclass of it, so that its tests do not run twice).
    def setUp(self):
        super().setUp()
        with open(self.conf, "w") as f:
            f.write(TRIED)
        os.chmod(self.conf, 0o600)
        with open(self.prev, "w") as f:
            f.write(KEPT)
        os.chmod(self.prev, 0o600)
        self.fake.load_conf(TRIED)
        self.fake.air.update({"HomeNet": "ok", "Spare": "ok", "NewNet": "ok"})
        self.fake.connect_now(0)

    def test_name_in_another_encoding(self):
        # Set-up wrote a name and a passphrase as raw latin-1 bytes.
        with open(self.prev, "wb") as f:
            f.write(KEPT_RAW)
        self.fake.start()
        self.assertEqual(self.n._trial_merge("join"), (0, "added 1"))
        data = Path(self.conf).read_bytes()
        self.assertIn(b'\tssid="Caf\xe9"\n', data)
        self.assertIn(b'\tpsk="caf\xe9-pass-1"\n', data)
        self.assertFalse(os.path.exists(self.prev))

    def test_saved_is_recorded_before_the_kept_file_goes(self):
        self.fake.start()
        real = os.unlink
        seen = []

        def unlink(path, *a, **kw):
            if path == self.prev:
                seen.append(Path(self.result).read_text())
            return real(path, *a, **kw)
        os.unlink = unlink
        try:
            self.assertEqual(self.n._trial_merge("join")[0], 0)
        finally:
            os.unlink = real
        self.assertEqual(seen, ["origin=page\naction=join\nresult=saved\nreason=\n"])

    def test_kept_file_cannot_be_removed(self):
        self.fake.start()
        real = os.unlink

        def unlink(path, *a, **kw):
            if path == self.prev:
                raise PermissionError(13, "read-only")
            return real(path, *a, **kw)
        os.unlink = unlink
        try:
            self.assertEqual(self.n._trial_merge("join"), (1, "remove"))
        finally:
            os.unlink = real
        self.assertTrue(os.path.exists(self.prev))
        self.assertIn("result=saved", Path(self.result).read_text())

    def test_failed_save_records_nothing(self):
        self.fake.save_fail = True
        self.fake.start()
        self.assertEqual(self.n._trial_merge("join"), (1, "save"))
        self.assertFalse(os.path.exists(self.result))


class RecordsReview(Base):
    def setUp(self):
        super().setUp()
        self.home()

    def write(self, result, reason="", action="join"):
        with open(self.result, "w") as f:
            f.write("origin=page\naction=%s\nresult=%s\nreason=%s\n" % (action, result, reason))

    def test_saved_reads_as_trying(self):
        self.write("saved")
        t = self.n.wifi_trial_result()
        self.assertEqual((t["result"], t["message"]), ("trying", "The change is being tried."))
        self.n.wifi_change_dismiss()
        self.assertTrue(os.path.exists(self.result))

    def test_no_name_while_not_on_a_network(self):
        with self.fake.lock:
            self.fake.frozen = True
            self.fake.current = None
            self.fake.pending = (0, float("inf"))
            self.fake.state = "ASSOCIATING"
        self.write("failed", "no_address")
        self.assertEqual(self.n.wifi_trial_result()["message"],
                         "The change did not work (the network gave no address).")

    def test_restart_on_its_way(self):
        self.write("failed", "no_address")
        Path(self.trial_restart).touch()
        t = self.n.wifi_trial_result()
        self.assertIs(t["restarting"], True)
        self.assertTrue(t["message"].endswith("The Echo is about to restart once more."))
        r = self.n.wifi_change_join("NewNet", "new-pass-1")
        self.assertEqual((r["state"], r["code"]), ("refused", "trial"))
        self.assertEqual(self.changes_sent(), [])

    def test_refused_restart_is_not_on_its_way(self):
        # Verification V2: reboot-checked refused the failed trial's restart
        # and wrote why; the marker under /run stays until a restart.
        self.write("failed", "no_join")
        Path(self.trial_restart).touch()
        with open(self.needed, "w") as f:
            f.write("the network the settings page saved did not connect: a package job is "
                    "still running\n")
        t = self.n.wifi_trial_result()
        self.assertIs(t["restarting"], False)
        self.assertEqual(t["message"], "The change did not work (it did not connect in time); "
                                       "back on HomeNet.")
        self.assertNotIn("about to restart", t["message"])
        st = self.n.wifi_change_status()
        self.assertIs(st["trial"]["restarting"], False)
        self.assertEqual(st["refusal"]["code"], "restart_needed")
        self.assertEqual(st["restart_needed"].split(":")[1].strip(),
                         "a package job is still running")


if __name__ == "__main__":
    if os.getuid() == 0:
        sys.exit("refusing to run as root")
    # The job is started detached and never waited for, as on the device
    # (a settings server outlives it): Popen's warning about that is noise.
    unittest.main(warnings="ignore")
