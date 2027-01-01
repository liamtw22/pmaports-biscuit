#!/usr/bin/env python3
"""Host test of biscuit-btvolume.py: the phone's volume and the Echo's volume.

    wsl -e python3 -I -B tools/tests/test_btvolume.py -v

Run it from a copy under /dev/shm: a FIFO, signals and a child process need a
Linux file system (not /mnt/e). On Windows the cases that need them are
skipped with that reason; the parsing and rounding cases run.

The file under test is loaded by path with importlib (a fresh copy for every
case). Its two paths are a temporary FIFO (the control of biscuit-audio, read
here) and a temporary level file (what biscuit-audio publishes). `bluealsactl`
is a fake Python script on a temporary PATH that writes every call it gets to a
file, and prints the PCMs the case lists; `monitor` prints lines and then waits,
as the real one does. The clock is a fake: time.monotonic is replaced for the
length of a case, so a drag of 30 values in one second takes no time. biscuit-audio
is a few lines that read the FIFO, round to its 30 steps and publish the level,
optionally a few steps late.

BTVOLUME_FILE=<path> runs the cases against another copy of the service (for
example the one at the cut point, to see which cases fail there). Temporary
files go under BISCUIT_TEST_TMP when it is set. Standard library only; needs
no protobuf, no Echo, no Bluetooth and no root.
"""

import importlib.util
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
DEVICE = REPO / "device" / "testing" / "device-amazon-biscuit"
SERVICE = Path(os.environ.get("BTVOLUME_FILE") or DEVICE / "biscuit-btvolume.py")

PHONE = "/org/bluealsa/hci0/dev_AA_AA_AA_AA_AA_01/a2dpsnk/source"
PHONE2 = "/org/bluealsa/hci0/dev_AA_AA_AA_AA_AA_02/a2dpsnk/source"
HAVE_UNIX = hasattr(os, "mkfifo") and hasattr(signal, "SIGTERM") and os.name == "posix"
UNIX = unittest.skipUnless(HAVE_UNIX, "needs a FIFO, a script on PATH and signals (Linux or WSL)")

FAKE_CTL = """#!%(python)s
import os, sys, time
fake = os.environ["FAKE_BT"]
with open(os.path.join(fake, "calls"), "a") as handle:
    handle.write(" ".join(sys.argv[1:]) + "\\n")
cmd = sys.argv[1:2]
if cmd == ["list-pcms"]:
    try:
        sys.stdout.write(open(os.path.join(fake, "pcms")).read())
    except OSError:
        pass
elif cmd == ["volume"]:
    if os.path.exists(os.path.join(fake, "volume_fails")):
        sys.exit(1)
elif cmd == ["monitor"]:
    with open(os.path.join(fake, "monitor.pid"), "a") as handle:
        handle.write("%%d\\n" %% os.getpid())
    try:
        sys.stdout.write(open(os.path.join(fake, "monitor.lines")).read())
    except OSError:
        pass
    sys.stdout.flush()
    time.sleep(120)
"""


def load():
    spec = importlib.util.spec_from_file_location("biscuit_btvolume_under_test", SERVICE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def vline(path, value, mute=False):
    word = "%d%s" % (value, "[M]" if mute else "")
    return "PropertyChanged %s Volume %s %s\n" % (path, word, word)


class Pure(unittest.TestCase):
    """Parsing and rounding: no files, no processes."""

    def setUp(self):
        self.mod = load()

    def test_parse_plain_and_muted(self):
        parse = self.mod.parse_volume
        self.assertEqual(parse(["64", "64"]), (64, False))
        self.assertEqual(parse(["127[M]", "127[M]"]), (127, True))
        self.assertEqual(parse(["127", "[M]", "127", "[M]"]), (127, True))
        self.assertEqual(parse(["90", "90[M]"]), (90, False))
        self.assertEqual(parse(["abc"]), (None, False))
        self.assertEqual(parse([]), (None, False))

    def test_expected_level_matches_biscuit_audio_rounding(self):
        # biscuit-audio.py: level = round(pct * 30 / 100), published as
        # round(level * 100 / 30). Computed here from the same two lines.
        for pct in range(101):
            level = int(round(pct * 30 / 100.0))
            self.assertEqual(self.mod.device_pct_for(pct), int(round(level * 100.0 / 30)))
        self.assertEqual(self.mod.device_pct_for(0), 0)
        self.assertEqual(self.mod.device_pct_for(100), 100)

    def test_bt_range(self):
        self.assertEqual(self.mod.bt_to_pct(127), 100)
        self.assertEqual(self.mod.pct_to_bt(100), 127)
        self.assertEqual(self.mod.pct_to_bt(0), 0)
        self.assertEqual(self.mod.bt_to_pct(500), 100)


class Base(unittest.TestCase):
    def setUp(self):
        self.mod = load()
        self.tmp = tempfile.TemporaryDirectory(dir=os.environ.get("BISCUIT_TEST_TMP"))
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.fake = root / "fake"
        self.fake.mkdir()
        self.bin = root / "bin"
        self.bin.mkdir()
        self.ctl = self.bin / "bluealsactl"
        self.ctl.write_text(FAKE_CTL % {"python": sys.executable})
        self.ctl.chmod(0o755)
        self.volume_file = root / "volume"
        self.control = root / "control"
        os.mkfifo(str(self.control))
        self.rfd = os.open(str(self.control), os.O_RDONLY | os.O_NONBLOCK)
        self.addCleanup(os.close, self.rfd)
        self.mod.AUDIO_CONTROL = str(self.control)
        self.mod.AUDIO_VOLUME = str(self.volume_file)
        env = mock.patch.dict(os.environ, {
            "FAKE_BT": str(self.fake),
            "PATH": str(self.bin) + os.pathsep + os.environ.get("PATH", "")})
        env.start()
        self.addCleanup(env.stop)
        self.now = 1000.0
        clock = mock.patch.object(self.mod.time, "monotonic", lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)
        self.written = []         # every line ever written to the control FIFO
        self.fifo_pos = 0         # how much of it fifo() has returned
        self.audio_pos = 0        # and how much audio() has read
        self.queue = []           # published levels not yet visible (a late biscuit-audio)
        self.set_published(40)
        self.bridge = self.mod.Bridge(str(self.ctl))

    # -- the Echo's side --------------------------------------------------
    def set_published(self, pct):
        tmp = self.volume_file.with_name("volume.tmp")
        tmp.write_text("%d" % pct)
        os.replace(str(tmp), str(self.volume_file))

    def read_fifo(self):
        data = b""
        while True:
            try:
                chunk = os.read(self.rfd, 4096)
            except BlockingIOError:
                break
            if not chunk:
                break
            data += chunk
        self.written.extend(data.decode().splitlines())

    def fifo(self):
        """Lines written to the control FIFO since the last call."""
        self.read_fifo()
        lines = self.written[self.fifo_pos:]
        self.fifo_pos = len(self.written)
        return lines

    def audio(self, lag=0):
        """biscuit-audio reads the FIFO and publishes the 30-step level, `lag` late."""
        self.read_fifo()
        lines = self.written[self.audio_pos:]
        self.audio_pos = len(self.written)
        for line in lines:
            if line.startswith("volume "):
                pct = int(line.split()[1])
                level = int(round(pct * 30 / 100.0))
                self.queue.append(int(round(level * 100.0 / 30)))
        while len(self.queue) > lag:
            self.set_published(self.queue.pop(0))

    def calls(self):
        try:
            text = (self.fake / "calls").read_text()
        except OSError:
            return []
        return [line.split() for line in text.splitlines()]

    def volume_calls(self):
        return [c for c in self.calls() if c[:1] == ["volume"]]

    def tearDown(self):
        # The word `mute` is the microphone mute for biscuit-audio: never written.
        self.read_fifo()
        for line in self.written:
            self.assertRegex(line, r"^volume \d+$")

    def feed(self, text):
        for line in text.splitlines():
            self.bridge.handle_line(line)

    def connect(self, path=PHONE):
        """A phone shows up: PCMAdded, and it is given the Echo's level."""
        self.feed("PCMAdded %s" % path)
        self.fake.joinpath("calls").write_text("")


@UNIX
class Mute(Base):
    def test_mute_marker_is_parsed_and_sets_volume_zero(self):
        self.connect()
        self.set_published(40)
        self.feed(vline(PHONE, 127, mute=True))
        self.assertEqual(self.fifo(), ["volume 0"])

    def test_unmute_restores_the_earlier_level(self):
        self.connect()
        self.bridge.device_pct = 40
        self.feed(vline(PHONE, 90, mute=True))
        self.audio()
        self.bridge.poll_device()
        self.fifo()
        self.now += 1
        self.feed(vline(PHONE, 90))
        self.assertEqual(self.fifo(), ["volume 40"])
        self.audio()
        self.bridge.poll_device()
        self.assertEqual(self.volume_calls(), [])

    def test_unmute_with_a_moved_slider_takes_the_slider(self):
        self.connect()
        self.feed(vline(PHONE, 90, mute=True))
        self.fifo()
        self.now += 1
        self.feed(vline(PHONE, 60))
        self.assertEqual(self.fifo(), ["volume %d" % self.mod.bt_to_pct(60)])

    def test_a_repeated_mute_report_keeps_the_first_level(self):
        self.connect()
        self.feed(vline(PHONE, 90, mute=True))
        self.audio()                      # the Echo is at 0 now
        self.bridge.poll_device()
        self.fifo()
        self.feed(vline(PHONE, 90, mute=True))
        self.assertEqual(self.fifo(), [])
        self.now += 1
        self.feed(vline(PHONE, 90))
        self.assertEqual(self.fifo(), ["volume 40"])

    def test_an_unmute_inside_the_settle_time_is_not_taken_for_an_echo(self):
        # The phone was just given the Echo's level (51 on 0-127); it mutes and
        # unmutes within SETTLE_S, and the unmute shows that same value.
        self.connect()
        self.bridge.device_pct = 40
        given = self.mod.pct_to_bt(40)
        self.now += 0.3
        self.feed(vline(PHONE, given, mute=True))
        self.audio()
        self.bridge.poll_device()
        self.now += 0.5
        self.feed(vline(PHONE, given))
        self.assertEqual(self.fifo(), ["volume 0", "volume 40"])

    def test_the_echos_own_buttons_cancel_the_remembered_level(self):
        self.connect()
        self.feed(vline(PHONE, 90, mute=True))
        self.audio()
        self.bridge.poll_device()
        self.now += 5
        self.set_published(57)           # a button press while the phone is muted
        self.bridge.poll_device()
        self.fifo()
        self.now += 1
        self.feed(vline(PHONE, 90))      # the phone's unmute is just a level now
        self.assertEqual(self.fifo(), ["volume %d" % self.mod.bt_to_pct(90)])

    def test_mute_is_not_pushed_back_to_the_phone_that_muted(self):
        self.connect()
        self.feed(vline(PHONE, 90, mute=True))
        self.audio()
        self.bridge.poll_device()
        self.assertEqual(self.volume_calls(), [])


@UNIX
class Directions(Base):
    def test_a_drag_of_30_values_in_one_second_sends_nothing_back(self):
        self.connect()
        self.now += 3          # the value given to the phone on connecting is old
        for i in range(1, 31):
            self.now += 1.0 / 30
            self.feed(vline(PHONE, 4 * i))
            if i % 2 == 0:
                self.audio(lag=3)
                self.bridge.poll_device()
        self.read_fifo()
        self.assertEqual(len(self.written), 30)
        self.now += 0.3
        self.audio(lag=0)
        self.bridge.poll_device()
        self.now += 0.3
        self.bridge.poll_device()
        self.assertEqual(self.volume_calls(), [])

    def test_a_drag_with_the_level_published_late_does_not_chase_itself(self):
        # biscuit-audio's publication runs three steps behind the phone and
        # the level is looked at every other step: every value that is seen is
        # one that was asked for.
        self.connect()
        self.now += 3
        seen = []
        orig = self.bridge.device_changed

        def spy(pct):
            seen.append(pct)
            orig(pct)
        self.bridge.device_changed = spy
        for i in range(1, 31):
            self.now += 1.0 / 30
            self.feed(vline(PHONE, 4 * i))
            self.audio(lag=3)
            if i % 2 == 0:
                self.bridge.poll_device()
        for _ in range(4):
            self.now += 0.05
            self.audio(lag=0)
            self.bridge.poll_device()
        self.assertGreater(len(seen), 3)
        self.assertEqual(self.volume_calls(), [])

    def test_a_key_press_pushes_one_value_to_every_pcm(self):
        self.connect(PHONE)
        self.connect(PHONE2)
        self.now += 10
        self.set_published(57)
        self.bridge.poll_device()
        calls = self.volume_calls()
        self.assertEqual(sorted(c[1] for c in calls), sorted([PHONE, PHONE2]))
        for call in calls:
            self.assertEqual(len(call), 3)          # volume PATH VALUE, one value
            self.assertEqual(call[2], str(self.mod.pct_to_bt(57)))

    def test_a_phone_moves_the_echo_and_the_other_phone_but_not_itself(self):
        self.connect(PHONE)
        self.connect(PHONE2)
        self.feed(vline(PHONE, 100))
        self.assertEqual(self.fifo(), ["volume %d" % self.mod.bt_to_pct(100)])
        calls = self.volume_calls()
        self.assertEqual([c[1] for c in calls], [PHONE2])
        self.audio()
        self.bridge.poll_device()
        self.assertEqual(len(self.volume_calls()), 1)   # the published level is an echo

    def test_the_phones_own_report_of_what_we_set_is_not_applied(self):
        self.connect(PHONE)
        self.now += 10
        self.set_published(57)
        self.bridge.poll_device()
        value = self.mod.pct_to_bt(57)
        self.assertEqual(len(self.volume_calls()), 1)
        self.feed(vline(PHONE, value))
        self.feed(vline(PHONE, value + 1))
        self.assertEqual(self.fifo(), [])

    def test_a_button_one_step_after_a_drag_is_not_an_echo(self):
        self.connect()
        self.feed(vline(PHONE, 100))
        self.audio()
        self.bridge.poll_device()
        self.assertEqual(self.volume_calls(), [])
        self.now += 0.5
        level = int(round(self.mod.bt_to_pct(100) * 30 / 100.0))
        self.set_published(int(round((level - 1) * 100.0 / 30)))
        self.bridge.poll_device()
        self.assertEqual(len(self.volume_calls()), 1)

    def test_a_phone_with_15_steps_does_not_take_its_snapped_echo_for_a_move(self):
        # A fake phone that snaps every value set on it to a 15-step grid and
        # reports the result back, as a coarse phone does.
        def snap(value):
            return int(round(round(value * 15 / 127.0) * 127 / 15.0))

        self.connect()
        self.fifo()
        shown = []
        levels = [43, 47, 50, 53, 57, 60, 57, 53, 50, 47, 43]   # up, then down
        for pct in levels:
            self.now += 3
            before = len(self.volume_calls())
            self.set_published(pct)             # a button press on the Echo
            self.bridge.poll_device()
            calls = self.volume_calls()
            self.assertEqual(len(calls), before + 1, "the press did not reach the phone")
            sent = int(calls[-1][2])
            shown.append(abs(snap(sent) - sent))
            self.now += 0.2
            self.feed(vline(PHONE, snap(sent)))     # the phone repeats what it kept
            self.assertEqual(self.fifo(), [], "the snapped echo of %d was applied" % sent)
        self.assertGreater(max(shown), 2, "no press was snapped by more than the old tolerance")
        self.assertLessEqual(max(shown), 5)

    def test_bluealsactl_gets_one_value(self):
        self.connect()
        self.bridge.set_phone(PHONE, 50)
        self.assertEqual(self.volume_calls(), [["volume", PHONE, str(self.mod.pct_to_bt(50))]])

    def test_a_reconnect_gives_the_phone_the_echos_level(self):
        self.set_published(40)
        self.feed("PCMAdded %s" % PHONE)
        self.assertEqual(self.volume_calls(), [["volume", PHONE, str(self.mod.pct_to_bt(40))]])
        self.feed("PCMRemoved %s" % PHONE)
        self.set_published(70)
        self.fake.joinpath("calls").write_text("")
        self.feed("PCMAdded %s" % PHONE)
        self.assertEqual(self.volume_calls(), [["volume", PHONE, str(self.mod.pct_to_bt(70))]])

    def test_a_phone_first_seen_in_a_volume_report_does_not_set_the_echo(self):
        # The phone starts at full volume: the Echo must not follow it.
        self.feed(vline(PHONE, 127))
        self.assertEqual(self.fifo(), [])
        self.assertEqual(self.volume_calls(), [["volume", PHONE, str(self.mod.pct_to_bt(40))]])

    def test_a_stalled_bluealsad_does_not_stop_the_watcher(self):
        self.connect()
        self.now += 10
        with mock.patch.object(self.mod.subprocess, "run",
                               side_effect=subprocess.TimeoutExpired("bluealsactl", 5)):
            self.set_published(57)
            self.assertTrue(self.bridge.poll_device())
        with mock.patch.object(self.mod.subprocess, "run", side_effect=FileNotFoundError("gone")):
            self.set_published(60)
            self.assertTrue(self.bridge.poll_device())
        self.set_published(63)
        self.assertTrue(self.bridge.poll_device())
        self.assertEqual(len(self.volume_calls()), 1)

    def test_one_phone_that_times_out_does_not_cost_the_other_its_update(self):
        self.connect(PHONE)
        self.connect(PHONE2)
        self.now += 10
        real = subprocess.run

        def run(cmd, *args, **kwargs):
            if cmd[2:3] == [PHONE]:
                raise subprocess.TimeoutExpired(cmd, 5)
            return real(cmd, *args, **kwargs)

        with mock.patch.object(self.mod.subprocess, "run", run):
            self.set_published(57)
            self.assertTrue(self.bridge.poll_device())
        self.assertEqual([c[1] for c in self.volume_calls()], [PHONE2])

    def test_a_device_change_that_raises_is_logged_and_the_next_one_is_passed_on(self):
        self.connect()
        self.now += 10
        with mock.patch.object(self.bridge, "device_changed", side_effect=RuntimeError("x")):
            self.set_published(57)
            self.assertTrue(self.bridge.poll_device())
        self.set_published(60)
        self.assertTrue(self.bridge.poll_device())
        self.assertEqual(len(self.volume_calls()), 1)

    def test_no_audio_service_means_nothing_applied_and_nothing_pushed(self):
        self.connect(PHONE)
        self.connect(PHONE2)
        os.close(self.rfd)
        self.rfd = os.open(str(self.control), os.O_RDONLY | os.O_NONBLOCK)
        os.remove(str(self.control))
        self.feed(vline(PHONE, 100))
        self.assertEqual(self.volume_calls(), [])


@UNIX
class Process(unittest.TestCase):
    """The service as a process: a fake monitor, SIGTERM, a missing bluealsactl."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=os.environ.get("BISCUIT_TEST_TMP"))
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.fake = self.root / "fake"
        self.fake.mkdir()
        self.bin = self.root / "bin"
        self.bin.mkdir()
        ctl = self.bin / "bluealsactl"
        ctl.write_text(FAKE_CTL % {"python": sys.executable})
        ctl.chmod(0o755)
        (self.fake / "pcms").write_text(PHONE + "\n")
        (self.fake / "monitor.lines").write_text(vline(PHONE, 64))
        (self.root / "volume").write_text("40")
        self.runner = self.root / "run.py"
        self.runner.write_text(
            "import importlib.util, sys\n"
            "spec = importlib.util.spec_from_file_location('svc', sys.argv[1])\n"
            "mod = importlib.util.module_from_spec(spec)\n"
            "spec.loader.exec_module(mod)\n"
            "mod.AUDIO_CONTROL = sys.argv[2]\n"
            "mod.AUDIO_VOLUME = sys.argv[3]\n"
            "sys.exit(mod.main())\n")
        self.env = dict(os.environ, FAKE_BT=str(self.fake),
                        PATH=str(self.bin) + os.pathsep + os.environ.get("PATH", ""))

    def start(self, env=None):
        return subprocess.Popen(
            [sys.executable, "-I", "-B", str(self.runner), str(SERVICE),
             str(self.root / "control"), str(self.root / "volume")],
            env=env or self.env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)

    def wait_for(self, path, seconds=10.0):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if path.exists() and path.read_text().strip():
                return True
            time.sleep(0.05)
        return False

    @staticmethod
    def alive(pid):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        try:
            with open("/proc/%d/stat" % pid) as handle:
                return handle.read().rsplit(")", 1)[1].split()[0] != "Z"
        except OSError:
            return False
        return True

    def test_sigterm_leaves_no_monitor_child(self):
        proc = self.start()
        try:
            self.assertTrue(self.wait_for(self.fake / "monitor.pid"), "the monitor never started")
            pids = [int(x) for x in (self.fake / "monitor.pid").read_text().split()]
            self.assertEqual(len(pids), 1)
            proc.send_signal(signal.SIGTERM)
            try:
                rc = proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
                self.fail("the service did not stop on SIGTERM")
            self.assertEqual(rc, 0)
            time.sleep(0.2)
            self.assertFalse(self.alive(pids[0]), "the bluealsactl monitor outlived the service")
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            proc.stdout.close()
            for line in (self.fake / "monitor.pid").read_text().split() \
                    if (self.fake / "monitor.pid").exists() else []:
                try:
                    os.kill(int(line), signal.SIGKILL)
                except OSError:
                    pass

    def test_a_missing_bluealsactl_is_retried(self):
        mod = load()
        answers = [None, None, str(self.bin / "bluealsactl")]
        sleeps = []

        class Stop(Exception):
            pass

        def which():
            return answers.pop(0)

        def sleep(seconds):
            sleeps.append(seconds)

        bridges = []

        class FakeBridge(object):
            def __init__(self, ctl):
                bridges.append(ctl)

            def watch_device(self):
                pass

            def watch_bluealsa(self):
                raise Stop()

        def sleep_then_stop(seconds):
            sleeps.append(seconds)
            if bridges:
                raise Stop()

        with mock.patch.object(mod, "bluealsactl", which), \
                mock.patch.object(mod, "Bridge", FakeBridge), \
                mock.patch.object(mod.time, "sleep", sleep_then_stop), \
                mock.patch.object(mod.signal, "signal", lambda *a: None), \
                mock.patch.object(mod, "log", lambda m: None):
            with self.assertRaises(Stop):
                mod.main()
        self.assertEqual(sleeps[:2], [mod.RESTART_S, mod.RESTART_S])
        self.assertEqual(bridges, [str(self.bin / "bluealsactl")])

    def test_a_missing_bluealsactl_is_said_once(self):
        mod = load()
        answers = [None, None, None, None, None, str(self.bin / "bluealsactl")]
        lines = []

        class Stop(BaseException):   # main() keeps going on Exception
            pass

        class FakeBridge(object):
            def __init__(self, ctl):
                pass

            def watch_device(self):
                pass

            def watch_bluealsa(self):
                raise Stop()

        with mock.patch.object(mod, "bluealsactl", lambda: answers.pop(0)),                 mock.patch.object(mod, "Bridge", FakeBridge),                 mock.patch.object(mod.time, "sleep", lambda s: None),                 mock.patch.object(mod.signal, "signal", lambda *a: None),                 mock.patch.object(mod, "log", lines.append):
            with self.assertRaises(Stop):
                mod.main()
        self.assertEqual(answers, [])           # all five looks were made
        missing = [m for m in lines if "not found" in m]
        self.assertEqual(len(missing), 1, lines)
        self.assertEqual(len([m for m in lines if m.startswith("bridging")]), 1, lines)

    def test_the_service_waits_for_bluealsactl_as_a_process(self):
        env = dict(self.env, PATH="/nonexistent-bin")
        proc = subprocess.Popen(
            [sys.executable, "-I", "-B", str(self.runner), str(SERVICE),
             str(self.root / "control"), str(self.root / "volume")],
            env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        try:
            time.sleep(1.0)
            self.assertIsNone(proc.poll(), "it must keep waiting, not exit")
            proc.send_signal(signal.SIGTERM)
            self.assertEqual(proc.wait(timeout=10), 0)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            proc.stdout.close()


if __name__ == "__main__":
    unittest.main()
