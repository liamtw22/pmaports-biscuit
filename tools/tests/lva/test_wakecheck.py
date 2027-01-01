#!/usr/bin/env python3
"""HA-4: the wake word check ("Second-verification", upstream #549) in the port's
satellite and voice pipelines, on linux-voice-assistant v2.2.1 (device-amazon-biscuit
lva-src: satellite.py, pipeline_standard.py, pipeline_wake_word_verification.py,
wake_word_audio.py). Spec 3.15 of the tranche 2 specification and contracts 2-7 of the
wakecheck lane.

The merged package is built and the server cases are run the way test_api_hardening.py
does it (this file imports its harness from the same folder): a real
VoiceSatelliteProtocol serves a plain ESPHome client on 127.0.0.1 that plays Home
Assistant (subscribes to the voice assistant with the flags it wants, sends the voice
events). What the satellite sends is read as the bytes of the messages, the peripheral
agent is a recorder, the players record ducking in order, the verdict and idle timers of
the verifying pipeline are fakes that fire when the case says so, and the run
watchdog's clock is moved by hand. The microphone is the case: blocks of a known
pattern are given to satellite.pipeline.handle_audio() as __main__'s process_audio()
does, then the wake word to satellite.pipeline.wakeup().

Run from the repository root with the interpreter of the test venv (aioesphomeapi
46.33.0, see test_api_hardening.py), LVA_UPSTREAM naming a v2.2.1 tree (or the voice
bundle tarball rebuilt for v2.2.1):

    python3 -I -B tools/tests/lva/test_wakecheck.py -v

Every case prints PASS, FAIL or SKIP with its name, beside unittest's report.
"""

import asyncio
import importlib.util
import logging
import os
import re
import struct
import sys
import threading
import types
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent


def _load_harness():
    """tools/tests/lva/test_api_hardening.py as a module (it is also a script, and -I keeps this folder off sys.path)."""
    name = "biscuit_test_api_hardening"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, HERE / "test_api_hardening.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


H = _load_harness()
DEV = H.DEV
HA, OTHER = H.HA, H.OTHER

BLOCK = 1280                      # bytes of one block of 16 kHz mono S16LE: 40 ms
SECOND = 32000                    # bytes of one second
PRE_ROLL = 48000                  # bytes of 1.5 s, one channel
FLAG_WAKE_WORD_AUDIO = 8          # VoiceAssistantSubscriptionFlag.WAKE_WORD_AUDIO
FLAG_API_AUDIO = 4

# ---------------------------------------------------------------------------
# Opening a file for writing, seen by Python's audit hook (a hook cannot be removed: it is
# inert unless a case switches it on)
# ---------------------------------------------------------------------------

_WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_TRUNC
_AUDIT = {"on": False, "opened": []}


def _audit_hook(event, args):
    if _AUDIT["on"] and event == "open":
        path, mode, flags = args
        writing = (isinstance(mode, str) and any(c in mode for c in "wax+")) or \
                  (isinstance(flags, int) and flags & _WRITE_FLAGS)
        if writing:
            _AUDIT["opened"].append((str(path), mode, flags))


sys.addaudithook(_audit_hook)


def block(index: int, channel: int = 0, size: int = BLOCK) -> bytes:
    """A block that no other block equals: every sample is a number of the block and the channel."""
    value = (index * 37 + channel * 11 + 5) % 30000 + 1
    return struct.pack("<h", value) * (size // 2)


def blocks(first: int, count: int, channel: int = 0, size: int = BLOCK):
    return [block(first + i, channel, size) for i in range(count)]


class FakeTimer:
    """Stand-in for threading.Timer in the verifying pipeline: records, never starts a thread, fires on demand."""

    created = []

    def __init__(self, interval, function, args=None, kwargs=None):
        self.interval, self.function = interval, function
        self.args, self.kwargs = args or (), kwargs or {}
        self.daemon = False
        self.started = False
        self.cancelled = False
        self.fired = 0
        FakeTimer.created.append(self)

    def start(self):
        self.started = True

    def cancel(self):
        self.cancelled = True

    def fire(self, force=False):
        """Runs the function. A cancelled timer does not run (force=True: it had woken up before cancel() came)."""
        if self.cancelled and not force:
            return
        self.fired += 1
        self.function(*self.args, **self.kwargs)


class LogCapture(logging.Handler):
    """Every log record of every logger at DEBUG, formatted as it would be written."""

    def __init__(self):
        super().__init__(logging.DEBUG)
        self.lines = []

    def emit(self, record):
        try:
            self.lines.append(record.getMessage())
        except Exception:  # noqa: BLE001 - a bad format string is a finding of its own
            self.lines.append(f"<unformattable {record.msg!r} {record.args!r}>")


class WakeCheckCase(H.ServerCase):
    """A role holder (Home Assistant on 127.0.0.1) that the cases drive; the base of the cases below."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        L = self.L
        self.pb = L.pb
        self.kind = L.esphome.VoiceAssistantEventType
        self.event = L.event
        self.music = H.DuckOrderPlayer()
        self.alarm = H.DuckOrderPlayer()
        self.state.music_player, self.state.alarm_player = self.music, self.alarm
        self.state.continue_conversation_delay = 0.02
        self.clock = H.FakeClock(1000.0)
        self.standard_mod = sys.modules["linux_voice_assistant.pipeline.standard"]
        self.verifying_mod = sys.modules["linux_voice_assistant.pipeline.wake_word_verification"]
        FakeTimer.created = []
        self.timers = FakeTimer.created
        fake_threading = types.SimpleNamespace(Lock=threading.Lock, Timer=FakeTimer)
        for target, name, value in ((self.verifying_mod, "threading", fake_threading),
                                    (self.standard_mod, "_run_clock", self.clock),
                                    (L.sat, "RUN_WATCHDOG_INTERVAL_S", 3600.0)):
            patcher = mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.word = types.SimpleNamespace(wake_word="Okay Nabu", id="okay_nabu")
        self.state.available_wake_words = {
            "okay_nabu": L.models.AvailableWakeWord(
                id="okay_nabu", type=L.models.WakeWordType.MICRO_WAKE_WORD, wake_word="Okay Nabu",
                trained_languages=[], wake_word_path=self.tmp / "okay_nabu.json")}
        self.fed = []

    # -- the voice client ---------------------------------------------------

    async def voice_client(self, flags=FLAG_WAKE_WORD_AUDIO | FLAG_API_AUDIO, source=HA, choose="Second-verification"):
        """Home Assistant: connects, subscribes to the voice assistant with the flags (None: not at all), and
        chooses the voice pipeline in the select (None: leaves the default)."""
        client = await self.raw(source)
        if flags is not None:
            client.send(self.pb.SubscribeVoiceAssistantRequest(subscribe=True, flags=flags), self.pb.PingRequest())
            await client.wait_for(self.pb.PingResponse)
        if choose is not None:
            self.choose(choose)
        return client

    def choose(self, name):
        """The select 'Voice pipeline' as Home Assistant sets it (the entity's own handler, the same call the wire makes)."""
        entity = self.state.voice_pipeline_entity
        self.assertIsNotNone(entity, "no select 'Voice pipeline'")
        list(entity.handle_message(self.pb.SelectCommandRequest(key=entity.key, state=name)))

    async def subscribe(self, client, flags, subscribe=True):
        client.received.clear()
        client.send(self.pb.SubscribeVoiceAssistantRequest(subscribe=subscribe, flags=flags), self.pb.PingRequest())
        await client.wait_for(self.pb.PingResponse)

    def sat(self):
        satellite = self.holder()
        self.assertIsNotNone(satellite, "no connection holds the voice role")
        return satellite

    def spy(self, satellite):
        """The messages the satellite sends, one list per send_messages() call, in order (the real call still happens)."""
        calls = []
        real = satellite.send_messages

        def record(msgs):
            msgs = list(msgs)
            calls.append(msgs)
            real(msgs)

        satellite.send_messages = record
        self.addCleanup(vars(satellite).pop, "send_messages", None)
        return calls

    @staticmethod
    def requests(calls):
        return [m for call in calls for m in call if isinstance(m, H.lva().pb.VoiceAssistantRequest)]

    def names(self):
        """The peripheral events so far, by name."""
        return [getattr(e, "value", e) for e, _ in self.state.peripheral_api.events]

    def feed(self, satellite, channel_blocks, data2=True):
        """Gives blocks to the pipeline as process_audio() does: data2 the same command-path bytes (the Echo) unless
        data2 is False (None) or a list of its own."""
        for index, data in enumerate(channel_blocks):
            if data2 is True:
                second = data
            elif data2 is False:
                second = None
            else:
                second = data2[index]
            self.fed.append((data, second))
            satellite.pipeline.handle_audio(data, second)

    async def ha_event(self, client, kind, data=None):
        """One voice event of Home Assistant, handled before this returns."""
        pb = self.pb
        client.received.clear()
        client.send(pb.VoiceAssistantEventResponse(
            event_type=kind, data=[pb.VoiceAssistantEventData(name=k, value=v) for k, v in (data or {}).items()]),
            pb.PingRequest())
        await client.wait_for(pb.PingResponse)

    def detection(self, score=0.93, cutoff=0.7):
        return self.L.models.DetectionResult(wake_word_id="okay_nabu", slot=0, score=score, threshold=cutoff)

    async def verified_run(self, data2=True, count=75, first=0):
        """Second-verification chosen, flag 8, `count` blocks and a detection on the last. Returns (client, satellite, calls)."""
        client = await self.voice_client()
        satellite = self.sat()
        calls = self.spy(satellite)
        self.feed(satellite, blocks(first, count), data2=data2)
        satellite.pipeline.wakeup(self.word, self.detection())
        return client, satellite, calls

    def verifying(self, satellite):
        return satellite._verification_pipeline

    def pre_roll(self, satellite):
        """(bytes of data, bytes of data2) the verifying pipeline keeps."""
        chunks = self.verifying(satellite)._wake_word_audio
        return sum(len(c.data) for c in chunks), sum(len(c.data2) for c in chunks)


def _pre_roll_of(call):
    """The audio of the send_messages() call that carries a verified run's start: (request, [audio messages])."""
    return call[0], call[1:]


class OffByDefault(WakeCheckCase):
    """Cases 1 and 2: the check is off unless the owner chooses it, and off is today's behaviour."""

    def test_01_a_fresh_preferences_file_is_standard(self):
        models = self.L.models
        self.assertEqual(models.Preferences().voice_pipeline, "standard")
        self.assertEqual(models.Preferences.from_dict({}).voice_pipeline, "standard")
        path = self.tmp / "fresh.json"
        path.write_text("{}", encoding="utf-8")
        import json
        self.assertEqual(models.Preferences.from_dict(json.loads(path.read_text(encoding="utf-8"))).voice_pipeline, "standard")
        self.assertEqual(self.state.voice_pipeline, "standard")
        self.assertEqual(self.state.preferences.voice_pipeline, "standard")
        choice = sys.modules["linux_voice_assistant.pipeline.choice"]
        self.assertEqual(choice.stored_pipeline_choice(self.state.preferences.voice_pipeline, None),
                         choice.PipelineChoice.STANDARD)

    async def test_01_the_select_shows_standard_and_the_sensor_agrees(self):
        await self.voice_client(flags=FLAG_WAKE_WORD_AUDIO | FLAG_API_AUDIO, choose=None)
        satellite = self.sat()
        entity = self.state.voice_pipeline_entity
        self.assertEqual(entity.options, ["Standard", "Second-verification", "Incubator"])
        [answer] = [m for m in entity.handle_message(self.pb.SubscribeHomeAssistantStatesRequest())]
        self.assertEqual(answer.state, "Standard")
        sensor = self.state.active_voice_pipeline_entity
        [shown] = [m for m in sensor.handle_message(self.pb.SubscribeHomeAssistantStatesRequest())]
        self.assertEqual(shown.state, "Standard")
        # Home Assistant asks for wake word audio, but nothing is chosen: the standard pipeline runs.
        self.assertIs(satellite.pipeline, satellite._standard_pipeline)
        self.assertFalse(satellite.wake_word_audio_active)

    def test_01_the_init_script_does_not_pass_the_switch(self):
        """Contract 3: the init script passes no --voice-pipeline (it would overwrite Home Assistant's choice at every start)."""
        text = (DEV / "biscuit-voice-assistant.initd").read_text(encoding="utf-8")
        code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
        self.assertNotIn("voice-pipeline", code)
        self.assertNotIn("VOICE_PIPELINE", code)

    async def test_01_the_choice_is_stored_and_survives(self):
        await self.voice_client(choose="Second-verification")
        self.assertEqual(self.state.voice_pipeline, "second_verification")
        import json
        self.assertEqual(json.loads(self.state.preferences_path.read_text(encoding="utf-8"))["voice_pipeline"],
                         "second_verification")
        self.choose("Standard")
        self.assertEqual(self.state.voice_pipeline, "standard")

    async def test_02_standard_wake_run_is_what_9d8f024_sent(self):
        """With Standard chosen the start request is exactly the bytes 9d8f024's satellite sent (satellite.py:2087-2088 there)
        and the audio messages are the ones it sent for the same blocks; Home Assistant's flag 8 changes nothing."""
        pb = self.pb
        await self.voice_client(flags=FLAG_WAKE_WORD_AUDIO | FLAG_API_AUDIO, choose="Standard")
        satellite = self.sat()
        calls = self.spy(satellite)
        before = blocks(0, 60)
        self.feed(satellite, before)
        self.assertEqual(self.pre_roll(satellite), (0, 0), "a pre-roll is kept with Standard chosen")
        self.assertIs(satellite.pipeline, satellite._standard_pipeline)
        satellite.pipeline.wakeup(self.word, self.detection())
        self.assertTrue(await H.until(lambda: self.requests(calls)), "no start request")
        [request] = self.requests(calls)
        wanted = pb.VoiceAssistantRequest(
            start=True, wake_word_phrase="Okay Nabu",
            audio_settings=pb.VoiceAssistantAudioSettings(noise_suppression_level=0, auto_gain=0, volume_multiplier=1.0))
        self.assertEqual(request.SerializeToString(), wanted.SerializeToString())
        self.assertIn(self.state.wakeup_sound, self.state.tts_player.played, "the wake sound did not play")
        self.assertEqual(self.pre_roll(satellite), (0, 0))
        # The audio of the run: both channels in ONE message with data2, data alone without it.
        live = [block(100, 0), block(101, 1)]
        calls.clear()
        satellite.pipeline.handle_audio(live[0], live[1])
        satellite.pipeline.handle_audio(live[0])
        self.assertEqual([m.SerializeToString() for call in calls for m in call],
                         [pb.VoiceAssistantAudio(data=live[0], data2=live[1]).SerializeToString(),
                          pb.VoiceAssistantAudio(data=live[0]).SerializeToString()])
        self.assertEqual(self.pre_roll(satellite), (0, 0), "a pre-roll is kept while a run streams")
        self.assertEqual(self.names()[:2], ["wake_word_detected", "wake_word_accepted"])
        self.assertNotIn("wake_word_rejected", self.names())

    async def test_02_standard_keeps_no_pre_roll_over_a_long_time(self):
        await self.voice_client(choose="Standard")
        satellite = self.sat()
        self.feed(satellite, blocks(0, 200))
        self.assertEqual(self.pre_roll(satellite), (0, 0))
        self.assertEqual(self.verifying(satellite)._wake_word_audio, ())


class Verified(WakeCheckCase):
    """Cases 3 and 4: Second-verification, a detection with audio before it."""

    async def test_03_accepted_with_two_channels(self):
        pb = self.pb
        client, satellite, calls = await self.verified_run(data2=True)
        self.assertIs(satellite.pipeline, satellite._verification_pipeline)
        self.assertTrue(satellite.wake_word_audio_active)
        # One call carries the request and every buffered message, with no wait for a response.
        [call] = [c for c in calls if any(isinstance(m, pb.VoiceAssistantRequest) for m in c)]
        request, audio = _pre_roll_of(call)
        self.assertIsInstance(request, pb.VoiceAssistantRequest)
        self.assertTrue(request.start)
        self.assertEqual(request.wake_word_phrase, "Okay Nabu")
        self.assertEqual(request.wake_word_id, "okay_nabu")
        self.assertEqual((request.wake_word_audio_bytes, request.wake_word_audio_bytes2), (PRE_ROLL, PRE_ROLL))
        self.assertAlmostEqual(request.wake_word_probability, 0.93, places=5)
        self.assertAlmostEqual(request.wake_word_probability_cutoff, 0.7, places=5)
        self.assertEqual((request.audio_settings.noise_suppression_level, request.audio_settings.auto_gain,
                          request.audio_settings.volume_multiplier), (0, 0, 1.0))
        self.assertTrue(audio, "no buffered audio follows the request")
        self.assertTrue(all(isinstance(m, pb.VoiceAssistantAudio) for m in audio))
        self.assertTrue(all(m.data and m.data2 for m in audio), "a message with an empty channel ends the audio for HA")
        self.assertEqual(sum(len(m.data) for m in audio), PRE_ROLL)
        self.assertEqual(sum(len(m.data2) for m in audio), PRE_ROLL)
        everything = b"".join(d for d, _ in self.fed)
        self.assertEqual(b"".join(m.data for m in audio), everything[-PRE_ROLL:], "the pre-roll is not the last 1.5 s")
        self.assertEqual(b"".join(m.data2 for m in audio), everything[-PRE_ROLL:])
        self.assertLessEqual(max(len(m.data) for m in audio), 2048)
        # On the wire, as Home Assistant reads it.
        self.assertTrue(await H.until(lambda: sum(isinstance(m, pb.VoiceAssistantAudio) for m in client.received) == len(audio)))
        wire = [m for m in client.received if isinstance(m, (pb.VoiceAssistantRequest, pb.VoiceAssistantAudio))]
        self.assertIsInstance(wire[0], pb.VoiceAssistantRequest)
        self.assertEqual(wire[0].wake_word_audio_bytes, PRE_ROLL)
        self.assertEqual(sum(len(m.data) for m in wire[1:]), PRE_ROLL)
        # No wake sound, no ducking, and the verdict is awaited by a 2 s timer.
        self.assertNotIn(self.state.wakeup_sound, self.state.tts_player.played, "the wake sound played")
        self.assertEqual(self.state.tts_player.played, [])
        self.assertEqual((self.music.calls, self.alarm.calls), ([], []), "LVA ducked before the verdict")
        self.assertEqual(self.names(), ["wake_word_detected", "listening"])
        [verdict] = [t for t in self.timers if t.interval == 2.0]
        self.assertTrue(verdict.started and verdict.daemon and not verdict.cancelled)
        # The verdict: accepted.
        await self.ha_event(client, self.kind.VOICE_ASSISTANT_RUN_START)
        await self.ha_event(client, self.kind.VOICE_ASSISTANT_WAKE_WORD_END)
        self.assertEqual(self.names(), ["wake_word_detected", "listening", "wake_word_accepted"])
        self.assertEqual(self.music.calls, [("duck", "conversation")], "LVA's own duck is on the verdict")
        self.assertEqual(self.alarm.calls, [("duck", "conversation")])
        self.assertTrue(verdict.cancelled, "the verdict timer still runs after the verdict")
        self.assertTrue(satellite.pipeline.active)
        # The live audio goes on, one message per block, with no second pre-roll.
        calls.clear()
        self.feed(satellite, [block(500)])
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0].SerializeToString(),
                         pb.VoiceAssistantAudio(data=block(500), data2=block(500)).SerializeToString())

    async def test_03_the_two_channels_keep_their_own_audio(self):
        """With data2 unlike data (a library or a profile that sends two different channels) each channel's pre-roll is its own."""
        pb = self.pb
        client = await self.voice_client()
        satellite = self.sat()
        calls = self.spy(satellite)
        one, two = blocks(0, 60, 0), blocks(0, 60, 1)
        self.feed(satellite, one, data2=two)
        satellite.pipeline.wakeup(self.word, self.detection())
        [call] = [c for c in calls if any(isinstance(m, pb.VoiceAssistantRequest) for m in c)]
        audio = call[1:]
        self.assertEqual(b"".join(m.data for m in audio), b"".join(one)[-PRE_ROLL:])
        self.assertEqual(b"".join(m.data2 for m in audio), b"".join(two)[-PRE_ROLL:])
        self.assertNotEqual(b"".join(m.data for m in audio), b"".join(m.data2 for m in audio))

    async def test_03_one_channel_when_there_is_no_data2(self):
        """Contract 5, the mono rule: channel 0 alone, bytes2 = 0, messages with data only."""
        pb = self.pb
        client, satellite, calls = await self.verified_run(data2=False)
        [call] = [c for c in calls if any(isinstance(m, pb.VoiceAssistantRequest) for m in c)]
        request, audio = _pre_roll_of(call)
        self.assertEqual((request.wake_word_audio_bytes, request.wake_word_audio_bytes2), (PRE_ROLL, 0))
        self.assertEqual(request.wake_word_id, "okay_nabu")
        self.assertTrue(audio)
        self.assertTrue(all(m.data and not m.data2 for m in audio), "a mono message carries data2")
        self.assertTrue(all(len(m.data) <= 2048 for m in audio))
        self.assertEqual(sum(len(m.data) for m in audio), PRE_ROLL)
        self.assertEqual(b"".join(m.data for m in audio), b"".join(d for d, _ in self.fed)[-PRE_ROLL:])
        self.assertNotIn(self.state.wakeup_sound, self.state.tts_player.played)

    async def test_03_the_plain_path_without_buffered_audio(self):
        """Second-verification chosen, flag 8, but nothing in the buffer (a detection with no block before it): the run
        starts as the standard pipeline's does (wake sound, the plain start request, wake_word_accepted at once)."""
        pb = self.pb
        client = await self.voice_client()
        satellite = self.sat()
        calls = self.spy(satellite)
        satellite.pipeline.wakeup(self.word, self.detection())
        self.assertEqual(self.names()[:2], ["wake_word_detected", "wake_word_accepted"])
        self.assertTrue(await H.until(lambda: self.requests(calls)), "no start request")
        [request] = self.requests(calls)
        wanted = pb.VoiceAssistantRequest(
            start=True, wake_word_phrase="Okay Nabu",
            audio_settings=pb.VoiceAssistantAudioSettings(noise_suppression_level=0, auto_gain=0, volume_multiplier=1.0))
        self.assertEqual(request.SerializeToString(), wanted.SerializeToString())
        self.assertIn(self.state.wakeup_sound, self.state.tts_player.played)
        self.assertEqual(self.timers, [], "a verdict timer was started for a run that is not verified")

    async def test_04_only_bytes_up_to_the_detection(self):
        """The pre-roll ends with the block of the detection; blocks after it are live audio, never in the counts."""
        pb = self.pb
        client = await self.voice_client()
        satellite = self.sat()
        calls = self.spy(satellite)
        before = blocks(0, 25)                       # 1.0 s: less than the 1.5 s, all of it is sent
        self.feed(satellite, before)
        satellite.pipeline.wakeup(self.word, self.detection())
        after = blocks(25, 10)
        self.feed(satellite, after)
        [call] = [c for c in calls if any(isinstance(m, pb.VoiceAssistantRequest) for m in c)]
        request, audio = _pre_roll_of(call)
        self.assertEqual((request.wake_word_audio_bytes, request.wake_word_audio_bytes2), (25 * BLOCK, 25 * BLOCK))
        self.assertEqual(b"".join(m.data for m in audio), b"".join(before))
        later = [c for c in calls if c is not call]
        self.assertEqual([c[0].data for c in later], after, "the blocks after the detection are not the live messages")
        self.assertEqual(self.pre_roll(satellite), (0, 0), "audio is kept while a run is active")

    async def test_04_the_detection_block_is_the_last_byte(self):
        pb = self.pb
        client = await self.voice_client()
        satellite = self.sat()
        calls = self.spy(satellite)
        self.feed(satellite, blocks(0, 60))
        marker = block(9999)
        self.feed(satellite, [marker])
        satellite.pipeline.wakeup(self.word, self.detection())
        [call] = [c for c in calls if any(isinstance(m, pb.VoiceAssistantRequest) for m in c)]
        data = b"".join(m.data for m in call[1:])
        self.assertTrue(data.endswith(marker))
        self.assertEqual(len(data), PRE_ROLL)


class Verdicts(WakeCheckCase):
    """Cases 5 and 6: rejected, and no verdict."""

    async def test_05_rejected(self):
        pb = self.pb
        client, satellite, calls = await self.verified_run()
        [verdict] = [t for t in self.timers if t.interval == 2.0]
        await self.ha_event(client, self.kind.VOICE_ASSISTANT_RUN_START)
        await self.ha_event(client, self.kind.VOICE_ASSISTANT_WAKE_WORD_REJECTED)
        self.assertEqual(self.names(), ["wake_word_detected", "listening", "wake_word_rejected", "idle"])
        self.assertTrue(verdict.cancelled)
        self.assertFalse(satellite.pipeline.active)
        self.assertEqual((self.music.calls, self.alarm.calls), ([], []), "LVA ducked for a rejected wake word")
        # Streaming stops: a block now goes nowhere.
        calls.clear()
        self.feed(satellite, [block(700)])
        self.assertEqual([m for c in calls for m in c if isinstance(m, pb.VoiceAssistantAudio)
                          and m.data == block(700)], [], "audio streamed after the rejection")
        self.assertFalse(satellite._verification_pipeline._is_streaming_audio)
        # HA's RUN_END after it: no pipeline-ended sound, no second idle.
        await self.ha_event(client, self.kind.VOICE_ASSISTANT_RUN_END)
        self.assertNotIn(self.state.pipeline_ended_sound, self.state.tts_player.played)
        self.assertEqual(self.names().count("idle"), 1, self.names())
        self.assertEqual(self.names(), ["wake_word_detected", "listening", "wake_word_rejected", "idle"])
        self.assertEqual((self.music.calls, self.alarm.calls), ([], []))
        self.assertNotIn("wake_word_accepted", self.names())

    async def test_05_a_rejection_nobody_waits_for_is_ignored(self):
        """WAKE_WORD_REJECTED for a run that waited for no verdict (a button run, the standard pipeline) changes nothing."""
        client = await self.voice_client()
        satellite = self.sat()
        satellite.pipeline.start_listening()
        self.assertTrue(await H.until(lambda: "listening" in self.names()), "the button run did not start listening")
        names = list(self.names())
        await self.ha_event(client, self.kind.VOICE_ASSISTANT_RUN_START)
        await self.ha_event(client, self.kind.VOICE_ASSISTANT_WAKE_WORD_REJECTED)
        self.assertNotIn("wake_word_rejected", self.names())
        self.assertTrue(satellite.pipeline.active)
        self.assertEqual(self.names(), names)

    async def verified_without_verdict(self):
        client, satellite, calls = await self.verified_run()
        await self.ha_event(client, self.kind.VOICE_ASSISTANT_RUN_START)
        [verdict] = [t for t in self.timers if t.interval == 2.0]
        return client, satellite, calls, verdict

    def stops(self, calls):
        return [r for r in self.requests(calls) if not r.start]

    async def test_06_no_verdict_ends_the_run(self):
        pb = self.pb
        client, satellite, calls, verdict = await self.verified_without_verdict()
        self.assertEqual(self.stops(calls), [])
        verdict.fire()
        stops = self.stops(calls)
        self.assertEqual(len(stops), 1, "no stop request after the verdict timeout")
        self.assertEqual(stops[0].SerializeToString(), pb.VoiceAssistantRequest(start=False).SerializeToString())
        self.assertEqual(self.names(), ["wake_word_detected", "listening", "pipeline_error"])
        self.assertTrue(satellite.pipeline.active, "the error is shown before the run is over")
        [idle] = [t for t in self.timers if t.interval == 1.0]
        idle.fire()
        self.assertEqual(self.names(), ["wake_word_detected", "listening", "pipeline_error", "idle"])
        self.assertFalse(satellite.pipeline.active)
        self.assertFalse(satellite._verification_pipeline._is_streaming_audio)
        # A late verdict changes nothing.
        before = (list(self.state.peripheral_api.events), list(self.music.calls), list(self.alarm.calls),
                  list(self.state.tts_player.played), len(self.stops(calls)))
        for kind in (self.kind.VOICE_ASSISTANT_WAKE_WORD_END, self.kind.VOICE_ASSISTANT_WAKE_WORD_REJECTED):
            await self.ha_event(client, kind)
            after = (list(self.state.peripheral_api.events), list(self.music.calls), list(self.alarm.calls),
                     list(self.state.tts_player.played), len(self.stops(calls)))
            self.assertEqual(after, before, f"a late {kind.name} changed something")
        self.assertFalse(satellite.pipeline.active)
        self.assertEqual(self.names().count("idle"), 1)

    async def test_06_the_timer_that_fires_twice_ends_the_run_once(self):
        client, satellite, calls, verdict = await self.verified_without_verdict()
        verdict.fire()
        verdict.fire(force=True)          # a second fire of the same timer
        self.assertEqual(len(self.stops(calls)), 1)
        self.assertEqual(self.names().count("pipeline_error"), 1)

    async def test_06_a_verdict_in_time_beats_the_timer(self):
        client, satellite, calls, verdict = await self.verified_without_verdict()
        await self.ha_event(client, self.kind.VOICE_ASSISTANT_WAKE_WORD_END)
        verdict.fire(force=True)          # the timer had woken up as the verdict came
        self.assertEqual(self.stops(calls), [], "the run was aborted after it was accepted")
        self.assertNotIn("pipeline_error", self.names())
        self.assertTrue(satellite.pipeline.active)

    async def test_06_a_stop_during_the_wait_aborts_the_run(self):
        client, satellite, calls, verdict = await self.verified_without_verdict()
        satellite.pipeline.stop_listening()
        self.assertTrue(verdict.cancelled)
        self.assertEqual(len(self.stops(calls)), 1)
        # The stop ends with the pipeline-ended sound, which keeps the run flag until it has played.
        self.assertTrue(await H.until(lambda: not satellite.pipeline.active), "the stopped run stayed")
        verdict.fire(force=True)
        self.assertEqual(len(self.stops(calls)), 1, "the timer ended a run that a stop had ended")
        self.assertEqual(self.names().count("pipeline_error"), 0)

    async def test_07_the_watchdog_counts_the_wait_as_a_run(self):
        """CS3: the verdict wait is a watched run; a watchdog that finds it stalled (the timer never fired) ends it once,
        and the timer, fired afterwards, is a no-op."""
        client, satellite, calls, verdict = await self.verified_without_verdict()
        pipeline = satellite._verification_pipeline
        self.assertEqual(pipeline._run_deadline, self.clock.now + 120.0, "the wait is not a watched run")
        self.clock.now += 119
        satellite._check_run_stall()
        self.assertTrue(satellite.pipeline.active, "ended before run_stall_seconds")
        self.clock.now += 2
        satellite._check_run_stall()
        self.assertFalse(satellite.pipeline.active, "the watchdog did not end the run")
        self.assertEqual(len(self.stops(calls)), 1)
        self.assertEqual(self.names(), ["wake_word_detected", "listening", "idle"])
        self.assertTrue(verdict.cancelled, "the watchdog left the verdict timer running")
        # The timer had woken up as the watchdog took the lock: it ends nothing.
        verdict.fire(force=True)
        self.assertEqual(len(self.stops(calls)), 1, "the timer ended the run the watchdog had ended")
        self.assertEqual(self.names(), ["wake_word_detected", "listening", "idle"])
        self.assertEqual([t for t in self.timers if t.interval == 1.0], [], "an idle timer was started")
        self.assertFalse(satellite.pipeline.active)
        # And a second check finds nothing to end.
        self.clock.now += 500
        satellite._check_run_stall()
        self.assertEqual(len(self.stops(calls)), 1)
        self.assertEqual(self.names().count("idle"), 1)

    async def test_07_the_timer_first_then_the_watchdog(self):
        client, satellite, calls, verdict = await self.verified_without_verdict()
        verdict.fire()
        self.assertEqual(len(self.stops(calls)), 1)
        # The error is shown: the watchdog, even far past its deadline, leaves that run to the timer.
        self.clock.now += 1000
        satellite._check_run_stall()
        self.assertEqual(len(self.stops(calls)), 1, "the watchdog ended a run the timer was ending")
        self.assertEqual(self.names(), ["wake_word_detected", "listening", "pipeline_error"])
        [idle] = [t for t in self.timers if t.interval == 1.0]
        idle.fire()
        self.assertEqual(self.names(), ["wake_word_detected", "listening", "pipeline_error", "idle"])
        self.clock.now += 1000
        satellite._check_run_stall()
        self.assertEqual(len(self.stops(calls)), 1)
        self.assertEqual(self.names().count("idle"), 1)
        self.assertFalse(satellite.pipeline.active)

    async def test_07_the_timer_fires_while_the_watchdog_checks(self):
        """The race itself: the watchdog has read the deadline and is asking whether a reply plays when the verdict
        timer fires and ends the run. The watchdog finds the run taken and ends nothing: one stop, one error, one idle."""
        client, satellite, calls, verdict = await self.verified_without_verdict()
        idle_before = self.names().count("idle")
        self.state.tts_player = H.StepWhenAsked(verdict.fire)
        self.clock.now += 121
        satellite._check_run_stall()
        self.assertEqual(len(self.stops(calls)), 1, "the watchdog and the timer both ended the run")
        self.assertEqual(self.names(), ["wake_word_detected", "listening", "pipeline_error"])
        [idle] = [t for t in self.timers if t.interval == 1.0]
        idle.fire()
        self.assertEqual(self.names().count("idle"), idle_before + 1)
        self.assertEqual(len(self.stops(calls)), 1)
        self.assertFalse(satellite.pipeline.active)

    async def test_07_the_watchdog_ends_the_run_while_the_timer_waits_on_the_lock(self):
        """The other order: the timer has woken (its function runs after the watchdog took the timer): it ends nothing."""
        client, satellite, calls, verdict = await self.verified_without_verdict()
        self.clock.now += 121
        satellite._check_run_stall()
        self.assertEqual(len(self.stops(calls)), 1)
        events = list(self.names())
        verdict.fire(force=True)
        self.assertEqual(list(self.names()), events)
        self.assertEqual(len(self.stops(calls)), 1)

    async def test_07_a_new_run_after_either_end_is_its_own(self):
        """After the timer's end a wake word starts a run the old end does not touch, and the old idle timer ends nothing."""
        client, satellite, calls, verdict = await self.verified_without_verdict()
        verdict.fire()
        [idle] = [t for t in self.timers if t.interval == 1.0]
        satellite.pipeline.stop_listening()               # a stop during the error takes the end over
        events = list(self.names())
        idle.fire()
        self.assertEqual(self.names(), events, "the idle step ran for a run a stop had ended")

    async def test_07_a_disconnect_during_the_error_takes_the_end_over(self):
        """DEFECT (M1, pipeline_wake_word_verification.py:504-517 against :779-787): the idle step of a verdict timeout says in
        its comment that a stop or a reset during the error took the end of the run over, and nothing is left to do. A stop
        does (stop_listening clears _verdict_ending); reset() does not, so when the connection is lost during the second the
        error is shown, the idle timer still runs: it emits `idle` after `disconnected` (the ring leaves its no-connection
        state for idle although Home Assistant is gone). Expected: no idle after the disconnect."""
        client, satellite, calls, verdict = await self.verified_without_verdict()
        verdict.fire()
        [idle] = [t for t in self.timers if t.interval == 1.0]
        self.assertEqual(self.names()[-1], "pipeline_error")
        client.close()
        self.assertTrue(await H.until(lambda: not self.state.connections), "the connection did not end")
        self.assertTrue(await H.until(lambda: "disconnected" in self.names()), self.names())
        shown = list(self.names())
        idle.fire()
        self.assertEqual(self.names(), shown, "idle was emitted after disconnected, by the idle step of a run a reset had ended")

    async def test_07_the_standard_pipelines_watchdog_still_ends_a_stalled_run(self):
        client = await self.voice_client(choose="Standard")
        satellite = self.sat()
        calls = self.spy(satellite)
        satellite.pipeline.wakeup(self.word, self.detection())
        await H.until(lambda: self.requests(calls))
        self.assertTrue(satellite.pipeline.active)
        self.clock.now += 121
        satellite._check_run_stall()
        self.assertFalse(satellite.pipeline.active)
        self.assertEqual(len(self.stops(calls)), 1)
        self.assertEqual(self.names()[-1], "idle")
        self.assertFalse(satellite._run_open)


class Switching(WakeCheckCase):
    """Case 8: the flag and the choice change between conversations."""

    async def test_08_flag_change_between_conversations(self):
        pb = self.pb
        client = await self.voice_client()
        satellite = self.sat()
        calls = self.spy(satellite)
        self.feed(satellite, blocks(0, 40))
        self.assertGreater(self.pre_roll(satellite)[0], 0)
        self.assertIs(satellite.pipeline, satellite._verification_pipeline)
        # Unsubscribe, subscribe again without flag 8: the buffer is empty at once, the next run is standard.
        await self.subscribe(client, None, subscribe=False)
        self.assertEqual(self.pre_roll(satellite), (0, 0), "the pre-roll stays after the unsubscribe")
        await self.subscribe(client, FLAG_API_AUDIO)
        self.assertEqual(self.pre_roll(satellite), (0, 0))
        self.feed(satellite, blocks(100, 40))
        self.assertIs(satellite.pipeline, satellite._standard_pipeline)
        self.assertEqual(self.pre_roll(satellite), (0, 0), "audio is kept without flag 8")
        calls.clear()
        satellite.pipeline.wakeup(self.word, self.detection())
        self.assertTrue(await H.until(lambda: self.requests(calls)))
        [request] = self.requests(calls)
        self.assertEqual((request.wake_word_id, request.wake_word_audio_bytes, request.wake_word_audio_bytes2), ("", 0, 0))
        self.assertIn(self.state.wakeup_sound, self.state.tts_player.played)
        self.assertEqual(self.names()[:2], ["wake_word_detected", "wake_word_accepted"])
        # End that run, then back with flag 8: a pre-roll again, and a verified run.
        await self.ha_event(client, self.kind.VOICE_ASSISTANT_RUN_START)
        await self.ha_event(client, self.kind.VOICE_ASSISTANT_RUN_END)
        await H.until(lambda: not satellite.pipeline.active)
        await self.subscribe(client, FLAG_WAKE_WORD_AUDIO | FLAG_API_AUDIO)
        self.assertTrue(await H.until(lambda: not satellite.pipeline.active))
        self.feed(satellite, blocks(200, 30))
        self.assertIs(satellite.pipeline, satellite._verification_pipeline)
        self.assertEqual(self.pre_roll(satellite), (30 * BLOCK, 30 * BLOCK))
        calls.clear()
        self.state.peripheral_api.events.clear()
        self.state.tts_player.played.clear()
        satellite.pipeline.wakeup(self.word, self.detection())
        [call] = [c for c in calls if any(isinstance(m, pb.VoiceAssistantRequest) for m in c)]
        self.assertEqual(call[0].wake_word_audio_bytes, 30 * BLOCK)
        self.assertEqual(self.state.tts_player.played, [])

    async def test_08_the_choice_changes_back_to_standard(self):
        client = await self.voice_client()
        satellite = self.sat()
        self.feed(satellite, blocks(0, 40))
        self.assertGreater(self.pre_roll(satellite)[0], 0)
        self.choose("Standard")
        self.assertEqual(self.pre_roll(satellite), (0, 0), "the pre-roll stays after the choice is off")
        self.assertIs(satellite.pipeline, satellite._standard_pipeline)
        self.choose("Second-verification")
        self.feed(satellite, blocks(50, 10))
        self.assertEqual(self.pre_roll(satellite), (10 * BLOCK, 10 * BLOCK), "audio from before the switch was kept")

    async def test_08_the_pipeline_is_not_changed_during_a_run(self):
        """A run that started verified stays on its pipeline when the choice changes meanwhile, and the buffer is empty."""
        client, satellite, calls = await self.verified_run(count=30)
        self.choose("Standard")
        self.assertIs(satellite._pipeline, satellite._verification_pipeline)
        self.assertEqual(self.pre_roll(satellite), (0, 0))
        self.assertTrue(satellite.pipeline.active)


class MuteAndRole(WakeCheckCase):
    """Cases 9 and 10, and the buffer's other ends (contract 4)."""

    async def test_09_mute_empties_the_buffer_at_once(self):
        client = await self.voice_client()
        satellite = self.sat()
        pre_mute = blocks(0, 40)
        self.feed(satellite, pre_mute)
        self.assertGreater(self.pre_roll(satellite)[0], 0)
        satellite._set_muted(True)           # what the mute switch and the hardware mute call; no block comes after it
        self.assertEqual(self.pre_roll(satellite), (0, 0), "the buffer outlived mute() until the next block")
        self.assertEqual(self.verifying(satellite)._wake_word_audio, ())
        # Blocks while muted are not kept, a wake word while muted starts nothing.
        self.feed(satellite, blocks(100, 10))
        self.assertEqual(self.pre_roll(satellite), (0, 0))
        calls = self.spy(satellite)
        satellite.pipeline.wakeup(self.word, self.detection())
        self.assertEqual(calls, [])
        # Unmuted, the buffer starts empty: nothing from before the mute can be sent.
        satellite._set_muted(False)
        self.assertEqual(self.pre_roll(satellite), (0, 0))
        after = blocks(200, 10)
        self.feed(satellite, after)
        self.assertEqual(self.pre_roll(satellite), (10 * BLOCK, 10 * BLOCK))
        satellite.pipeline.wakeup(self.word, self.detection())
        [call] = [c for c in calls if any(isinstance(m, self.pb.VoiceAssistantRequest) for m in c)]
        sent = b"".join(m.data for m in call[1:])
        self.assertEqual(sent, b"".join(after), "audio from before the mute was sent")
        for old in pre_mute + blocks(100, 10):
            self.assertNotIn(old, sent)

    async def test_09_mute_through_the_pipeline_alone(self):
        client = await self.voice_client()
        satellite = self.sat()
        self.feed(satellite, blocks(0, 40))
        satellite.pipeline.mute()
        self.assertEqual(self.pre_roll(satellite), (0, 0))

    async def test_09_the_mute_switch_of_home_assistant_does_it_too(self):
        pb = self.pb
        client = await self.voice_client()
        satellite = self.sat()
        self.feed(satellite, blocks(0, 40))
        client.send(pb.SwitchCommandRequest(key=self.state.mute_switch_entity.key, state=True), pb.PingRequest())
        self.assertTrue(await H.until(lambda: self.state.muted))
        self.assertEqual(self.pre_roll(satellite), (0, 0))

    async def test_09_the_hardware_mute_does_it_too(self):
        """The peripheral's mute (the switch on the device, MUTE_MIC and its sync) reaches pipeline.mute() as well."""
        api = sys.modules["linux_voice_assistant.peripheral_api"].PeripheralAPIServer()
        api.set_state(self.state)
        client = await self.voice_client()
        satellite = self.sat()
        self.feed(satellite, blocks(0, 40))
        self.assertGreater(self.pre_roll(satellite)[0], 0)
        await api._sync_mute(True)
        self.assertTrue(self.state.muted)
        self.assertEqual(self.pre_roll(satellite), (0, 0), "the hardware mute sync left the pre-roll")
        await api._sync_mute(False)
        self.feed(satellite, blocks(100, 5))
        self.assertEqual(self.pre_roll(satellite), (5 * BLOCK, 5 * BLOCK))
        import json
        await api._dispatch_command(json.dumps({"command": "mute_mic"}))
        self.assertTrue(self.state.muted)
        self.assertEqual(self.pre_roll(satellite), (0, 0), "MUTE_MIC left the pre-roll")

    async def test_09_a_mute_during_the_wait_drops_the_verdict(self):
        client, satellite, calls = await self.verified_run()
        [verdict] = [t for t in self.timers if t.interval == 2.0]
        satellite._set_muted(True)
        self.assertTrue(verdict.cancelled)
        self.assertFalse(satellite._verification_pipeline._is_streaming_audio)
        self.assertEqual(self.pre_roll(satellite), (0, 0))

    async def test_09_a_disconnect_drops_the_buffer(self):
        client = await self.voice_client()
        satellite = self.sat()
        self.feed(satellite, blocks(0, 40))
        self.assertGreater(self.pre_roll(satellite)[0], 0)
        client.close()
        self.assertTrue(await H.until(lambda: not self.state.connections), "the connection did not end")
        self.assertEqual(self.pre_roll(satellite), (0, 0), "the pre-roll outlived the connection")

    async def test_10_a_non_role_connection_gets_no_audio_and_changes_nothing(self):
        pb = self.pb
        ha = await self.voice_client()
        holder = self.sat()
        self.assertEqual(self.holder_peer(), HA)
        other = await self.raw(OTHER)
        await self.subscribe(other, FLAG_WAKE_WORD_AUDIO | FLAG_API_AUDIO)
        self.assertEqual(self.holder_peer(), HA, "a second voice client took the role")
        [guest] = self.protocols(OTHER)
        self.assertFalse(guest.wake_word_audio_active)
        self.assertIs(guest.pipeline, guest._standard_pipeline)
        self.assertIs(holder.pipeline, holder._verification_pipeline, "the holder's pipeline changed")
        self.assertTrue(holder.wake_word_audio_active)
        # The audio thread gives its blocks to the role holder only, and a detection runs there.
        calls = self.spy(holder)
        self.feed(holder, blocks(0, 60))
        self.assertEqual(guest._verification_pipeline._wake_word_audio, ())
        holder.pipeline.wakeup(self.word, self.detection())
        self.assertTrue(await H.until(lambda: sum(isinstance(m, pb.VoiceAssistantAudio) for m in ha.received) > 0))
        await asyncio.sleep(0.1)
        got = [m for m in other.received if isinstance(m, (pb.VoiceAssistantAudio, pb.VoiceAssistantRequest))]
        self.assertEqual(got, [], "a connection without the role was sent audio or a start request")
        self.assertEqual(self.requests(calls)[0].wake_word_audio_bytes, PRE_ROLL)
        self.assertIs(self.holder(), holder)
        self.assertIs(holder.pipeline, holder._verification_pipeline)

    async def test_10_flag_8_on_the_guest_alone_does_not_start_verification(self):
        """The role holder did not ask for wake word audio, the guest did: the holder runs standard, nobody buffers."""
        ha = await self.voice_client(flags=FLAG_API_AUDIO)
        holder = self.sat()
        other = await self.raw(OTHER)
        await self.subscribe(other, FLAG_WAKE_WORD_AUDIO | FLAG_API_AUDIO)
        [guest] = self.protocols(OTHER)
        self.assertIs(holder.pipeline, holder._standard_pipeline)
        self.assertIs(guest.pipeline, guest._standard_pipeline)
        self.feed(holder, blocks(0, 40))
        self.assertEqual(self.pre_roll(holder), (0, 0))
        self.assertEqual(self.pre_roll(guest), (0, 0))

    async def test_10_a_guest_that_takes_over_when_the_holder_leaves(self):
        """The guest's flag counts once it holds the role, and the old holder's buffer is gone."""
        ha = await self.voice_client()
        holder = self.sat()
        self.feed(holder, blocks(0, 40))
        other = await self.raw(OTHER)
        await self.subscribe(other, FLAG_WAKE_WORD_AUDIO | FLAG_API_AUDIO)
        [guest] = self.protocols(OTHER)
        ha.close()
        self.assertTrue(await H.until(lambda: holder not in self.state.connections), "the holder's connection did not end")
        self.assertEqual(self.pre_roll(holder), (0, 0), "the old holder kept its pre-roll")
        # The role is kept for Home Assistant's address for a while after it leaves (the port's rule); once that is over
        # the guest's voice subscription takes it, and its flag counts from then on.
        self.L.sat._ROLE.update(addr=None, until=0.0)
        await self.subscribe(other, FLAG_WAKE_WORD_AUDIO | FLAG_API_AUDIO)
        self.assertIs(self.holder(), guest, "the guest did not take the free role")
        self.feed(guest, blocks(300, 10))
        self.assertIs(guest.pipeline, guest._verification_pipeline)
        self.assertEqual(self.pre_roll(guest), (10 * BLOCK, 10 * BLOCK))


class Privacy(WakeCheckCase):
    """Case 11 and 13: what the log and the disk see of the audio, and the buffer's size."""

    async def flows(self, capture):
        """Cases 3 to 6 in one go: accepted, rejected, and no verdict, with every log record kept."""
        client = await self.voice_client()
        satellite = self.sat()
        for index, how in enumerate(("accepted", "rejected", "timeout")):
            self.feed(satellite, blocks(index * 100, 70))
            satellite.pipeline.wakeup(self.word, self.detection())
            await self.ha_event(client, self.kind.VOICE_ASSISTANT_RUN_START)
            if how == "accepted":
                await self.ha_event(client, self.kind.VOICE_ASSISTANT_WAKE_WORD_END)
                await self.ha_event(client, self.kind.VOICE_ASSISTANT_RUN_END)
            elif how == "rejected":
                await self.ha_event(client, self.kind.VOICE_ASSISTANT_WAKE_WORD_REJECTED)
                await self.ha_event(client, self.kind.VOICE_ASSISTANT_RUN_END)
            else:
                [verdict] = [t for t in self.timers if t.interval == 2.0 and not t.fired and not t.cancelled]
                verdict.fire()
                [idle] = [t for t in self.timers if t.interval == 1.0 and not t.fired]
                idle.fire()
            await H.until(lambda: not satellite.pipeline.active)
            self.state.tts_player.stop()
            await asyncio.sleep(0.05)
            await H.until(lambda: not satellite.pipeline.active)

    async def test_11_the_log_carries_no_audio_and_no_value_computed_from_it(self):
        capture = LogCapture()
        root = logging.getLogger()
        old_level = root.level
        root.addHandler(capture)
        root.setLevel(logging.DEBUG)
        self.addCleanup(root.setLevel, old_level)
        self.addCleanup(root.removeHandler, capture)
        await self.flows(capture)
        lines = capture.lines
        self.assertTrue(any("Wake word audio" in line for line in lines), "the pipeline logged nothing: the case saw nothing")
        patterns = {"a dBFS value": re.compile(r"dbfs", re.I), "a peak": re.compile(r"\bpeak\b", re.I),
                    "an RMS": re.compile(r"\brms\b", re.I), "a bytes repr": re.compile(r"\bb['\"]"),
                    "an escaped byte": re.compile(r"\\x[0-9a-fA-F]{2}")}
        for line in lines:
            for what, pattern in patterns.items():
                self.assertIsNone(pattern.search(line), f"{what} in a log line: {line[:120]}")
            for data, second in self.fed[:200]:
                for part in (data[:16], (second or b"")[:16]):
                    if part:
                        self.assertNotIn(part.hex(), line.replace(" ", "").lower())
                        self.assertNotIn(repr(part), line)

    async def test_11_no_file_is_opened_for_writing_while_buffering(self):
        client = await self.voice_client()
        satellite = self.sat()
        _AUDIT["opened"].clear()
        _AUDIT["on"] = True
        try:
            self.feed(satellite, blocks(0, 100))
            satellite.pipeline.wakeup(self.word, self.detection())
            self.feed(satellite, blocks(100, 10))
        finally:
            _AUDIT["on"] = False
        self.assertGreater(len(self.fed), 100)
        self.assertEqual(_AUDIT["opened"], [], "a file was opened for writing while audio was buffered or sent")

    async def test_13_the_buffer_is_at_most_a_second_and_a_half_plus_one_block(self):
        client = await self.voice_client()
        satellite = self.sat()
        for size in (160, 320, BLOCK, 4096):
            self.verifying(satellite).drop_wake_word_audio("test")
            self.feed(satellite, blocks(0, 600 * 640 // size, size=size) if size < 640 else blocks(0, 400, size=size))
            data, data2 = self.pre_roll(satellite)
            for what, total in (("data", data), ("data2", data2)):
                self.assertGreaterEqual(total, PRE_ROLL, f"{size}: {what} holds less than 1.5 s")
                self.assertLessEqual(total, PRE_ROLL + size, f"{size}: {what} holds more than 1.5 s and one block")
        self.verifying(satellite).drop_wake_word_audio("test")
        self.feed(satellite, blocks(0, 500), data2=False)
        data, data2 = self.pre_roll(satellite)
        self.assertEqual(data2, 0)
        self.assertTrue(PRE_ROLL <= data <= PRE_ROLL + BLOCK, data)

    async def test_13_the_buffer_stays_bounded_over_a_long_run_of_blocks(self):
        client = await self.voice_client()
        satellite = self.sat()
        worst = 0
        for index in range(3000):                # two minutes of 40 ms blocks
            satellite.pipeline.handle_audio(block(index % 50), block(index % 50))
            if index % 100 == 0:
                worst = max(worst, self.pre_roll(satellite)[0])
        worst = max(worst, self.pre_roll(satellite)[0])
        self.assertLessEqual(worst, PRE_ROLL + BLOCK)
        self.assertLessEqual(len(self.verifying(satellite)._wake_word_audio), 40)


class Accepted(WakeCheckCase):
    """Case 12: wake_word_accepted at the start of every kind of run."""

    async def test_12_a_standard_wake_run_accepts_right_after_the_detection(self):
        client = await self.voice_client(choose="Standard")
        satellite = self.sat()
        satellite.pipeline.wakeup(self.word, self.detection())
        names = self.names()
        self.assertEqual(names[:2], ["wake_word_detected", "wake_word_accepted"])
        self.assertEqual(names.count("wake_word_accepted"), 1)

    async def test_12_a_button_run_accepts_at_its_start(self):
        for choice in ("Standard", "Second-verification"):
            with self.subTest(choice):
                self.state.peripheral_api.events.clear()
                client = await self.voice_client(choose=choice)
                satellite = self.sat()
                self.feed(satellite, blocks(0, 40))
                satellite.pipeline.start_listening()
                names = self.names()
                self.assertEqual(names[0], "wake_word_accepted", names)
                self.assertNotIn("wake_word_detected", names)
                self.assertEqual(names.count("wake_word_accepted"), 1)
                self.assertEqual(self.pre_roll(satellite), (0, 0), "a button run kept the pre-roll")
                await self.ha_event(client, self.kind.VOICE_ASSISTANT_RUN_START)
                await self.ha_event(client, self.kind.VOICE_ASSISTANT_RUN_END)
                await H.until(lambda: not satellite.pipeline.active)
                client.close()
                await H.until(lambda: not self.state.connections)
                await asyncio.sleep(0.1)

    async def continued(self, choice):
        client = await self.voice_client(choose=choice)
        satellite = self.sat()
        if choice == "Second-verification":
            self.feed(satellite, blocks(0, 40))
        satellite.pipeline.wakeup(self.word, self.detection())
        await self.ha_event(client, self.kind.VOICE_ASSISTANT_RUN_START)
        if choice == "Second-verification":
            await self.ha_event(client, self.kind.VOICE_ASSISTANT_WAKE_WORD_END)
        await H.until(lambda: self.names().count("listening") >= 1)
        first = list(self.names())
        tts = "http://192.0.2.8/reply.flac"
        await self.ha_event(client, self.kind.VOICE_ASSISTANT_INTENT_END, {"continue_conversation": "1"})
        await self.ha_event(client, self.kind.VOICE_ASSISTANT_TTS_END, {"url": tts})
        await self.ha_event(client, self.kind.VOICE_ASSISTANT_RUN_END)
        self.assertTrue(await H.until(lambda: self.names().count("wake_word_accepted") == 2),
                        f"no wake_word_accepted for the continued conversation: {self.names()}")
        names = self.names()
        at = len(first)
        later = names[at:]
        self.assertIn("tts_finished", later)
        after_reply = later[later.index("tts_finished") + 1:]
        self.assertEqual(after_reply[:2], ["wake_word_accepted", "listening"], names)
        return names, first

    async def test_12_a_continued_conversation_accepts_at_its_start_standard(self):
        names, first = await self.continued("Standard")
        self.assertEqual(first[:2], ["wake_word_detected", "wake_word_accepted"])

    async def test_12_a_continued_conversation_accepts_at_its_start_verifying(self):
        names, first = await self.continued("Second-verification")
        self.assertEqual(first, ["wake_word_detected", "listening", "wake_word_accepted"])
        self.assertEqual(names.count("wake_word_accepted"), 2)
        self.assertNotIn("wake_word_rejected", names)

    async def test_12_an_announcement_that_starts_a_conversation_accepts_too(self):
        client = await self.voice_client()
        satellite = self.sat()
        self.feed(satellite, blocks(0, 40))
        self.assertGreater(self.pre_roll(satellite)[0], 0)
        satellite.pipeline.announce(self.pb.VoiceAssistantAnnounceRequest(
            media_id="http://192.0.2.8/a.flac", text="hi", start_conversation=True))
        self.assertTrue(await H.until(lambda: "wake_word_accepted" in self.names()), self.names())
        self.assertEqual(self.pre_roll(satellite), (0, 0), "the pre-roll was kept into a conversation that an announcement started")


if __name__ == "__main__":
    unittest.main()
