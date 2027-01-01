#!/usr/bin/env python3
"""The action button's gestures in the LED agent (device-amazon-biscuit
biscuit-va-leds.py), as Home Assistant gets them (HA-5): Gestures turns press
and release times into single, double, triple and a hold; a hold is reported
as its start (button_long_press_start, which plays the long-press sound in the
assistant) and its end (button_long_press_end). An end is sent on the
release, by tick() LONG_END_S after a start with no release, from the next
press when the release was lost, and from the finally of watch_action_button
when the watcher stops. When the link to the assistant drops while a hold is
open, run() closes the link before it cancels the watcher, so that finally's
end cannot go out: it is owed, and run() sends it once at the start of the
next connection (send_owed_hold_end). A stop of the agent's service sends no
end (it has no SIGTERM handler; not tested). A hold first seen by release() is
"long_whole": the start, the local action and the end at once, with no end
left for tick() or the finally.

Gestures is fed explicit times. fire_gesture() runs against a fake websocket
that records what is sent, with the buttons file in a temporary directory and
start_pairing() recorded instead of run. watch_action_button() runs on a real
selector event loop with a socket pair standing in for the input device (its
os.open, os.read and os.close go to the socket). run() itself runs on that
loop against fake connections of the peripheral transport, with every other
watcher idle, for the end owed across a dropped link.
The last class reads lva-src/peripheral_api.py and lva-src/entity.py with ast:
the commands the agent sends are the ones the assistant accepts, and the
event types are the ones it lists.

The agent is imported with importlib from its source file, as
test_va_ducking.py does, so its __main__ block does not run. Standard library
only. Run from the repository root:

    python3 -I -B tools/tests/test_va_gestures.py -v

(Run as a script: with -I, "-m unittest PATH" cannot import the file.)
Temporary files go under BISCUIT_TEST_TMP when it is set. VA_LEDS=PATH runs
the cases against another copy of biscuit-va-leds.py. If the agent cannot be
imported on a host, every case that needs it is skipped with the reason.
"""

import ast
import asyncio
import importlib.util
import json
import os
import shutil
import socket
import struct
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
DEVICE = REPO / "device" / "testing" / "device-amazon-biscuit"
VA_LEDS = Path(os.environ.get("VA_LEDS") or DEVICE / "biscuit-va-leds.py")
_TMP = os.environ.get("BISCUIT_TEST_TMP") or None
_MOD = {}

START = "button_long_press_start"
END = "button_long_press_end"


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


class FakeWebSocket:
    """Records every command the agent sends to the assistant, in order, in a
    list it may share with other recorders."""

    def __init__(self, log=None):
        self.log = [] if log is None else log

    async def send(self, text):
        self.log.append(json.loads(text)["command"])


class GestureTimes(unittest.TestCase):
    """Gestures with explicit times (LONG_PRESS_S 0.7, MULTI_PRESS_S 0.45, LONG_END_S 30)."""

    def setUp(self):
        mod = agent()
        self.g = mod.Gestures()
        self.assertEqual((self.g.long_s, self.g.multi_s, self.g.long_end_s), (0.7, 0.45, 30.0))

    def test_single_double_triple_are_unchanged(self):
        g = self.g
        for presses, want in ((1, "single"), (2, "double"), (3, "triple"), (4, "triple")):
            t = 100.0 * presses
            for i in range(presses):
                self.assertIsNone(g.press(t + i * 0.2))
                self.assertIsNone(g.release(t + i * 0.2 + 0.1))
            self.assertIsNone(g.tick(t + (presses - 1) * 0.2 + 0.1 + 0.3))
            self.assertEqual(g.tick(t + (presses - 1) * 0.2 + 0.1 + 0.45), want)
            self.assertFalse(g.end_owed())

    def test_a_hold_seen_by_tick_ends_at_its_release(self):
        g = self.g
        g.press(0.0)
        self.assertIsNone(g.tick(0.5))
        self.assertEqual(g.tick(0.7), "long")
        self.assertTrue(g.end_owed())
        self.assertIsNone(g.tick(5.0))
        self.assertEqual(g.release(6.0), "long_end")
        self.assertFalse(g.end_owed())
        self.assertIsNone(g.tick(40.0), "a second end, or a single press, after the release")
        self.assertIsNone(g.timeout(40.0))

    def test_a_hold_first_seen_by_release_is_whole(self):
        g = self.g
        g.press(10.0)           # (a press at time 0.0 reads as no press: monotonic time is never 0)
        self.assertEqual(g.release(10.9), "long_whole")
        self.assertFalse(g.end_owed())
        self.assertIsNone(g.tick(10.95))
        self.assertIsNone(g.tick(41.0), "tick() sent an end for a hold that was already whole")
        self.assertIsNone(g.timeout(41.0))

    def test_a_hold_with_no_release_ends_after_long_end_s(self):
        g = self.g
        g.press(0.0)
        self.assertEqual(g.tick(0.7), "long")
        self.assertAlmostEqual(g.timeout(0.7), 30.0, places=6)
        self.assertIsNone(g.tick(30.5))
        self.assertEqual(g.tick(30.7), "long_end")
        self.assertFalse(g.end_owed())
        self.assertIsNone(g.tick(31.0))
        # The release that comes at last is swallowed: no second end, no single press.
        self.assertIsNone(g.release(45.0))
        self.assertIsNone(g.tick(46.0))
        self.assertIsNone(g.timeout(46.0))

    def test_a_lost_release_is_ended_by_the_next_press(self):
        g = self.g
        g.press(0.0)
        self.assertEqual(g.tick(0.7), "long")
        self.assertEqual(g.press(5.0), "long_end")
        self.assertFalse(g.end_owed())
        self.assertIsNone(g.release(5.1))
        self.assertEqual(g.tick(5.6), "single", "the press after the lost release did not count")

    def test_a_lost_release_after_the_timeout_end(self):
        g = self.g
        g.press(0.0)
        self.assertEqual(g.tick(0.7), "long")
        self.assertEqual(g.tick(30.7), "long_end")
        self.assertIsNone(g.press(40.0), "a second end")
        self.assertIsNone(g.release(40.1))
        self.assertEqual(g.tick(40.6), "single")

    def test_every_gesture_has_a_command(self):
        """Every value Gestures can return is one fire_gesture() knows."""
        mod = agent()
        self.assertEqual(set(mod.GESTURE_COMMANDS), {"single", "double", "triple", "long"})
        self.assertEqual(mod.LONG_END_COMMAND, END)
        self.assertEqual(mod.GESTURE_COMMANDS["long"], START)
        returned = set()
        for node in ast.walk(ast.parse(VA_LEDS.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ClassDef) and node.name == "Gestures":
                for sub in ast.walk(node):
                    if isinstance(sub, ast.Return) and isinstance(sub.value, ast.Constant) and sub.value.value:
                        returned.add(sub.value.value)
                    if isinstance(sub, ast.Return) and isinstance(sub.value, ast.Subscript):
                        returned.update(e.value for e in sub.value.value.elts)
        self.assertEqual(returned, {"single", "double", "triple", "long", "long_end", "long_whole"})


class FireGesture(unittest.TestCase):
    """fire_gesture(): what goes to the assistant, in what order, beside the local action."""

    def setUp(self):
        self.mod = agent()
        self.tmp = Path(tempfile.mkdtemp(dir=_TMP, prefix="va-gestures-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.log = []
        self.ws = FakeWebSocket(self.log)
        for name, value in (("BUTTONS_FILE", str(self.tmp / "buttons.json")),
                            ("start_pairing", lambda: self.log.append("pairing")),
                            ("_hold_end_owed", False)):
            patcher = mock.patch.object(self.mod, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def fire(self, gesture):
        self.log.clear()
        asyncio.run(self.mod.fire_gesture(self.ws, gesture))
        return list(self.log)

    def test_the_default_actions(self):
        """Defaults: single starts listening (R12: also with no wake word, in the assistant),
        double pauses media, triple does nothing, a hold starts Bluetooth pairing."""
        self.assertEqual(self.fire("single"), ["button_single_press", "start_listening"])
        self.assertEqual(self.fire("double"), ["button_double_press", "pause_media_player"])
        self.assertEqual(self.fire("triple"), ["button_triple_press"])
        self.assertEqual(self.fire("long"), [START, "pairing"])

    def test_the_end_alone(self):
        self.assertEqual(self.fire("long_end"), [END])

    def test_a_whole_hold_is_start_action_end(self):
        self.assertEqual(self.fire("long_whole"), [START, "pairing", END])
        (self.tmp / "buttons.json").write_text(json.dumps({"long": "Nothing"}), encoding="utf-8")
        self.assertEqual(self.fire("long_whole"), [START, END])
        (self.tmp / "buttons.json").write_text(json.dumps({"long": "Volume up"}), encoding="utf-8")
        self.assertEqual(self.fire("long"), [START, "volume_up"])
        self.assertEqual(self.fire("long_end"), [END], "the end repeated the local action")

    def test_a_failed_send_does_not_stop_the_end(self):
        class Broken(FakeWebSocket):
            async def send(self, text):
                command = json.loads(text)["command"]
                if command == START:
                    raise OSError("gone")
                self.log.append(command)

        self.log.clear()
        asyncio.run(self.mod.fire_gesture(Broken(self.log), "long_whole"))
        self.assertEqual(self.log, ["pairing", END])


class SocketDevice:
    """os as watch_action_button() uses it, with a socket pair for the input device: open()
    gives the reading end's descriptor (a socket, which every selector loop can watch),
    read() reads it (BlockingIOError when it is empty) and close() counts. Anything else
    is the real os."""

    O_RDONLY = os.O_RDONLY
    O_NONBLOCK = getattr(os, "O_NONBLOCK", 0)

    def __init__(self):
        self.reader, self.writer = socket.socketpair()
        self.reader.setblocking(False)
        self.closed = 0

    def __getattr__(self, name):
        return getattr(os, name)

    def open(self, path, flags, *args):
        return self.reader.fileno()

    def read(self, fd, size):
        return self.reader.recv(size)

    def close(self, fd):
        self.closed += 1

    def shut(self):
        self.reader.close()
        self.writer.close()


class WatchActionButton(unittest.TestCase):
    """watch_action_button() on a real selector loop, reading input events (struct
    input_event, as the kernel writes them) from a socket that stands in for the keypad:
    the finally sends the end of a hold still open, and nothing more when the release
    already ended it."""

    def setUp(self):
        self.mod = agent()
        self.tmp = Path(tempfile.mkdtemp(dir=_TMP, prefix="va-gestures-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.device = SocketDevice()
        self.addCleanup(self.device.shut)
        self.log = []
        real = self.mod.Gestures
        for name, value in (("find_input_device", lambda name: "keypad"),
                            ("os", self.device),
                            ("BUTTONS_FILE", str(self.tmp / "buttons.json")),
                            ("start_pairing", lambda: self.log.append("pairing")),
                            ("Gestures", lambda: real(long_s=0.05, multi_s=0.05, long_end_s=30.0)),
                            ("_hold_end_owed", False)):
            patcher = mock.patch.object(self.mod, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def event(self, value):
        fmt = "@llHHi" if struct.calcsize("@llHHi") == 24 else "@iiHHi"
        return struct.pack(fmt, 0, 0, 1, self.mod.KEY_ASSISTANT, value)

    async def until(self, predicate, timeout=3.0):
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while loop.time() < deadline:
            if predicate():
                return True
            await asyncio.sleep(0.01)
        return predicate()

    async def watch(self, release):
        task = asyncio.create_task(self.mod.watch_action_button(FakeWebSocket(self.log)))
        await asyncio.sleep(0.05)
        self.device.writer.sendall(self.event(1))
        self.assertTrue(await self.until(lambda: START in self.log), "the hold's start was not sent")
        if release:
            self.device.writer.sendall(self.event(0))
            self.assertTrue(await self.until(lambda: END in self.log), "the release sent no end")
        await asyncio.sleep(0.1)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        return list(self.log)

    def run_watch(self, release):
        if sys.platform == "win32":
            return asyncio.run(self.watch(release), loop_factory=asyncio.SelectorEventLoop)
        return asyncio.run(self.watch(release))

    def test_the_finally_ends_an_open_hold(self):
        self.assertEqual(self.run_watch(release=False), [START, "pairing", END])
        self.assertEqual(self.device.closed, 1)

    def test_no_second_end_after_the_release(self):
        self.assertEqual(self.run_watch(release=True), [START, "pairing", END])
        self.assertEqual(self.device.closed, 1)


class Link:
    """One connection of the peripheral transport as run() uses it: what the agent sends is
    recorded; drop() ends it as a dropped link does (the agent's `async for` ends with an
    error). Leaving `async with` closes it, and a send on a closed link fails, as on the real
    transport."""

    def __init__(self):
        self.log = []
        self.closed = False
        self._dropped = asyncio.Event()

    def drop(self):
        self._dropped.set()

    async def send(self, text):
        if self.closed:
            raise ConnectionError("the link is closed")
        self.log.append(json.loads(text)["command"])

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        self.closed = True
        return False

    def __aiter__(self):
        return self

    async def __anext__(self):
        await self._dropped.wait()
        raise ConnectionError("the link dropped")


class FakeRing:
    """What run() uses of Ring, doing nothing."""

    def __init__(self):
        self.volume = types.SimpleNamespace(connect=lambda: None)
        self.sync = types.SimpleNamespace(reset=lambda *args, **kwargs: None)
        self.ducker = types.SimpleNamespace(saved=None, restore=lambda: None)
        self._duck_queued = False

    def light_state(self):
        return {}

    def push_brightness(self):
        pass

    def event(self, name, data):
        pass

    def _clear(self):
        pass

    def _duck_async(self, work):
        pass


class OwedEndAcrossALink(unittest.TestCase):
    """run() in the agent's own order: when the link drops, `async with connect_peripheral()`
    closes it and only then does run()'s finally cancel the watchers, so the end that
    watch_action_button's finally sends for an open hold goes into a closed link. That end is
    owed and goes out once, at the start of the next connection (after registrations_done,
    before any watcher runs); a hold that was ended on its own link owes nothing. The keypad
    is WatchActionButton's socket; the other watchers idle."""

    event = WatchActionButton.event
    until = WatchActionButton.until

    def setUp(self):
        WatchActionButton.setUp(self)
        self.links = []

        async def idle(*args, **kwargs):
            await asyncio.Event().wait()

        for name in ("watch_hardware_mute", "watch_ambient_light", "watch_device_volume", "watch_ring_config",
                     "watch_wake_direction", "watch_mic_profile", "watch_settings", "watch_duck_timeout",
                     "watch_update"):
            patcher = mock.patch.object(self.mod, name, idle)
            patcher.start()
            self.addCleanup(patcher.stop)
        for name, value in (("Ring", FakeRing), ("PERIPHERAL_RETRY_S", 0.05), ("settings_stamp", lambda: 0),
                            ("build_registrations", lambda: []), ("read_hw_muted", lambda: False),
                            ("read_headphones", lambda: None), ("ring_effects", lambda: []),
                            ("read_update_state", lambda: None)):
            patcher = mock.patch.object(self.mod, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

        def connect():
            self.links.append(Link())
            return self.links[-1]

        package = types.ModuleType("linux_voice_assistant")
        transport = types.ModuleType("linux_voice_assistant.peripheral_transport")
        transport.connect = connect
        package.peripheral_transport = transport
        modules = mock.patch.dict(sys.modules, {"linux_voice_assistant": package,
                                                "linux_voice_assistant.peripheral_transport": transport})
        modules.start()
        self.addCleanup(modules.stop)

    async def connected(self, count):
        self.assertTrue(await self.until(lambda: len(self.links) == count
                                         and "registrations_done" in self.links[-1].log),
                        "connection %d was not made" % count)
        await asyncio.sleep(0.1)          # the watchers are running

    async def drops(self, release):
        agent = asyncio.create_task(self.mod.run())
        try:
            await self.connected(1)
            self.device.writer.sendall(self.event(1))
            self.assertTrue(await self.until(lambda: START in self.links[0].log), "the hold's start was not sent")
            if release:
                self.device.writer.sendall(self.event(0))
                self.assertTrue(await self.until(lambda: END in self.links[0].log), "the release sent no end")
            self.links[0].drop()          # the link drops (the button still held, or already up)
            await self.connected(2)
            self.links[1].drop()
            await self.connected(3)
        finally:
            agent.cancel()
            try:
                await agent
            except asyncio.CancelledError:
                pass
        return [list(link.log) for link in self.links]

    def run_drops(self, release):
        if sys.platform == "win32":
            return asyncio.run(self.drops(release), loop_factory=asyncio.SelectorEventLoop)
        return asyncio.run(self.drops(release))

    def test_an_end_lost_with_the_link_is_sent_once_on_the_next(self):
        first, second, third = self.run_drops(release=False)
        self.assertEqual(first, ["light_state", "registrations_done", START], "the closed link took an end")
        self.assertEqual(second, ["light_state", "registrations_done", END], "the owed end was not sent first")
        self.assertEqual(third, ["light_state", "registrations_done"], "the owed end was sent twice")
        self.assertEqual(self.log, ["pairing"])
        self.assertFalse(self.mod._hold_end_owed)

    def test_a_hold_ended_on_its_link_owes_nothing(self):
        first, second, third = self.run_drops(release=True)
        self.assertEqual(first, ["light_state", "registrations_done", START, END])
        self.assertEqual(second, ["light_state", "registrations_done"], "an end was sent for a hold already ended")
        self.assertEqual(third, ["light_state", "registrations_done"])
        self.assertFalse(self.mod._hold_end_owed)


class Contract(unittest.TestCase):
    """By reading the code: the button commands the agent sends are the ones
    lva-src/peripheral_api.py accepts (button_long_press is gone), and the
    event types lva-src/entity.py lists are the five of HA-5."""

    def lva_commands(self):
        tree = ast.parse((DEVICE / "lva-src" / "peripheral_api.py").read_text(encoding="utf-8"))
        cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "LVACommand")
        return {node.value.value for node in cls.body
                if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant)}

    def test_the_commands_match(self):
        mod = agent()
        sent = set(mod.GESTURE_COMMANDS.values()) | {mod.LONG_END_COMMAND}
        accepted = {c for c in self.lva_commands() if c.startswith("button_")}
        self.assertEqual(sent, accepted)
        self.assertNotIn("button_long_press", accepted)

    def test_the_event_types(self):
        tree = ast.parse((DEVICE / "lva-src" / "entity.py").read_text(encoding="utf-8"))
        cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "ButtonEventSensorEntity")
        lists = [ast.literal_eval(node.value) for node in ast.walk(cls)
                 if isinstance(node, ast.Assign) and any(ast.unparse(t) == "self.event_types" for t in node.targets)]
        self.assertEqual(lists, [["single_press", "double_press", "triple_press", "long_press_start", "long_press_end"]])
        handled = (DEVICE / "lva-src" / "peripheral_api.py").read_text(encoding="utf-8")
        for event_type in lists[0]:
            self.assertIn('update_state("%s")' % event_type, handled)


if __name__ == "__main__":
    unittest.main()
