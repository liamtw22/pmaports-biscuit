#!/usr/bin/env python3
"""Ducking of other audio by the LED agent (device-amazon-biscuit
biscuit-va-leds.py): Ducker.duck() and Ducker.restore() against a fake pactl,
and the hold and fade that Ring.event() drives on a real asyncio loop.

The agent is imported with importlib from its source file, as
test_settings_lock.py imports the page, so its __main__ block does not run.
The device directory is put on sys.path for the agent's own modules, and the
two files it loads from /usr/bin at import time are taken from the device
directory instead. DUCK_FILE and Ducker.SNAPSHOT point into a temporary
directory. The module's pactl helper and the subprocess module it uses are
replaced by a fake that answers "list sink-inputs" from fixture streams,
records every call and keeps each stream's volume as the last set call left
it. The assistant's own PIDs are set, so pgrep is never run.

The hold cases build a Ring with Ring.__new__ and only the attributes the
duck path reads, with the ring, sound and Home Assistant calls of event()
stubbed, and drive event() with Ring.RESTORE_DELAY_S and Ducker.FADE_S made
small. They take about 15 s in all.

Standard library only. Run from the repository root:

    python3 -I tools/tests/test_va_ducking.py -v

(Run as a script: with -I, "-m unittest PATH" cannot import the file.)
Temporary directories go under BISCUIT_TEST_TMP when it is set. VA_LEDS=PATH
runs the same cases against another copy of biscuit-va-leds.py. If the agent
cannot be imported on a host, every case is skipped with the reason.
"""

import asyncio
import copy
import importlib.util
import json
import os
import shutil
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
DEVICE = REPO / "device" / "testing" / "device-amazon-biscuit"
VA_LEDS = Path(os.environ.get("VA_LEDS") or DEVICE / "biscuit-va-leds.py")
ASSISTANT_PID = "4242"
_MOD = {}


def agent():
    """The module under test, imported once; SkipTest if this host cannot."""
    if "mod" in _MOD:
        return _MOD["mod"]
    if "skip" in _MOD:
        raise unittest.SkipTest(_MOD["skip"])
    real_spec = importlib.util.spec_from_file_location

    def spec_for(name, location=None, *args, **kwargs):
        loc = str(location)
        if loc.startswith("/usr/bin/"):
            location = DEVICE / loc[len("/usr/bin/"):]
        return real_spec(name, location, *args, **kwargs)

    sys.path.insert(0, str(DEVICE))
    try:
        with mock.patch.object(importlib.util, "spec_from_file_location", spec_for):
            spec = real_spec("biscuit_va_leds_under_test", VA_LEDS)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
    except Exception as err:  # noqa: BLE001 - reported as the skip reason
        _MOD["skip"] = "cannot import %s on this host: %r" % (VA_LEDS, err)
        raise unittest.SkipTest(_MOD["skip"])
    finally:
        sys.path.remove(str(DEVICE))
    _MOD["mod"] = mod
    return mod


def music(sid, vol, name="musicplayer", volume_line=None):
    """A stream opened through the PipeWire ALSA plugin, as the parser reads it.

    `volume_line` replaces the whole "Volume:" line of the listing (pactl
    prints other forms than "front-left: N / NN% / dB"); `vol` is then only
    the level the fake starts from and what a set call changes.
    """
    s = {"sid": sid, "vol": vol, "pid": None,
         "app": "PipeWire ALSA [%s]" % name, "node": "alsa_playback.%s" % name}
    if volume_line is not None:
        s["volume_line"] = volume_line
    return s


def earcon(sid, vol):
    """An earcon player stream (Ducker.FEEDBACK_PLAYERS)."""
    return music(sid, vol, name="sndfile-play")


class FakeAudio:
    """pactl's answers for a set of sink inputs, and a record of every call.

    "list sink-inputs" prints each stream in pactl's layout. A volume of 0 is
    printed as a "0%" channel, the form the agent's parser reads as 0 %.
    "set-sink-input-volume ID N%" records (time, id, N) and changes the volume
    that the next listing shows.
    """

    def __init__(self, streams):
        self.lock = threading.Lock()
        self.streams = {s["sid"]: dict(s) for s in streams}
        self.first = {s["sid"]: s["vol"] for s in streams}
        self.calls = []      # (monotonic time, args)
        self.sets = []       # (monotonic time, sink-input id, percent)

    def listing(self):
        out = []
        for s in self.streams.values():
            raw = round(65536 * s["vol"] / 100)
            out += [
                "Sink Input #%s" % s["sid"],
                "\tDriver: PipeWire",
                "\tOwner Module: n/a",
                "\tClient: 77",
                "\tSink: 55",
                "\tSample Specification: s16le 2ch 48000Hz",
                "\tChannel Map: front-left,front-right",
                "\tFormat: pcm, format.sample_format = \"\\\"s16le\\\"\"",
                "\tCorked: no",
                "\tMute: no",
                s.get("volume_line") or
                "\tVolume: front-left: %d / %3d%% / 0.00 dB,   "
                "front-right: %d / %3d%% / 0.00 dB" % (raw, s["vol"], raw, s["vol"]),
                "\t        balance 0.00",
                "\tBuffer Latency: 0 usec",
                "\tSink Latency: 0 usec",
                "\tResample method: PipeWire",
                "\tProperties:",
            ]
            if s["pid"] is not None:
                out.append("\t\tapplication.process.id = \"%s\"" % s["pid"])
            out += ["\t\tapplication.name = \"%s\"" % s["app"],
                    "\t\tnode.name = \"%s\"" % s["node"],
                    ""]
        return "\n".join(out) + "\n"

    def run(self, args):
        args = tuple(str(a) for a in args)
        now = time.monotonic()
        with self.lock:
            self.calls.append((now, args))
            if args[:2] == ("list", "sink-inputs"):
                return 0, self.listing()
            if args[:1] == ("set-sink-input-volume",) and len(args) == 3:
                sid, pct = args[1], int(args[2].rstrip("%"))
                self.sets.append((now, sid, pct))
                if sid in self.streams:
                    self.streams[sid]["vol"] = pct
                    return 0, ""
            return 1, ""

    def set_values(self, sid, since=0.0):
        with self.lock:
            return [p for t, s, p in self.sets if s == sid and t >= since]

    def first_above(self, sid, level):
        """Time of the first set call above `level`, or None."""
        with self.lock:
            for t, s, p in self.sets:
                if s == sid and p > level:
                    return t
        return None

    def restores(self, sid):
        """Times at which the stream was set back to its first volume."""
        out, prev = [], self.first[sid]
        with self.lock:
            for t, s, p in self.sets:
                if s != sid:
                    continue
                if p == self.first[sid] and prev != p:
                    out.append(t)
                prev = p
        return out

    def volume(self, sid):
        with self.lock:
            return self.streams[sid]["vol"]


class FakeProc:
    def __init__(self, returncode):
        self.returncode = returncode

    def wait(self, timeout=None):
        return self.returncode

    def kill(self):
        pass


class FakeSubprocess:
    """The agent's subprocess module: pactl goes to the fake, pgrep finds nothing."""

    def __init__(self, audio):
        self.audio = audio
        self.other = []

    def __getattr__(self, name):
        return getattr(subprocess, name)

    def Popen(self, cmd, *args, **kwargs):  # noqa: N802 - the name it replaces
        if tuple(cmd)[:1] == ("pactl",):
            return FakeProc(self.audio.run(tuple(cmd)[1:])[0])
        self.other.append(tuple(cmd))
        raise OSError("not a pactl call: %r" % (cmd,))

    def run(self, cmd, *args, **kwargs):
        cmd = tuple(cmd)
        if cmd[:1] == ("pactl",):
            rc, out = self.audio.run(cmd[1:])
            return subprocess.CompletedProcess(cmd, rc, out, "")
        self.other.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, "", "")


class DuckCase(unittest.TestCase):
    """The agent with its files in a temporary directory and a fake pactl."""

    def setUp(self):
        self.mod = agent()
        self.tmp = tempfile.mkdtemp(dir=os.environ.get("BISCUIT_TEST_TMP"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.duck_file = os.path.join(self.tmp, "persist", "duck.json")
        self.snapshot = os.path.join(self.tmp, "run", "ducked.json")
        self.patch(self.mod, "DUCK_FILE", self.duck_file)
        self.patch(self.mod.Ducker, "SNAPSHOT", self.snapshot)
        # Fresh for the next hour, so assistant_pids() never runs pgrep.
        self.patch(self.mod.Ducker, "_pids",
                   (time.monotonic() + 3600.0, frozenset({ASSISTANT_PID})))

    def patch(self, obj, name, value):
        p = mock.patch.object(obj, name, value, create=True)
        p.start()
        self.addCleanup(p.stop)

    def audio(self, streams):
        fake = FakeAudio(streams)
        self.sub = FakeSubprocess(fake)

        def pactl(*args, **kwargs):
            rc, out = fake.run(args)
            return subprocess.CompletedProcess(("pactl",) + args, rc, out, "")

        self.patch(self.mod, "pactl", pactl)
        self.patch(self.mod, "subprocess", self.sub)
        self.addCleanup(lambda: self.assertEqual(self.sub.other, []))
        return fake

    def duck_config(self, **cfg):
        os.makedirs(os.path.dirname(self.duck_file), exist_ok=True)
        with open(self.duck_file, "w") as f:
            json.dump(cfg, f)


class DuckOtherAudio(DuckCase):
    """Ducker.duck() and restore(), default level 40 unless the file says."""

    def setUp(self):
        super().setUp()
        # Any fade back up runs without waiting between its steps.
        self.patch(self.mod.Ducker, "FADE_S", 0.0)

    def test_a_unset_volume_ducks_to_level_and_restores_to_full(self):
        fake = self.audio([music("11", 0)])
        d = self.mod.Ducker()
        d.duck()
        self.assertEqual(fake.set_values("11"), [40])
        d.restore()
        self.assertEqual(fake.set_values("11")[-1], 100)
        self.assertEqual(fake.volume("11"), 100)

    def test_b_stream_at_70_ducks_to_28_and_back(self):
        fake = self.audio([music("12", 70)])
        d = self.mod.Ducker()
        d.duck()
        self.assertEqual(fake.set_values("12"), [28])
        d.restore()
        self.assertEqual(fake.set_values("12")[-1], 70)
        self.assertEqual(fake.volume("12"), 70)

    def test_c_stream_at_or_below_level_is_untouched(self):
        fake = self.audio([music("13", 30), music("14", 40)])
        d = self.mod.Ducker()
        d.duck()
        d.restore()
        self.assertEqual(fake.set_values("13"), [])
        self.assertEqual(fake.set_values("14"), [])

    def test_d_earcon_player_at_0_is_untouched(self):
        fake = self.audio([earcon("15", 0), music("16", 70)])
        d = self.mod.Ducker()
        d.duck()
        self.assertEqual(fake.set_values("16"), [28])   # the duck did run
        d.restore()
        self.assertEqual(fake.set_values("15"), [])

    def test_e_duck_switched_off_makes_no_call(self):
        self.duck_config(enabled=False, level=40)
        fake = self.audio([music("17", 0), music("18", 70)])
        d = self.mod.Ducker()
        d.duck()
        d.restore()
        self.assertEqual(fake.calls, [])

    def test_f_level_20_from_the_duck_file(self):
        self.duck_config(enabled=True, level=20)
        fake = self.audio([music("19", 100), music("20", 0)])
        d = self.mod.Ducker()
        d.duck()
        self.assertEqual(fake.set_values("19"), [20])
        self.assertEqual(fake.set_values("20"), [20])
        d.restore()
        self.assertEqual(fake.set_values("19")[-1], 100)
        self.assertEqual(fake.set_values("20")[-1], 100)
        self.assertEqual((fake.volume("19"), fake.volume("20")), (100, 100))


class DuckNoPercent(DuckCase):
    """A stream whose "Volume:" line has no percent token is read as 100."""

    def setUp(self):
        super().setUp()
        self.patch(self.mod.Ducker, "FADE_S", 0.0)

    def test_a_invalid_volume_ducks_to_level_and_restores_to_full(self):
        fake = self.audio([music("31", 100, volume_line="\tVolume: (invalid)")])
        d = self.mod.Ducker()
        d.duck()
        self.assertEqual(fake.set_values("31"), [40])
        self.assertEqual(d.saved, {"31": 100})
        d.restore()
        self.assertEqual(fake.set_values("31")[-1], 100)
        self.assertEqual(fake.volume("31"), 100)
        self.assertEqual((d.saved, d.ducked), ({}, {}))

    def test_b_volume_in_raw_units_only_is_read_as_full(self):
        fake = self.audio([music("32", 100, volume_line=
                                 "\tVolume: front-left: 65536 / 0.00 dB")])
        d = self.mod.Ducker()
        d.duck()
        self.assertEqual(fake.set_values("32"), [40])
        d.restore()
        self.assertEqual(fake.volume("32"), 100)

    def test_c_level_20_from_the_duck_file(self):
        self.duck_config(enabled=True, level=20)
        fake = self.audio([music("33", 100, volume_line="\tVolume: (invalid)")])
        d = self.mod.Ducker()
        d.duck()
        self.assertEqual(fake.set_values("33"), [20])
        d.restore()
        self.assertEqual(fake.volume("33"), 100)

    def test_d_duck_switched_off_makes_no_call(self):
        self.duck_config(enabled=False, level=40)
        fake = self.audio([music("34", 100, volume_line="\tVolume: (invalid)")])
        d = self.mod.Ducker()
        d.duck()
        d.restore()
        self.assertEqual(fake.calls, [])

    def test_e_a_duck_left_behind_is_restored_by_a_new_agent(self):
        # The restore path for a stream first read as "no percent": the
        # snapshot holds 100, and a restarted agent sets 100 back.
        fake = self.audio([music("35", 100, volume_line="\tVolume: (invalid)")])
        d = self.mod.Ducker()
        d.duck()
        self.assertEqual(fake.volume("35"), 40)
        self.mod.Ducker()
        self.assertEqual(fake.volume("35"), 100)

    def test_f_a_percent_token_that_is_not_a_number_is_left_alone(self):
        # Only a line with no token ending in a percent sign is read as 100;
        # a malformed one stays unknown and the stream is skipped, as before.
        fake = self.audio([music("36", 100, volume_line="\tVolume: front-left: x%")])
        d = self.mod.Ducker()
        d.duck()
        d.restore()
        self.assertEqual(fake.set_values("36"), [])

    def test_g_a_numbered_percent_still_wins(self):
        fake = self.audio([music("37", 70)])
        d = self.mod.Ducker()
        d.duck()
        self.assertEqual(fake.set_values("37"), [28])
        d.restore()
        self.assertEqual(fake.volume("37"), 70)


# Two music streams, at 100 % and at 70 %, and what level 40 ducks them to.
SAVED = {"21": 100, "22": 70}
DUCKED = {"21": 40, "22": 28}
TOL = 0.05   # a loop timer may fire up to one clock tick early
HOLD_LATE = 0.15   # how late after the delay a held restore may begin


class DuckHold(DuckCase):
    """Ring.event(): the duck, the hold after a reply and the fade back up."""

    DELAY = 0.4     # Ring.RESTORE_DELAY_S in these cases
    FADE = 0.08     # Ducker.FADE_S in these cases

    def setUp(self):
        super().setUp()
        self.patch(self.mod, "resolve_spec", lambda *a, **k: None)
        self.patch(self.mod, "play_sound", lambda *a, **k: None)
        self.patch(self.mod, "sound_path", lambda *a, **k: None)
        self.fake = self.audio([music(sid, vol) for sid, vol in SAVED.items()])

    def ring(self):
        """A Ring with only what the duck path reads. Call inside the loop."""
        mod = self.mod
        r = mod.Ring.__new__(mod.Ring)
        r.current = None
        r.muted = False
        r.activity = None
        r.sounds = {}
        r.map = copy.deepcopy(mod.DEFAULT_MAP)
        r.ducker = mod.Ducker()
        r._duck_lock = asyncio.Lock()
        r._duck_queued = False
        r._restore_handle = None
        r.refresh_map = lambda: None
        r._play = lambda *a, **k: None
        r._clear = lambda: None
        r.apply_ha = lambda: None
        r.mute_animation = lambda: "mute"
        return r

    def run_case(self, case, delay=None, fade=None, **patches):
        self.patch(self.mod.Ring, "RESTORE_DELAY_S",
                   self.DELAY if delay is None else delay)
        self.patch(self.mod.Ducker, "FADE_S", self.FADE if fade is None else fade)
        for name, value in patches.items():
            self.patch(self.mod.Ducker, name, value)
        asyncio.run(case())

    async def settle(self, wait=0.0):
        """Sleep `wait`, then wait for every queued duck or restore to finish."""
        await asyncio.sleep(wait)
        me = asyncio.current_task()
        for _ in range(100):
            tasks = [t for t in asyncio.all_tasks() if t is not me and not t.done()]
            if not tasks:
                return
            await asyncio.gather(*tasks, return_exceptions=True)

    async def ducked(self, r, *events):
        for name in events:
            r.event(name, {})
            await self.settle()
        for sid in SAVED:
            # A second duck in the run may set the same level again.
            values = self.fake.set_values(sid)
            self.assertEqual(values[:1], [DUCKED[sid]], sid)
            self.assertEqual(set(values), {DUCKED[sid]}, sid)

    def assert_lifted(self, r):
        """Nothing left saved or ducked once the duck has been lifted."""
        self.assertEqual(r.ducker.saved, {})
        self.assertEqual(getattr(r.ducker, "ducked", {}), {})

    def check_held(self, before, after):
        """tts_finished after `before`, then `after` sent 0.2 s into the hold.

        The restore begins once, no earlier than the delay after tts_finished
        and no more than HOLD_LATE after that, so an event inside the hold
        neither cuts it short nor starts it again.
        """
        async def case():
            r = self.ring()
            await self.ducked(r, *before)
            t_reply = time.monotonic()
            r.event("tts_finished", {})
            await asyncio.sleep(0.2)
            for name in after:
                r.event(name, {})
            await self.settle(self.DELAY + self.FADE + 0.4)
            for sid in SAVED:
                up = self.fake.first_above(sid, DUCKED[sid])
                self.assertIsNotNone(up, sid)
                self.assertEqual(len(self.fake.restores(sid)), 1, sid)
                self.assertGreaterEqual(up, t_reply + self.DELAY - TOL, sid)
                self.assertLessEqual(up, t_reply + self.DELAY + HOLD_LATE, sid)
                self.assertEqual(self.fake.volume(sid), SAVED[sid], sid)
            self.assert_lifted(r)
        self.run_case(case)

    def test_a_reply_holds_the_duck_for_the_delay(self):
        self.check_held(("wake_word_detected", "wake_word_accepted", "listening"), ("idle",))

    def check_at_once(self, *events, after=()):
        """`events`, the last of which ends the run, then `after` right away.

        The restore begins within 0.25 s of the last of `events`, happens
        once, and no pactl call follows it.
        """
        delay = 0.6

        async def case():
            r = self.ring()
            await self.ducked(r, *events[:-1])
            t_end = time.monotonic()
            r.event(events[-1], {})
            for name in after:
                r.event(name, {})
            await self.settle()
            for sid in SAVED:
                up = self.fake.first_above(sid, DUCKED[sid])
                self.assertIsNotNone(up, sid)
                self.assertLess(up - t_end, 0.25, sid)
            calls = len(self.fake.calls)
            await self.settle(delay + 0.3)
            for sid in SAVED:
                self.assertEqual(len(self.fake.restores(sid)), 1, sid)
                self.assertEqual(self.fake.volume(sid), SAVED[sid], sid)
            self.assertEqual(len(self.fake.calls), calls)
            self.assert_lifted(r)
        self.run_case(case, delay=delay)

    def test_b_error_with_no_reply_restores_at_once(self):
        self.check_at_once("wake_word_detected", "wake_word_accepted", "listening", "pipeline_error")

    def test_c_idle_after_a_wake_restores_at_once(self):
        self.check_at_once("wake_word_detected", "wake_word_accepted", "idle")

    def test_d_wake_inside_the_delay_keeps_the_duck(self):
        async def case():
            r = self.ring()
            await self.ducked(r, "wake_word_detected", "wake_word_accepted")
            r.event("tts_finished", {})
            await asyncio.sleep(0.1)
            t_wake = time.monotonic()
            r.event("wake_word_detected", {})
            r.event("wake_word_accepted", {})
            await self.settle()
            await self.settle(self.DELAY + self.FADE + 0.4)
            for sid in SAVED:
                self.assertEqual(self.fake.restores(sid), [], sid)
                again = self.fake.set_values(sid, since=t_wake)
                self.assertIn(DUCKED[sid], again, sid)
                self.assertEqual(set(again), {DUCKED[sid]}, sid)
                self.assertEqual(self.fake.volume(sid), DUCKED[sid], sid)
        self.run_case(case)

    def test_e_accepted_alone_ducks(self):
        async def case():
            r = self.ring()
            await self.ducked(r, "wake_word_accepted")
        self.run_case(case)

    def test_f_disconnected_during_the_hold_restores_at_once(self):
        delay = 0.5

        async def case():
            r = self.ring()
            await self.ducked(r, "wake_word_detected", "wake_word_accepted")
            r.event("tts_finished", {})
            await asyncio.sleep(0.1)
            t_gone = time.monotonic()
            r.event("disconnected", {})
            await self.settle()
            for sid in SAVED:
                up = self.fake.first_above(sid, DUCKED[sid])
                self.assertIsNotNone(up, sid)
                self.assertLess(up - t_gone, 0.25, sid)
                # One step, no fade.
                self.assertEqual(self.fake.set_values(sid)[1:], [SAVED[sid]], sid)
            self.assertIsNone(r._restore_handle)
            self.assert_lifted(r)
            calls = len(self.fake.calls)
            await self.settle(delay + 0.3)
            self.assertEqual(len(self.fake.calls), calls)
        self.run_case(case, delay=delay)

    def test_q_timer_ringing_after_disconnected_shows_and_idle_clears(self):
        """O1: the satellite emits timer_ringing again right after disconnected
        while a timer rings. The ring shows it (activity set, an animation played,
        no duck of its own) and a later idle clears it."""
        async def case():
            r = self.ring()
            played, cleared = [], []
            r._play = lambda *a, **k: played.append(a)
            r._clear = lambda: cleared.append(1)
            self.patch(self.mod, "resolve_spec", lambda spec, **k: "anim")
            r.event("disconnected", {})
            await self.settle()
            self.assertIsNone(r.activity)
            self.assertEqual(len(cleared), 1)
            r.event("timer_ringing", {"id": "t1", "name": "tea", "total_seconds": 60, "seconds_left": 0})
            await self.settle()
            self.assertEqual(r.activity, "timer_ringing")
            self.assertEqual([a[0] for a in played], ["anim"])
            self.assertEqual(self.fake.calls, [], "timer_ringing ducked the music")
            r.event("idle", {})
            await self.settle()
            self.assertIsNone(r.activity)
            self.assertEqual(len(cleared), 2)
        self.run_case(case)

    def test_g_fade_is_8_rising_steps_ending_at_saved(self):
        delay, fade = 0.05, 0.16

        async def case():
            r = self.ring()
            await self.ducked(r, "wake_word_detected", "wake_word_accepted")
            r.event("tts_finished", {})
            await self.settle(delay + fade + 0.4)
            for sid in SAVED:
                steps = self.fake.set_values(sid)[1:]
                self.assertEqual(len(steps), 8, (sid, steps))
                self.assertGreater(steps[0], DUCKED[sid], (sid, steps))
                self.assertEqual(steps, sorted(set(steps)), (sid, steps))
                self.assertEqual(steps[-1], SAVED[sid], (sid, steps))
        self.run_case(case, delay=delay, fade=fade)

    def test_h_wake_mid_fade_returns_to_ducked(self):
        delay, fade = 0.05, 1.2

        async def case():
            r = self.ring()
            await self.ducked(r, "wake_word_detected", "wake_word_accepted")
            r.event("tts_finished", {})
            deadline = time.monotonic() + 2.0
            while self.fake.first_above("21", DUCKED["21"]) is None:
                self.assertLess(time.monotonic(), deadline, "no fade began")
                await asyncio.sleep(0.01)
            r.event("wake_word_detected", {})
            r.event("wake_word_accepted", {})
            await self.settle()
            await self.settle(fade + 0.4)
            for sid in SAVED:
                values = self.fake.set_values(sid)
                self.assertNotIn(SAVED[sid], values, (sid, values))
                self.assertEqual(self.fake.volume(sid), DUCKED[sid], (sid, values))
        self.run_case(case, delay=delay, fade=fade)

    def test_i_recovery_restores_with_no_fade(self):
        self.patch(self.mod.Ducker, "FADE_S", 0.3)
        for sid in SAVED:
            self.fake.streams[sid]["vol"] = DUCKED[sid]
        os.makedirs(os.path.dirname(self.snapshot), exist_ok=True)
        with open(self.snapshot, "w") as f:
            json.dump(SAVED, f)
        d = self.mod.Ducker()
        for sid in SAVED:
            self.assertEqual(self.fake.set_values(sid), [SAVED[sid]], sid)
        self.assertEqual(d.saved, {})
        self.assertFalse(os.path.exists(self.snapshot))

    def test_j_watchdog_during_the_hold(self):
        delay = 2.8

        async def case():
            r = self.ring()
            await self.ducked(r, "wake_word_detected", "wake_word_accepted")
            r.ducker._ducked_at = time.monotonic() - 10.0
            t_reply = time.monotonic()
            r.event("tts_finished", {})
            watchdog = asyncio.ensure_future(self.mod.watch_duck_timeout(r))
            await asyncio.sleep(2.3)
            watchdog.cancel()
            await asyncio.gather(watchdog, return_exceptions=True)
            await self.settle(0.2)
            for sid in SAVED:
                done = self.fake.restores(sid)
                self.assertEqual(len(done), 1, sid)
                self.assertLess(done[0], t_reply + delay - 0.2, sid)
                self.assertEqual(self.fake.volume(sid), SAVED[sid], sid)
            calls = len(self.fake.calls)
            await self.settle(max(0.0, t_reply + delay + 0.3 - time.monotonic()))
            self.assertEqual(len(self.fake.calls), calls)
        self.run_case(case, delay=delay, MAX_HOLD_S=0.5)

    def test_k_listening_with_an_empty_map_entry_does_not_duck(self):
        async def case():
            r = self.ring()
            r.map["listening"] = {}
            r.event("listening", {})
            await self.settle()
            self.assertEqual(self.fake.calls, [])
        self.run_case(case)

    def test_o_duck_events_names_wake_word_accepted_only(self):
        self.assertEqual(self.mod.DUCK_EVENTS, ("wake_word_accepted",))

    def test_p_event_ducks_on_exactly_the_events_of_the_constant(self):
        # Ring.event reads the module constant: with it narrowed to one event,
        # the other no longer ducks.
        self.patch(self.mod, "DUCK_EVENTS", ("listening",))

        async def case():
            r = self.ring()
            r.event("wake_word_detected", {})
            r.event("wake_word_accepted", {})
            await self.settle()
            self.assertEqual(self.fake.set_values("21"), [])
            r.event("listening", {})
            await self.settle()
            self.assertEqual(self.fake.set_values("21"), [DUCKED["21"]])
        self.run_case(case)

    # The orders below are the ones the assistant sends. It sends tts_finished
    # at the end of every run, with or without a reply, and idle after it.

    def test_l_false_wake_ended_by_an_error_lifts_at_once(self):
        self.check_at_once("wake_word_detected", "wake_word_accepted", "listening",
                           "pipeline_error", after=("tts_finished", "idle"))

    def test_m_run_with_no_reply_and_no_error_is_held(self):
        # No tts_speaking and no pipeline_error: the tts_finished that ends
        # the run holds the duck for the delay, as after a reply.
        self.check_held(("wake_word_detected", "wake_word_accepted", "listening", "thinking"),
                        ("idle",))

    def test_n_error_inside_the_hold_keeps_it(self):
        self.check_held(("wake_word_detected", "wake_word_accepted", "listening",
                         "thinking", "tts_speaking"),
                        ("pipeline_error", "idle"))

    # Wake word check (HA-4): the duck follows wake_word_accepted only.

    def test_r_rejected_wake_makes_no_pactl_call(self):
        # detected, listening, rejected, idle: no duck and no restore. Asserted:
        # the fake pactl saw no call at all (no list, no set), the ducker holds
        # nothing, and the ring cleared on the rejection and again on idle.
        async def case():
            r = self.ring()
            cleared = []
            r._clear = lambda: cleared.append(1)
            for name in ("wake_word_detected", "listening",
                         "wake_word_rejected", "idle"):
                r.event(name, {})
                await self.settle()
            await self.settle(self.DELAY + 0.3)
            self.assertEqual(self.fake.calls, [])
            self.assertEqual(r.ducker.saved, {})
            self.assertIsNone(r.activity)
            self.assertEqual(len(cleared), 2)
            for sid in SAVED:
                self.assertEqual(self.fake.volume(sid), SAVED[sid], sid)
        self.run_case(case)

    def test_s_detected_and_listening_alone_do_not_duck(self):
        async def case():
            r = self.ring()
            await self.settle()
            r.event("wake_word_detected", {})
            r.event("listening", {})
            await self.settle(0.2)
            self.assertEqual(self.fake.calls, [])
        self.run_case(case)

    def test_t_rejected_after_accepted_lifts_at_once(self):
        # Should not happen; if it does the music comes back at once, once.
        self.check_at_once("wake_word_detected", "wake_word_accepted",
                           "wake_word_rejected")

    def test_u_rejected_clears_the_ring_without_waiting_for_idle(self):
        async def case():
            r = self.ring()
            cleared = []
            r._clear = lambda: cleared.append(1)
            r.event("wake_word_detected", {})
            self.assertEqual(r.activity, "wake_word_detected")
            r.event("wake_word_rejected", {})
            await self.settle()
            self.assertIsNone(r.activity)
            self.assertEqual(len(cleared), 1)
        self.run_case(case)

    def test_v_accepted_while_muted_does_not_duck(self):
        async def case():
            r = self.ring()
            r.muted = True
            r.event("wake_word_accepted", {})
            await self.settle()
            self.assertEqual(self.fake.calls, [])
        self.run_case(case)

    def test_w_unknown_event_is_ignored(self):
        async def case():
            r = self.ring()
            r.event("wake_word_unheard_of", {})
            await self.settle()
            self.assertEqual(self.fake.calls, [])
            self.assertIsNone(r.activity)
        self.run_case(case)

    def test_x_timer_light_after_a_run_and_under_the_next_one(self):
        """v1.1, the timer light: the assistant sends timer_ticking right after idle while a
        timer counts down. The ring shows it as a held state, with no duck or restore of its
        own; the next wake word replaces it, timer_ringing replaces it when the timer is up,
        and the idle after that clears the ring."""
        async def case():
            r = self.ring()
            played, cleared = [], []
            r._play = lambda anim, lifetime=None: played.append((anim, lifetime))
            r._clear = lambda: cleared.append(1)
            self.patch(self.mod, "resolve_spec", lambda spec, as_name=None, **k: as_name)
            r.event("idle", {})
            await self.settle()
            calls = len(self.fake.calls)
            r.event("timer_ticking", {"id": "t1", "name": "tea", "total_seconds": 300, "seconds_left": 200})
            await self.settle()
            self.assertEqual(r.activity, "timer_ticking")
            self.assertEqual(played, [("act_timer_ticking", None)], "not shown, or not held")
            self.assertEqual(len(self.fake.calls), calls, "the timer light ducked or lifted the music")
            r.event("wake_word_detected", {})
            self.assertEqual((r.activity, played[-1][0]), ("wake_word_detected", "act_wake_word_detected"))
            r.event("idle", {})
            r.event("timer_ticking", {"id": "t1", "name": "tea", "total_seconds": 300, "seconds_left": 150})
            await self.settle()
            self.assertEqual(played[-1], ("act_timer_ticking", None))
            r.event("timer_ringing", {"id": "t1", "name": "tea", "total_seconds": 300, "seconds_left": 0})
            self.assertEqual((r.activity, played[-1][0]), ("timer_ringing", "act_timer_ringing"))
            before = len(cleared)
            r.event("idle", {})
            await self.settle()
            self.assertIsNone(r.activity)
            self.assertEqual(len(cleared), before + 1)
        self.run_case(case)

    def test_y_timer_light_default_is_quiet_steady_and_below_the_turn(self):
        """v1.1: the default timer light is a steady (Solid, held) dim colour with no sound
        and no duck, on the timers' layer, under every activity of the assistant's turn."""
        mod = self.mod
        spec = mod.DEFAULT_MAP["timer_ticking"]
        self.assertEqual(spec["effect"], "Solid")
        self.assertTrue(mod.held_activity("timer_ticking"))
        self.assertLessEqual(max(max(c) for c in spec["colours"]), 102, "not dim")
        self.assertNotIn("timer_ticking", mod.AGENT_SOUNDS)
        self.assertNotIn("timer_ticking", mod.DUCK_EVENTS)
        with open(DEVICE / "biscuit-ring-priorities.json", encoding="utf-8") as f:
            layers = {k: v[0] for k, v in json.load(f)["priorities"].items()}
        for turn in ("act_wake_word_detected", "act_listening", "act_thinking", "act_tts_speaking"):
            self.assertLess(layers["act_timer_ticking"], layers[turn], turn)


if __name__ == "__main__":
    unittest.main()
