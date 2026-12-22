#!/usr/bin/env python3
"""The voice satellite's ESPHome API (device-amazon-biscuit lva-src): frames
and connection limits, who may command and who holds the voice role,
external wake-word downloads, and Home Assistant's ordinary use (with the
audio settings of every voice start, which Home Assistant 2026.12 applies),
checked against the real protocol code with no Echo. Home Assistant is
aioesphomeapi's own APIClient; wake words come from a local http.server.
The slow-server case takes about 45 seconds. The Bind cases check the API's
interface bind in a network namespace (unshare -rn, iproute2) and the init
script under busybox; they need only the standard library and skip where
those are not available.

Run from the repository root, in a throwaway virtual environment holding
aioesphomeapi==45.3.1 (the version biscuit-voice.requirements.lock pins),
the versions that lock gives its dependencies, and ifaddr (zeroconf needs
it; the Echo has Alpine's), with patch(1) on PATH:

    python3 -I tools/tests/lva/test_api_hardening.py -v [Class[.test]]

(Run as a script: with -I, "-m unittest PATH" cannot import the file.)

Python 3.13 or newer (Git for Windows has a patch). Written for Linux,
where the Echo runs, and Windows; so far the server cases have run on
Windows only. There they run on a selector event loop, as the Echo's does;
Python before 3.13 cannot be given that loop, so the file refuses to run
under it on Windows. The Bind cases skip on Windows: run those under WSL,
where they need only the standard library (Python 3.10 will do):
python3 -I -B tools/tests/lva/test_api_hardening.py -v Bind. The start
request decode case reads the bytes with aioesphomeapi 46.30.0 (what Home
Assistant 2026.12.0b2 pins) in the interpreter AIOESPHOMEAPI_HA_PYTHON names,
and skips without it: a release run sets it. Temporary files go under
BISCUIT_TEST_TMP when it is set.

The package tree is built the way the APKBUILD builds it: the pure-Python
linux_voice_assistant files out of biscuit-voice-venv.tar.gz, the four
biscuit-lva-*.patch.txt applied with patch(1), then lva-src/*.py on top.
LVA_TREE=DIR uses an already-built tree (DIR/linux_voice_assistant) instead.
The microphone, wake-word engines, mpv and the peripheral agent are stubs.
Servers listen on 127.0.0.1 only; other clients come from 127.0.0.2/.3.

Every case prints PASS, FAIL or SKIP with its name, beside unittest's report.
"""

import asyncio
import atexit
import json
import logging
import os
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import types
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
DEV = REPO / "device" / "testing" / "device-amazon-biscuit"
_SITE = "linux-voice-assistant/lib/python3.14/site-packages/"
_PATCHES = (    # in the APKBUILD's order
    "biscuit-lva-processed-mic-profile.patch.txt",
    "biscuit-lva-wake-agc-direct-input.patch.txt",
    "biscuit-lva-entity-master-volume.patch.txt",
    "biscuit-lva-quiet-broadcast-warning.patch.txt",
)
HA = "127.0.0.1"          # Home Assistant
OTHER = "127.0.0.2"    # another client on the network
SECOND = "127.0.0.3"      # a second Home Assistant
_TMP = os.environ.get("BISCUIT_TEST_TMP") or None   # where temporary files go


# ---------------------------------------------------------------------------
# The package under test
# ---------------------------------------------------------------------------

def build_tree() -> Path:
    """The installed linux_voice_assistant package, as the APKBUILD makes it."""
    if os.environ.get("LVA_TREE"):
        return Path(os.environ["LVA_TREE"])
    root = Path(tempfile.mkdtemp(dir=_TMP, prefix="lva-tree-"))
    atexit.register(shutil.rmtree, root, True)
    prefix = _SITE + "linux_voice_assistant/"
    with tarfile.open(DEV / "biscuit-voice-venv.tar.gz") as tar:
        for member in tar:
            if member.isfile() and member.name.startswith(prefix) and member.name.endswith(".py"):
                dest = root / member.name[len(_SITE):]
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(tar.extractfile(member).read())
    for patch in _PATCHES:
        subprocess.run(["patch", "-s", "-p1", "-d", str(root), "-i", str(DEV / patch)], check=True)
    pkg = root / "linux_voice_assistant"
    for src in sorted((DEV / "lva-src").glob("*.py")):
        dest = pkg / "player" / src.name if src.name == "libmpv.py" else pkg / src.name
        shutil.copyfile(src, dest)
    return root


def _install_stubs() -> None:
    """Hardware and native modules the protocol code imports but never uses here."""
    class _Inert:
        def __init__(self, *args, **kwargs):
            pass

    def module(name, **attrs):
        mod = types.ModuleType(name)
        mod.__dict__.update(attrs)
        sys.modules[name] = mod

    module("soundcard", all_microphones=lambda *a, **k: [], default_microphone=lambda: None,
           get_microphone=lambda *a, **k: None, all_speakers=lambda *a, **k: [])
    class MicroWakeWord(_Inert):
        loaded = []

        @classmethod
        def from_config(cls, config_path):
            cls.loaded.append(Path(config_path))
            return types.SimpleNamespace(config_path=Path(config_path), id=Path(config_path).stem,
                                         wake_word=Path(config_path).stem, is_active=False)

    module("pymicro_wakeword", MicroWakeWord=MicroWakeWord,
           MicroWakeWordFeatures=type("MicroWakeWordFeatures", (_Inert,), {}))
    module("pyopen_wakeword", OpenWakeWord=type("OpenWakeWord", (_Inert,), {}),
           OpenWakeWordFeatures=type("OpenWakeWordFeatures", (_Inert,), {}))
    module("getmac", get_mac_address=lambda **kwargs: "02:00:00:00:00:01")
    module("netifaces", AF_INET=2, interfaces=lambda: [], ifaddresses=lambda name: {},
           gateways=lambda: {})
    module("mpv", MPV=_Inert, ShutdownError=Exception)


_LVA = None


def lva():
    """The modules under test, imported once per run."""
    global _LVA
    if _LVA is None:
        root = build_tree()
        _install_stubs()
        sys.path.insert(0, str(root))
        import linux_voice_assistant.api_server as api_server
        import linux_voice_assistant.models as models
        import linux_voice_assistant.satellite as satellite
        from linux_voice_assistant.peripheral_api import LVAEvent
        import aioesphomeapi
        from aioesphomeapi import api_pb2
        from aioesphomeapi._frame_helper.packets import make_plain_text_packets
        _LVA = types.SimpleNamespace(api=api_server, models=models, sat=satellite, pb=api_pb2,
                                     packets=make_plain_text_packets, root=root, event=LVAEvent,
                                     esphome=aioesphomeapi)
    return _LVA


# ---------------------------------------------------------------------------
# Stand-ins for the player, the stop word and the peripheral agent
# ---------------------------------------------------------------------------

class FakePlayer:
    """Records what it is asked to play; 'finishes' at once, on the loop."""

    def __init__(self):
        self.played = []
        self.is_playing = False

    def play(self, url, done_callback=None, **kwargs):
        self.played.append(url)
        if done_callback is not None:
            try:
                asyncio.get_running_loop().call_soon(done_callback)
            except RuntimeError:
                done_callback()

    def __getattr__(self, name):          # stop, pause, duck, set_volume, ...
        if name.startswith("__"):
            raise AttributeError(name)
        return lambda *args, **kwargs: None


class FakePeripheralAPI:
    """Records every event the satellite emits."""

    def __init__(self):
        self.events = []
        self.entity_generation = 0
        self._loop = None

    def emit_event_sync(self, event, data=None):
        self.events.append((event, data))

    def named(self, wanted):
        return [data for event, data in self.events if event == wanted]


def make_state(L, tmp: Path):
    from queue import Queue
    stop_word = types.SimpleNamespace(id="stop", wake_word="stop", is_active=False)
    state = L.models.ServerState(
        name="biscuit-test", friendly_name="Biscuit test", mac_address="02:00:00:00:00:01",
        ip_address=HA, network_interface="lo", version="0", esphome_version="2025.0.0",
        audio_queue=Queue(), entities=[], available_wake_words={}, wake_words={},
        active_wake_words=set(), stop_word=stop_word, music_player=FakePlayer(),
        tts_player=FakePlayer(), wakeup_sound="wake.flac", start_listening_sound="start.flac",
        processing_sound="processing.flac", timer_finished_sound="timer.flac",
        mute_sound="mute.flac", unmute_sound="unmute.flac", button_double_press_sound="",
        button_triple_press_sound="", button_long_press_sound="",
        preferences=L.models.Preferences(), preferences_path=tmp / "prefs.json",
        download_dir=tmp / "download",
    )
    state.peripheral_api = FakePeripheralAPI()
    return state


# ---------------------------------------------------------------------------
# A raw ESPHome client that can choose its source address
# ---------------------------------------------------------------------------

def varint(value: int) -> bytes:
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


class RawClient:
    """Plain-text ESPHome frames over a socket bound to a chosen source."""

    def __init__(self, L, port: int, source: str):
        self.L, self.port, self.source = L, port, source
        self.reader = self.writer = None
        self.received = []
        self.eof = asyncio.Event()
        self._task = None

    async def open(self):
        self.reader, self.writer = await asyncio.open_connection(
            "127.0.0.1", self.port, local_addr=(self.source, 0))
        self._task = asyncio.get_running_loop().create_task(self._read())
        return self

    def write(self, data: bytes) -> None:
        self.writer.write(data)

    def send(self, *msgs) -> None:
        from aioesphomeapi.core import MESSAGE_TYPE_TO_PROTO
        to_type = {v: k for k, v in MESSAGE_TYPE_TO_PROTO.items()}
        self.write(b"".join(self.L.packets(
            [(to_type[type(m)], m.SerializeToString()) for m in msgs])))

    async def hello(self):
        pb = self.L.pb
        self.send(pb.HelloRequest(client_info="raw", api_version_major=1, api_version_minor=10))
        await self.wait_for(pb.HelloResponse)
        return self

    async def _read(self):
        from aioesphomeapi.core import MESSAGE_TYPE_TO_PROTO
        try:
            while True:
                if await self.reader.readexactly(1) != b"\0":
                    break
                length = await self._varint()
                kind = await self._varint()
                data = await self.reader.readexactly(length) if length else b""
                self.received.append(MESSAGE_TYPE_TO_PROTO[kind].FromString(data))
        except (asyncio.IncompleteReadError, ConnectionError, OSError):
            pass
        finally:
            self.eof.set()

    async def _varint(self) -> int:
        result = shift = 0
        while True:
            byte = (await self.reader.readexactly(1))[0]
            result |= (byte & 0x7F) << shift
            if not byte & 0x80:
                return result
            shift += 7

    async def wait_for(self, cls, timeout=3.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            for msg in self.received:
                if isinstance(msg, cls):
                    return msg
            await asyncio.sleep(0.01)
        raise AssertionError(f"no {cls.__name__} from the server within {timeout}s")

    async def closed_by_server(self, timeout=3.0) -> bool:
        try:
            await asyncio.wait_for(self.eof.wait(), timeout)
            return True
        except asyncio.TimeoutError:
            return False

    def close(self):
        if self.writer is not None:
            self.writer.close()
        if self._task is not None:
            self._task.cancel()


async def until(predicate, timeout=3.0, step=0.01) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        await asyncio.sleep(step)
    return bool(predicate())


class LoopLag:
    """The longest the event loop was kept from a 5 ms timer."""

    def __init__(self):
        self.worst = 0.0
        self._task = None

    async def _run(self):
        while True:
            start = time.monotonic()
            await asyncio.sleep(0.005)
            self.worst = max(self.worst, time.monotonic() - start - 0.005)

    def __enter__(self):
        self._task = asyncio.get_running_loop().create_task(self._run())
        return self

    def __exit__(self, *exc):
        self._task.cancel()


# ---------------------------------------------------------------------------
# Cases
# ---------------------------------------------------------------------------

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


class ServerCase(Reported, unittest.IsolatedAsyncioTestCase):
    """A VoiceSatelliteProtocol server on 127.0.0.1, fresh for every case."""

    if sys.platform == "win32":
        # The Echo's loop (Linux) is a selector loop, which closes a connection
        # whose data_received() raised. Windows' default proactor loop goes on
        # reading it.
        loop_factory = asyncio.SelectorEventLoop

    @classmethod
    def setUpClass(cls):
        lva()           # build and import once, outside the cases' event loops

    async def asyncSetUp(self):
        self.L = lva()
        self.tmp = Path(tempfile.mkdtemp(dir=_TMP, prefix="lva-case-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.L.api.APIServer._open.clear()
        self.L.api._WARN.update(start=0.0, count=0)
        sat = self.L.sat
        role_patch = mock.patch.object(sat, "ROLE_FILE", self.tmp / "voice-assistant-satellite")
        role_patch.start()
        self.addCleanup(role_patch.stop)
        self.addCleanup(sat._ROLE.update, {"addr": None, "until": 0.0})
        sat._ROLE.update(sat._load_reservation())
        self.state = make_state(self.L, self.tmp)
        self.ha_states = []
        self.ha_audio = []
        self.ha_starts = []
        self.ha_start_settings = []
        self.ha_announced = []
        loop = asyncio.get_running_loop()
        self.server = await loop.create_server(
            lambda: self.L.sat.VoiceSatelliteProtocol(self.state), "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]
        self.clients = []

    async def asyncTearDown(self):
        for client in self.clients:
            if isinstance(client, RawClient):
                client.close()
            else:
                try:
                    await asyncio.wait_for(client.disconnect(), 2)
                except Exception:  # noqa: BLE001 - already gone
                    pass
        self.server.close()
        self.server.close_clients()
        try:
            await asyncio.wait_for(self.server.wait_closed(), 3)
        except asyncio.TimeoutError:
            pass
        self.L.api.APIServer._open.clear()

    async def raw(self, source=OTHER, hello=True) -> RawClient:
        client = await RawClient(self.L, self.port, source).open()
        self.clients.append(client)
        if hello:
            await client.hello()
        return client

    def reserve_for(self, addr: str) -> None:
        """As after a restart with this address saved as the last satellite."""
        self.L.sat.ROLE_FILE.write_text(addr + "\n", encoding="ascii")
        self.L.sat._ROLE.update(self.L.sat._load_reservation())

    async def ha(self, subscribe=True):
        """Home Assistant: aioesphomeapi's client, as the ESPHome integration
        drives it (from 127.0.0.1)."""
        client = self.L.esphome.APIClient("127.0.0.1", self.port, None, client_info="Home Assistant test")
        await asyncio.wait_for(client.connect(login=True), 5)
        self.clients.append(client)
        await client.device_info()
        await client.list_entities_services()
        client.subscribe_states(self.ha_states.append)
        if subscribe:
            async def handle_start(conversation_id, flags, audio_settings, wake_word_phrase):
                self.ha_starts.append(wake_word_phrase)
                self.ha_start_settings.append(audio_settings)
                return 0

            async def handle_stop(abort):
                pass

            async def handle_audio(data, data2=None):
                self.ha_audio.append(data)

            async def handle_announcement_finished(finished):
                self.ha_announced.append(finished)

            client.subscribe_voice_assistant(
                handle_start=handle_start, handle_stop=handle_stop, handle_audio=handle_audio,
                handle_announcement_finished=handle_announcement_finished)
            await client.get_voice_assistant_configuration(5)
        await asyncio.sleep(0.05)
        return client

    def protocols(self, peer):
        """The server's live connections from one address, oldest first."""
        return [c for c in self.state.connections if c.peer == peer]

    def holder(self):
        return self.state.satellite

    def holder_peer(self):
        return getattr(self.state.satellite, "peer", None)

    def muted_events(self):
        return self.state.peripheral_api.named(self.L.event.MUTED)

    async def other_client_commands(self, client):
        """Every kind of message that changes something, from a client that is
        not the satellite: mute, media, an announcement, a number, a select, a
        light, a voice event, a timer event and a wake-word change. What reached
        an entity, the voice-event or timer handler, or the wake-word settings
        is recorded for assert_nothing_happened."""
        from aioesphomeapi.model import VoiceAssistantEventType, VoiceAssistantTimerEventType
        pb = self.L.pb
        commands = (pb.SwitchCommandRequest, pb.MediaPlayerCommandRequest, pb.NumberCommandRequest,
                    pb.SelectCommandRequest, pb.LightCommandRequest)
        self.gated = []
        spied, patchers = [], []
        for entity in self.state.entities:
            real = entity.handle_message

            def spy(msg, _real=real):
                if isinstance(msg, commands):
                    self.gated.append(type(msg).__name__)
                return _real(msg)

            entity.handle_message = spy
            spied.append(entity)
        proto = self.L.sat.VoiceSatelliteProtocol
        for name in ("handle_voice_event", "handle_timer_event"):
            patcher = mock.patch.object(proto, name, autospec=True,
                                        side_effect=lambda *a, _n=name: self.gated.append(_n))
            patcher.start()
            patchers.append(patcher)
        changed_before = getattr(self.state, "wake_words_changed", False)
        prefs_before = list(self.state.preferences.active_wake_words)
        try:
            client.send(
                pb.SwitchCommandRequest(key=self.state.mute_switch_entity.key, state=True),
                pb.MediaPlayerCommandRequest(key=self.state.media_player_entity.key,
                                             has_media_url=True, media_url="http://192.0.2.7/m.mp3"),
                pb.VoiceAssistantAnnounceRequest(media_id="http://192.0.2.7/a.mp3"),
                pb.NumberCommandRequest(key=self.state.sensitivity_1_number_entity.key, state=0.11),
                pb.SelectCommandRequest(key=self.state.entities[0].key, state="x"),
                pb.LightCommandRequest(key=self.state.entities[0].key, has_state=True, state=True),
                pb.VoiceAssistantEventResponse(
                    event_type=VoiceAssistantEventType.VOICE_ASSISTANT_STT_END,
                    data=[pb.VoiceAssistantEventData(name="text", value="hello")]),
                pb.VoiceAssistantTimerEventResponse(
                    event_type=VoiceAssistantTimerEventType.VOICE_ASSISTANT_TIMER_STARTED,
                    timer_id="t1", name="tea", total_seconds=60, seconds_left=60, is_active=True),
                pb.VoiceAssistantSetConfiguration(active_wake_words=["nothing_here"]),
                pb.PingRequest())
            await client.wait_for(pb.PingResponse)
            await asyncio.sleep(0.1)
        finally:
            for patcher in patchers:
                patcher.stop()
            for entity in spied:
                del entity.handle_message
        self.wake_words_obeyed = (getattr(self.state, "wake_words_changed", False) != changed_before
                                  or list(self.state.preferences.active_wake_words) != prefs_before)

    def assert_nothing_happened(self):
        self.assertEqual(self.muted_events(), [], "a mute from a non-satellite was obeyed")
        self.assertFalse(self.state.muted)
        self.assertEqual(self.state.music_player.played, [], "media from a non-satellite was played")
        self.assertEqual(self.state.tts_player.played, [], "an announcement from a non-satellite was played")
        self.assertEqual(getattr(self, "gated", []), [], "messages from a non-satellite were acted on")
        self.assertFalse(getattr(self, "wake_words_obeyed", False),
                         "a wake-word change from a non-satellite was applied")

    def open_peers(self):
        return [c.peer for c in self.L.api.APIServer._open]


class Frames(ServerCase):
    """What the frame reader accepts and what it closes."""

    async def test_huge_length_closed(self):
        client = await self.raw(hello=False)
        client.write(b"\x00" + varint(2 ** 31) + varint(7))
        self.assertTrue(await client.closed_by_server(), "a 2 GiB frame length was not refused")

    async def test_endless_varint_closed(self):
        L = self.L
        consumed = []
        original = L.api.APIServer._read_varuint

        def measured(proto):
            start = proto._pos
            value = original(proto)
            consumed.append(proto._pos - start)
            return value

        steps = []
        original_rx = L.api.APIServer.data_received

        def timed(proto, data):
            began = time.monotonic()
            try:
                return original_rx(proto, data)
            finally:
                steps.append(time.monotonic() - began)

        client = await self.raw(hello=False)
        with mock.patch.object(L.api.APIServer, "_read_varuint", measured), \
                mock.patch.object(L.api.APIServer, "data_received", timed), LoopLag() as lag:
            client.write(b"\x00")
            for _ in range(64):
                if client.eof.is_set():
                    break
                try:
                    client.write(b"\x80" * 1024)
                    await client.writer.drain()
                except (ConnectionError, OSError):
                    break
                await asyncio.sleep(0)
            self.assertTrue(await client.closed_by_server(), "64 KiB of varint continuation was not refused")
        self.assertTrue(consumed and max(consumed) <= 10,
                        f"a varint was read for {max(consumed or [0])} bytes")
        self.assertLess(max(steps), 0.1, "one read step took 100 ms or more")
        self.assertLess(lag.worst, 0.1, f"the event loop stalled {lag.worst:.3f}s")

    async def test_bad_preamble_closed(self):
        client = await self.raw(hello=False)
        client.write(b"\x01\x00\x07")
        self.assertTrue(await client.closed_by_server(), "preamble 0x01 was not refused")

    async def test_unknown_type_closed(self):
        client = await self.raw(hello=False)
        client.write(b"\x00\x00" + varint(9999))
        self.assertTrue(await client.closed_by_server(), "message type 9999 was not refused")

    async def test_large_configuration_accepted(self):
        pb = self.L.pb
        client = await self.raw()
        request = pb.VoiceAssistantConfigurationRequest()
        i = 0
        while request.ByteSize() < 200 * 1024:
            request.external_wake_words.append(pb.VoiceAssistantExternalWakeWord(
                id=f"word_{i:05d}", wake_word="x" * 180, trained_languages=["en"], model_type="micro",
                url=f"http://192.0.2.9/{i}.json", model_size=60000, model_hash="0" * 64))
            i += 1
        size = request.ByteSize()
        self.assertTrue(190 * 1024 <= size <= 210 * 1024, f"the request is {size} bytes, not about 200 KiB")
        client.send(request)
        await client.wait_for(pb.VoiceAssistantConfigurationResponse, timeout=10)
        self.assertFalse(client.eof.is_set(), "the connection closed after a 200 KiB request")

    async def test_connection_cap(self):
        await self.ha()
        satellite = self.holder()
        self.assertEqual(self.holder_peer(), HA)
        first = await self.raw(source=OTHER, hello=False)
        await until(lambda: len(self.L.api.APIServer._open) == 2)
        others = [await self.raw(source=SECOND, hello=False) for _ in range(7)]
        self.assertTrue(await first.closed_by_server(), "the ninth connection did not close the oldest idle one")
        await asyncio.sleep(0.2)
        self.assertFalse(any(c.eof.is_set() for c in others), "a newer idle connection was closed")
        self.assertIs(self.holder(), satellite, "Home Assistant lost the role")
        self.assertIn(satellite, self.state.connections, "Home Assistant's connection was closed")
        self.assertEqual(len(self.L.api.APIServer._open), 8)

    async def test_silent_connection_closed(self):
        with mock.patch.object(self.L.api, "FIRST_FRAME_S", 1.0):
            silent = await self.raw(hello=False)
            talking = await self.raw(hello=True)
            began = time.monotonic()
            self.assertTrue(await silent.closed_by_server(timeout=3), "a silent connection stayed open")
            self.assertLess(time.monotonic() - began, 2.5)
            await asyncio.sleep(0.5)
            self.assertFalse(talking.eof.is_set(), "a connection that sent a frame was closed")


class Role(ServerCase):
    """Who holds the voice role and whose commands count."""

    async def test_a_other_client_neither_takes_nor_commands(self):
        """(a) HA subscribes; another client subscribes too and sends commands."""
        ha = await self.ha()
        self.assertEqual(self.holder_peer(), HA)
        satellite = self.holder()
        other = await self.raw(OTHER)
        other.send(self.L.pb.SubscribeVoiceAssistantRequest(subscribe=True))
        await self.other_client_commands(other)
        self.assertIs(self.holder(), satellite, "the other client took the role")
        self.assert_nothing_happened()
        ha.switch_command(self.state.mute_switch_entity.key, True)
        self.assertTrue(await until(lambda: self.state.muted), "Home Assistant's mute was not obeyed")
        self.assertEqual(self.muted_events(), [{"muted": True}])

    async def test_b_role_kept_for_ha(self):
        """(b) HA's connection is closed by the Echo; the waiting other client is not promoted."""
        pb = self.L.pb
        await self.ha()
        other = await self.raw(OTHER)
        other.send(pb.SubscribeVoiceAssistantRequest(subscribe=True))
        await asyncio.sleep(0.1)
        old = self.holder()
        old._forced_refresh = True               # as PeripheralAPIServer's forced reconnect
        old._transport.close()
        self.assertTrue(await until(lambda: old not in self.state.connections))
        other.send(pb.PingRequest())
        await asyncio.sleep(0.2)
        self.assertIsNone(self.holder(), "the waiting other client was promoted")
        began = time.monotonic()
        await self.ha()
        self.assertEqual(self.holder_peer(), HA, "Home Assistant did not get the role back")
        self.assertLess(time.monotonic() - began, 2.0)
        await self.other_client_commands(other)
        self.assert_nothing_happened()

    async def test_b_reservation_runs_out(self):
        """(b) With ROLE_RESERVE_S = 2: HA gone 3 s, the other client's next ping promotes it."""
        pb = self.L.pb
        with mock.patch.object(self.L.sat, "ROLE_RESERVE_S", 2.0):
            await self.ha()
            other = await self.raw(OTHER)
            other.send(pb.SubscribeVoiceAssistantRequest(subscribe=True))
            await asyncio.sleep(0.1)
            old = self.holder()
            old._transport.close()
            self.assertTrue(await until(lambda: old not in self.state.connections))
            self.assertIsNone(self.holder())
            await asyncio.sleep(3.0)
            other.send(pb.PingRequest())
            await other.wait_for(pb.PingResponse)
            self.assertTrue(await until(lambda: self.holder_peer() == OTHER),
                            "the other client was not promoted after the reservation ran out")

    async def test_c_startup_reserved(self):
        """(c) The saved address is HA's: another client first after start gets nothing."""
        pb = self.L.pb
        self.reserve_for(HA)
        other = await self.raw(OTHER)
        self.assertIsNone(self.holder(), "the first connection took a reserved role")
        other.send(pb.SubscribeVoiceAssistantRequest(subscribe=True))
        await self.other_client_commands(other)
        self.assertIsNone(self.holder())
        self.assert_nothing_happened()
        await self.ha(subscribe=False)
        self.assertEqual(self.holder_peer(), HA, "Home Assistant did not take the reserved role")

    async def test_c_startup_unreserved(self):
        """(c) No saved address: the first connection is the satellite, as in v1.0."""
        self.assertFalse(self.L.sat.ROLE_FILE.exists())
        await self.raw(OTHER)
        self.assertEqual(self.holder_peer(), OTHER)

    async def test_d_same_address_takes_over(self):
        """(d) HA's old connection still open; a new one from its address subscribes."""
        await self.ha()
        old = self.holder()
        await self.ha()
        new = self.protocols(HA)[-1]
        self.assertIsNot(new, old)
        self.assertIn(old, self.state.connections, "the old connection should still be open")
        self.assertIs(self.holder(), new, "the new connection from HA's address is not the satellite")

    async def test_e_second_ha_waits(self):
        """(e) A second HA on another address; the first is reconnected by the Echo."""
        pb = self.L.pb
        await self.ha()
        second = await self.raw(SECOND)
        second.send(pb.SubscribeVoiceAssistantRequest(subscribe=True))
        await asyncio.sleep(0.1)
        self.assertEqual(self.holder_peer(), HA)
        old = self.holder()
        old._forced_refresh = True
        old._transport.close()
        self.assertTrue(await until(lambda: old not in self.state.connections))
        second.send(pb.PingRequest())
        await second.wait_for(pb.PingResponse)
        self.assertIsNone(self.holder(), "the second HA took the role in the gap")
        await self.ha()
        self.assertEqual(self.holder_peer(), HA, "the first HA did not get the role back")
        second.send(pb.PingRequest())
        await asyncio.sleep(0.2)
        self.assertEqual(self.holder_peer(), HA)
        await self.other_client_commands(second)
        self.assert_nothing_happened()
        self.assertEqual(self.L.sat.ROLE_FILE.read_text(encoding="ascii"), HA + "\n")

    async def test_f_non_subscribing_ha(self):
        """(f) An HA that never subscribes to voice still commands its entities."""
        ha = await self.ha(subscribe=False)
        self.assertEqual(self.holder_peer(), HA)
        ha.number_command(self.state.sensitivity_1_number_entity.key, 0.42)
        self.assertTrue(await until(lambda: abs(self.state.wake_word_1_threshold - 0.42) < 1e-6),
                        "the number command was not applied")

    async def test_f_non_subscribing_ha_reconnects_over_its_old_connection(self):
        """(f) That HA reconnects before its old connection is seen to end; then
        the old one ends. The new one carries on commanding."""
        await self.ha(subscribe=False)
        old = self.holder()
        new_ha = await self.ha(subscribe=False)
        self.assertIs(self.holder(), old)
        old._transport.close()
        self.assertTrue(await until(lambda: old not in self.state.connections))
        self.assertEqual(self.holder_peer(), HA, "nobody holds the role after the old connection ended")
        new_ha.number_command(self.state.sensitivity_1_number_entity.key, 0.37)
        self.assertTrue(await until(lambda: abs(self.state.wake_word_1_threshold - 0.37) < 1e-6),
                        "the surviving connection's number command was not applied")

    async def test_f_non_subscribing_ha_after_the_reservation(self):
        """(f) The role is kept for another address at start; a non-voice HA
        takes it with its first message after the reservation has run out."""
        with mock.patch.object(self.L.sat, "ROLE_RESERVE_S", 2.0):
            self.reserve_for(SECOND)
            ha = await self.ha(subscribe=False)
            self.assertIsNone(self.holder(), "the reserved role was given to another address")
            await asyncio.sleep(2.5)
            ha.number_command(self.state.sensitivity_1_number_entity.key, 0.33)
            self.assertTrue(await until(lambda: abs(self.state.wake_word_1_threshold - 0.33) < 1e-6),
                            "the number command was not applied after the reservation ran out")
            self.assertEqual(self.holder_peer(), HA)


class Logging(ServerCase):
    """Refusals do not flood the log, and what a voice command said
    and what was answered is in the log at debug level only."""

    def capture(self, level):
        """Every record of the linux_voice_assistant loggers, formatted, at
        the given level (as __main__ sets it from --debug)."""
        lines = []
        handler = logging.Handler(logging.DEBUG)
        handler.emit = lambda record: lines.append(
            f"{record.levelname} {record.name}: {record.getMessage()}")
        logger = logging.getLogger("linux_voice_assistant")
        before = logger.level
        logger.setLevel(level)
        logger.addHandler(handler)
        self.addCleanup(logger.setLevel, before)
        self.addCleanup(logger.removeHandler, handler)
        return lines

    async def send_events(self, ha, events):
        for event, data in events:
            ha.send_voice_assistant_event(event, data)
        await asyncio.sleep(0.2)

    def spoken(self):
        E = self.L.esphome.VoiceAssistantEventType
        return [(E.VOICE_ASSISTANT_RUN_START, {"url": "http://192.0.2.9/tts/secret-url.mp3"}),
                (E.VOICE_ASSISTANT_STT_END, {"text": "secret phrase"}),
                (E.VOICE_ASSISTANT_INTENT_END, {"conversation_id": "secret-conversation"}),
                (E.VOICE_ASSISTANT_TTS_START, {"text": "secret answer"}),
                (E.VOICE_ASSISTANT_RUN_END, {})]

    async def test_voice_data_only_at_debug(self):
        secrets = ("secret phrase", "secret answer", "secret-url", "secret-conversation")
        for level in (logging.INFO, logging.DEBUG):
            lines = self.capture(level)
            ha = await self.ha()
            await self.send_events(ha, self.spoken())
            text = "\n".join(lines)
            if level == logging.INFO:
                for secret in secrets:
                    self.assertNotIn(secret, text, f"{secret!r} is in the INFO log")
                self.assertNotIn("DEBUG", text)
            self.assertIn("Voice event: VOICE_ASSISTANT_STT_END", text,
                          "the event name is not logged at all")
            if level == logging.DEBUG:
                self.assertIn("secret phrase", text, "the transcript is not logged at DEBUG")
                self.assertIn("secret answer", text)
                self.assertIn("Voice event data: ", text)
            # The commands still work whatever the level.
            self.assertTrue(self.state.peripheral_api.named(self.L.event.STT_TEXT))
            await ha.disconnect()
            self.clients.remove(ha)
            await asyncio.sleep(0.1)
            self.state.peripheral_api.events.clear()

    async def test_voice_error_code_logged_at_info(self):
        E = self.L.esphome.VoiceAssistantEventType
        lines = self.capture(logging.INFO)
        ha = await self.ha()
        await self.send_events(ha, [(E.VOICE_ASSISTANT_ERROR,
                                     {"code": "stt-no-text-recognized", "message": "No text recognized"})])
        text = "\n".join(lines)
        self.assertIn("code=stt-no-text-recognized", text)
        self.assertIn("message=No text recognized", text)
        self.assertTrue(self.state.peripheral_api.named(self.L.event.PIPELINE_ERROR),
                        "the error no longer reaches the ring")

    async def test_refusals_rate_limited(self):
        pb = self.L.pb
        await self.ha()
        other = await self.raw(OTHER)
        records = []
        handler = logging.Handler(logging.WARNING)
        handler.emit = records.append
        logger = logging.getLogger("linux_voice_assistant")
        logger.addHandler(handler)
        self.addCleanup(logger.removeHandler, handler)
        began = time.monotonic()
        other.send(*[pb.SwitchCommandRequest(key=self.state.mute_switch_entity.key, state=True)
                        for _ in range(50)], pb.PingRequest())
        await other.wait_for(pb.PingResponse)
        self.assertLess(time.monotonic() - began, 1.0)
        self.assertFalse(self.state.muted)
        self.assertGreaterEqual(len(records), 1, "refusals were not logged at all")
        self.assertLessEqual(len(records), 11, f"{len(records)} warning lines for 50 refusals")


class WakeWordServer:
    """Serves wake-word files on 127.0.0.1, good and bad, by path:
    /good/ID.json and .tflite, /big/* (5 MiB), /redirect/* (to file:),
    /cut/ID.tflite and /cutjson/ID.json (closed mid-body), /evil/ID.json
    (names ../x.tflite), /junk/ID.json (not JSON), /oww/ID.json (an
    openWakeWord config naming an absolute path), /slow/* (a byte every 5 s),
    /stall/* (headers, then nothing), /slowhead/* (a header line a second),
    /slowchunk/* (a chunk-size line a byte a second), /redirchain/* (a redirect
    a second, without end)."""

    MODEL = b"\x00" * 60000

    def __init__(self):
        self.requests = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def send(self, body, length=None, status=200, chunk=65536):
                self.send_response(status)
                self.send_header("Content-Length", str(len(body) if length is None else length))
                self.end_headers()
                for i in range(0, len(body), chunk):
                    self.wfile.write(body[i:i + chunk])

            def do_GET(self):
                outer.requests.append(self.path)
                kind, _, name = self.path.lstrip("/").partition("/")
                stem, _, suffix = name.rpartition(".")
                config = json.dumps({"type": "micro", "wake_word": stem, "model": stem + ".tflite",
                                     "trained_languages": ["en"], "version": 2}).encode()
                try:
                    if kind in ("good", "cut") and suffix == "json":
                        self.send(config)
                    elif kind in ("good", "evil") and suffix == "tflite":
                        self.send(outer.MODEL)
                    elif kind == "evil":
                        self.send(json.dumps({"model": "../x.tflite"}).encode())
                    elif kind == "big":
                        self.send(b"\x00" * (5 * 1024 * 1024))
                    elif kind == "redirect":
                        self.send_response(302)
                        self.send_header("Location", "file:///etc/hostname")
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                    elif kind == "cut":
                        self.send(outer.MODEL[:1000], length=len(outer.MODEL))
                        self.close_connection = True
                    elif kind == "cutjson":
                        self.send(config[:10], length=len(config))
                        self.close_connection = True
                    elif kind == "slow":
                        self.send_response(200)
                        self.send_header("Content-Length", "200")
                        self.end_headers()
                        for _ in range(200):
                            self.wfile.write(b" ")
                            self.wfile.flush()
                            time.sleep(5)
                    elif kind == "stall":
                        self.send_response(200)
                        self.send_header("Content-Length", "200")
                        self.end_headers()
                        self.wfile.flush()
                        time.sleep(30)
                    elif kind == "junk" and suffix == "json":
                        self.send(b"<html>Not found</html>")
                    elif kind == "oww" and suffix == "json":
                        self.send(json.dumps({"type": "openWakeWord", "wake_word": stem,
                                              "model": "/etc/hostname"}).encode())
                    elif kind == "slowhead":
                        # A header line every second, for 30 s.
                        self.wfile.write(b"HTTP/1.1 200 OK\r\n")
                        for _ in range(30):
                            self.wfile.write(b"X-Pad: 1\r\n")
                            self.wfile.flush()
                            time.sleep(1)
                        self.close_connection = True
                    elif kind == "slowchunk":
                        # A chunked body whose first chunk-size line takes 30 s.
                        self.wfile.write(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n")
                        for _ in range(30):
                            self.wfile.write(b"0")
                            self.wfile.flush()
                            time.sleep(1)
                        self.close_connection = True
                    elif kind == "redirchain":
                        # Each hop answers after a second and sends to the next.
                        time.sleep(1)
                        hop = int(stem[4:]) + 1 if stem.startswith("hop-") else 1
                        self.send_response(302)
                        self.send_header("Location", f"/redirchain/hop-{hop}.json")
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                    else:
                        self.send(b"", status=404)
                except OSError:
                    pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class WakeWords(ServerCase):
    """External wake words offered by Home Assistant."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.web = WakeWordServer()
        self.addCleanup(self.web.close)
        self.loaded = sys.modules["pymicro_wakeword"].MicroWakeWord.loaded
        self.loaded.clear()
        self.eww_dir = self.state.download_dir / "external_wake_words"
        self.outside = [Path("/tmp/x.json"), Path("/tmp/x.tflite"),
                        self.state.download_dir / "x.json", self.tmp / "x.json"]
        self.existed = {p for p in self.outside if p.exists()}

    def assert_confined(self):
        """Nothing written outside external_wake_words, and no .part left."""
        for path in self.state.download_dir.rglob("*"):
            if path.is_file():
                self.assertEqual(path.resolve().parent, self.eww_dir.resolve(),
                                 f"{path} is outside the wake word directory")
                self.assertFalse(path.name.endswith(".part"), f"{path} was left behind")
        for path in self.outside:
            if path not in self.existed:
                self.assertFalse(path.exists(), f"{path} was written")

    async def offer(self, ha, eww_id, url):
        """HA offers one external wake word and then makes it active; returns
        the seconds until the Echo answered again."""
        word = types.SimpleNamespace(id=eww_id, wake_word="Test", trained_languages=["en"],
                                     model_type="micro", model_size=len(WakeWordServer.MODEL),
                                     model_hash="0" * 64, url=url)
        await ha.get_voice_assistant_configuration(5, external_wake_words=[word])
        began = time.monotonic()
        await ha.set_voice_assistant_configuration([eww_id])
        # HA's own 10 s timer for this request runs on the loop the download
        # holds; when the request reaches the Echo in a later read than the
        # configuration (as on Windows), it expires first. Give it the 120 s.
        pb = self.L.pb
        await ha._get_connection().send_message_await_response(
            pb.DeviceInfoRequest(), pb.DeviceInfoResponse, timeout=120)
        return time.monotonic() - began

    def active(self, eww_id):
        return eww_id in self.state.wake_words

    async def test_g_bad_ids(self):
        ha = await self.ha()
        for bad in ("../x", "/tmp/x", "a/b", ".x", "x" * 65):
            await self.offer(ha, bad, f"{self.web.base}/good/x.json")
            self.assertFalse(self.active(bad), f"wake word id {bad!r} was accepted")
            self.assertNotIn(bad, self.holder()._external_wake_words, f"wake word id {bad!r} was stored")
            # The download checks the id itself too, whoever stored it.
            word = types.SimpleNamespace(id=bad, wake_word="Test", trained_languages=["en"],
                                         model_type="micro", model_size=60000, model_hash="0" * 64,
                                         url=f"{self.web.base}/good/x.json")
            self.assertIsNone(self.holder()._download_external_wake_word(word))
        self.assertEqual(self.web.requests, [], "a download ran for an invalid id")
        self.assert_confined()

    async def test_g_bad_schemes(self):
        ha = await self.ha()
        for url in ("file:///etc/hostname", "data:,{}", "ftp://h/x"):
            await self.offer(ha, "ok_test", url)
            self.assertFalse(self.active("ok_test"), f"{url} was accepted")
            self.assertFalse((self.eww_dir / "ok_test.json").exists(), f"{url} was written")
        self.assert_confined()

    async def test_g_too_large(self):
        ha = await self.ha()
        await self.offer(ha, "ok_test", f"{self.web.base}/big/ok_test.json")
        self.assertFalse(self.active("ok_test"))
        self.assertFalse((self.eww_dir / "ok_test.json").exists(), "a 5 MiB file was kept")
        self.assert_confined()

    async def test_g_redirect_to_file(self):
        ha = await self.ha()
        await self.offer(ha, "ok_test", f"{self.web.base}/redirect/ok_test.json")
        self.assertFalse(self.active("ok_test"))
        self.assertFalse((self.eww_dir / "ok_test.json").exists(), "a redirect to file: was followed")
        self.assert_confined()

    async def test_g_closed_mid_body(self):
        ha = await self.ha()
        await self.offer(ha, "cut_test", f"{self.web.base}/cutjson/cut_test.json")
        self.assertFalse(self.active("cut_test"), "a config cut short was accepted")
        await self.offer(ha, "cut_test", f"{self.web.base}/cut/cut_test.json")
        self.assertFalse(self.active("cut_test"), "a model cut short was accepted")
        self.assertFalse((self.eww_dir / "cut_test.tflite").exists(), "a model cut short was kept")
        self.assertIn(self.holder(), self.state.connections, "Home Assistant's connection was lost")
        self.assert_confined()

    async def test_g_model_outside_directory(self):
        ha = await self.ha()
        await self.offer(ha, "evil_test", f"{self.web.base}/evil/evil_test.json")
        self.assertFalse(self.active("evil_test"), "a config naming ../x.tflite was accepted")
        self.assertEqual(self.loaded, [])
        self.assert_confined()

    async def test_g_refused_config_leaves_nothing(self):
        """A refused config is not kept for the next start to list."""
        ha = await self.ha()
        for kind in ("evil", "junk", "oww"):
            await self.offer(ha, f"{kind}_test", f"{self.web.base}/{kind}/{kind}_test.json")
            self.assertFalse(self.active(f"{kind}_test"), f"the {kind} config was accepted")
        left = sorted(p.name for p in self.eww_dir.iterdir()) if self.eww_dir.exists() else []
        self.assertEqual(left, [], "refused wake word files were kept")
        self.assertFalse(any(r.endswith(".tflite") for r in self.web.requests),
                         "a model was fetched for a refused config")
        self.assertEqual(self.loaded, [])

    async def test_g_good_and_dotted_ids(self):
        ha = await self.ha()
        for eww_id in ("ok_test", "hey.v2"):
            await self.offer(ha, eww_id, f"{self.web.base}/good/{eww_id}.json")
            self.assertTrue(self.active(eww_id), f"good wake word {eww_id} was not loaded")
            self.assertEqual((self.eww_dir / f"{eww_id}.tflite").read_bytes(), WakeWordServer.MODEL)
        self.assertEqual([p.name for p in self.loaded], ["ok_test.json", "hey.v2.json"])
        self.assert_confined()

    async def test_g_slow_server(self):
        """A byte every 5 s: refused within 45 s, and Home Assistant stays connected."""
        ha = await self.ha()
        took = await self.offer(ha, "ok_test", f"{self.web.base}/slow/ok_test.json")
        print(f"  slow server: the Echo answered again after {took:.1f}s", flush=True)
        self.assertFalse(self.active("ok_test"))
        self.assertLess(took, 45.0, "a trickling download was not cut off")
        self.assertIn(self.holder(), self.state.connections, "Home Assistant's connection was lost")
        await asyncio.wait_for(ha.device_info(), 5)
        self.assert_confined()

    async def test_g_stalled_server(self):
        """Headers and then silence: refused after one operation's timeout."""
        ha = await self.ha()
        took = await self.offer(ha, "ok_test", f"{self.web.base}/stall/ok_test.json")
        self.assertFalse(self.active("ok_test"))
        self.assertLess(took, 11.0, "a stalled download held the Echo for 11 s or more")
        await asyncio.wait_for(ha.device_info(), 5)
        self.assert_confined()

    async def test_g_not_satellite(self):
        """A client that is not the satellite gets nothing fetched."""
        pb = self.L.pb
        await self.ha()
        other = await self.raw(OTHER)
        other.send(pb.VoiceAssistantConfigurationRequest(external_wake_words=[
            pb.VoiceAssistantExternalWakeWord(id="ok_test", wake_word="Test", trained_languages=["en"],
                                              model_type="micro", model_size=60000, model_hash="0" * 64,
                                              url=f"{self.web.base}/good/ok_test.json")]))
        await other.wait_for(pb.VoiceAssistantConfigurationResponse)
        other.send(pb.VoiceAssistantSetConfiguration(active_wake_words=["ok_test"]), pb.PingRequest())
        await other.wait_for(pb.PingResponse)
        proto = self.protocols(OTHER)[0]
        eww = pb.VoiceAssistantExternalWakeWord(id="ok_test", url=f"{self.web.base}/good/ok_test.json")
        self.assertIsNone(proto._download_external_wake_word(eww))
        self.assertEqual(self.web.requests, [], "a non-satellite caused a download")
        self.assertFalse(self.active("ok_test"))
        self.assert_confined()


class WakeWordFetch(Reported, unittest.TestCase):
    """External wake words, the download function itself: one deadline for everything the
    download waits on (headers, chunk lines, redirects, a TLS handshake), with
    a 2 s operation timeout and a 3 s deadline; and the checks made before
    anything is opened."""

    @classmethod
    def setUpClass(cls):
        cls.L = lva()
        cls.web = WakeWordServer()

    @classmethod
    def tearDownClass(cls):
        cls.web.close()

    def setUp(self):
        self.sat = self.L.sat
        self.tmp = Path(tempfile.mkdtemp(dir=_TMP, prefix="lva-fetch-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        patcher = mock.patch.object(self.sat, "_EWW_OP_TIMEOUT_S", 2)
        patcher.start()
        self.addCleanup(patcher.stop)

    def timed_fetch(self, url, deadline_s=3.0):
        dest = self.tmp / "x.json"
        began = time.monotonic()
        ok = self.sat._fetch(url, dest, began + deadline_s)
        took = time.monotonic() - began
        print(f"  {url.rsplit('/', 2)[-2]}: refused={not ok} after {took:.1f}s", flush=True)
        self.assertFalse(dest.exists() and not ok)
        self.assertEqual(list(self.tmp.glob("*.part")), [])
        return ok, took

    def test_g_slow_headers_end_at_the_deadline(self):
        ok, took = self.timed_fetch(f"{self.web.base}/slowhead/x.json")
        self.assertFalse(ok)
        self.assertLess(took, 4.5, "header lines a second apart outlasted the deadline")

    def test_g_slow_chunk_line_ends_at_the_deadline(self):
        ok, took = self.timed_fetch(f"{self.web.base}/slowchunk/x.json")
        self.assertFalse(ok)
        self.assertLess(took, 4.5, "a slow chunk-size line outlasted the deadline")

    def test_g_redirect_chain_ends_at_the_deadline(self):
        ok, took = self.timed_fetch(f"{self.web.base}/redirchain/x.json", deadline_s=10.0)
        self.assertFalse(ok)
        self.assertLessEqual(self.sat._HttpOnlyRedirects.max_redirections, 4)
        self.assertLess(took, 6.5, "more than four redirects were followed")
        ok, took = self.timed_fetch(f"{self.web.base}/redirchain/x.json")
        self.assertFalse(ok)
        self.assertLess(took, 4.5, "a redirect chain outlasted the deadline")

    def test_g_stalled_tls_handshake_ends_at_the_deadline(self):
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(4)
        self.addCleanup(listener.close)
        with mock.patch.object(self.sat, "_EWW_OP_TIMEOUT_S", 10):
            ok, took = self.timed_fetch(f"https://127.0.0.1:{listener.getsockname()[1]}/x.json")
        self.assertFalse(ok)
        self.assertLess(took, 4.5, "a TLS handshake that never answers outlasted the deadline")

    def test_g_ordinary_download_still_works(self):
        ok, took = self.timed_fetch(f"{self.web.base}/good/x.json")
        self.assertTrue(ok)
        self.assertEqual(json.loads((self.tmp / "x.json").read_text())["model"], "x.tflite")

    def test_g_scheme_checked_before_anything_is_opened(self):
        with mock.patch.object(self.sat, "_OPENER") as opener:
            for url in ("file:///etc/hostname", "data:,{}", "ftp://h/x", "http:///x", ""):
                self.assertFalse(self.sat._fetch(url, self.tmp / "x.json", time.monotonic() + 3))
        opener.open.assert_not_called()

    def test_g_redirect_handler_refuses_other_schemes(self):
        from urllib.error import URLError
        from urllib.request import Request
        handler = self.sat._HttpOnlyRedirects()
        req = Request("http://127.0.0.1/x.json")
        for target in ("file:///etc/hostname", "ftp://h/x", "data:,{}"):
            with self.assertRaises(URLError, msg=target):
                handler.redirect_request(req, None, 302, "Found", {}, target)
        self.assertIsNotNone(handler.redirect_request(req, None, 302, "Found", {}, "http://127.0.0.1/y.json"))


class WakeWordStartup(Reported, unittest.TestCase):
    """The downloaded wake words listed at start-up: a file that is not a
    usable config is skipped, never fatal, and never names a model elsewhere."""

    def test_g_startup_scan(self):
        L = lva()
        tmp = Path(tempfile.mkdtemp(dir=_TMP, prefix="lva-scan-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        files = {
            "good": {"type": "micro", "wake_word": "Good", "model": "good.tflite",
                     "trained_languages": ["en"], "micro": {"probability_cutoff": 0.9}},
            "oww": {"type": "openWakeWord", "wake_word": "x", "model": "/etc/hostname"},
            "abs": {"type": "micro", "wake_word": "x", "model": "/etc/hostname"},
            "up": {"type": "micro", "wake_word": "x", "model": "../up.tflite"},
            "other": {"type": "micro", "wake_word": "x", "model": "good.tflite"},
            "noname": {"type": "micro", "model": "noname.tflite"},
            "list": [1, 2],
        }
        for name, config in files.items():
            (tmp / f"{name}.json").write_text(json.dumps(config), encoding="utf-8")
        (tmp / "junk.json").write_text("<html>", encoding="utf-8")
        (tmp / "binary.json").write_bytes(b"\xff\xfe\x00")
        found = L.sat.find_external_wake_words(tmp)
        self.assertEqual(sorted(found), ["good"])
        good = found["good"]
        self.assertEqual(good.wake_word_path, tmp / "good.json")
        self.assertEqual(good.type, L.models.WakeWordType.MICRO_WAKE_WORD)
        self.assertEqual(good.probability_cutoff, 0.9)
        self.assertEqual(L.sat.find_external_wake_words(tmp / "missing"), {})


class HomeAssistantStillWorks(ServerCase):
    """Home Assistant connects, subscribes, runs a voice pipeline, announces,
    sets the volume and mutes, with aioesphomeapi's client."""

    async def test_ordinary_use(self):
        esphome = self.L.esphome
        ha = await self.ha()
        self.assertEqual(self.holder_peer(), HA)
        info = await ha.device_info()
        self.assertEqual(info.name, "biscuit-test")
        entities, _ = await ha.list_entities_services()
        media = next(e for e in entities if e.object_id == "linux_voice_assistant_media_player")
        mute = next(e for e in entities if e.object_id == "mute")

        # A voice run: the wake word on the Echo, audio to HA, HA's events back.
        satellite = self.holder()
        satellite.wakeup(types.SimpleNamespace(wake_word="alexa", id="alexa"))
        self.assertTrue(await until(lambda: self.ha_starts == ["alexa"]), "HA was not asked to start a run")
        await asyncio.sleep(0.05)
        satellite.handle_audio(b"\x01\x00" * 160)
        self.assertTrue(await until(lambda: len(self.ha_audio) == 1), "HA got no audio")
        kind = esphome.VoiceAssistantEventType
        tts = "http://192.0.2.8/reply.flac"
        for event, data in ((kind.VOICE_ASSISTANT_RUN_START, {"url": tts}),
                            (kind.VOICE_ASSISTANT_STT_VAD_END, {}),
                            (kind.VOICE_ASSISTANT_STT_END, {"text": "what time is it"}),
                            (kind.VOICE_ASSISTANT_INTENT_START, {}),
                            (kind.VOICE_ASSISTANT_INTENT_END, {}),
                            (kind.VOICE_ASSISTANT_TTS_START, {"text": "It is noon"}),
                            (kind.VOICE_ASSISTANT_TTS_END, {"url": tts}),
                            (kind.VOICE_ASSISTANT_RUN_END, {})):
            ha.send_voice_assistant_event(event, data)
        self.assertTrue(await until(lambda: tts in self.state.tts_player.played), "the reply was not played")
        self.assertTrue(await until(lambda: len(self.ha_announced) >= 1), "HA was not told the reply ended")

        # An announcement.
        finished = await ha.send_voice_assistant_announcement_await_response(
            "http://192.0.2.8/dinner.flac", 5, text="Dinner is ready")
        self.assertIsNotNone(finished)
        self.assertIn(["http://192.0.2.8/dinner.flac"], self.state.tts_player.played)

        # The volume.
        ha.media_player_command(media.key, volume=0.25)
        self.assertTrue(await until(lambda: abs(self.state.media_player_entity.volume - 0.25) < 1e-6),
                        "the volume was not set")
        self.assertTrue(await until(lambda: any(
            getattr(s, "key", None) == media.key and abs(getattr(s, "volume", -1) - 0.25) < 1e-6
            for s in self.ha_states)), "HA did not see the new volume")

        # The mute switch.
        ha.switch_command(mute.key, True)
        self.assertTrue(await until(lambda: self.state.muted), "the mute switch was not obeyed")

    async def every_start(self, ha):
        """Starts a run each way the Echo can and returns the VoiceAssistantRequest
        messages the satellite sent, in _START_PATHS order. Each run is ended by
        HA's events; the third start is the continued conversation of the second
        run."""
        kind = self.L.esphome.VoiceAssistantEventType
        satellite = self.holder()
        sent = []
        real = satellite.send_messages

        def spy(msgs):
            msgs = list(msgs)
            sent.extend(m for m in msgs if isinstance(m, self.L.pb.VoiceAssistantRequest))
            real(msgs)

        satellite.send_messages = spy
        self.addCleanup(vars(satellite).pop, "send_messages", None)
        self.state.continue_conversation_delay = 0.05
        word = types.SimpleNamespace(wake_word="alexa", id="alexa")

        async def started(count):
            self.assertTrue(await until(lambda: len(self.ha_starts) == count),
                            f"HA was not asked to start a run: {_START_PATHS[count - 1]}")

        async def run(*events):
            for event, data in ((kind.VOICE_ASSISTANT_RUN_START, {}), *events):
                ha.send_voice_assistant_event(event, data)

        async def ended():
            ha.send_voice_assistant_event(kind.VOICE_ASSISTANT_RUN_END, {})
            self.assertTrue(await until(lambda: not satellite._pipeline_active), "the run did not end")

        self.state.listen_during_wake_sound = True
        satellite.wakeup(word)
        await started(1)
        await run()
        await ended()
        self.state.listen_during_wake_sound = False
        satellite.wakeup(word)
        await started(2)
        tts = "http://192.0.2.8/reply.flac"
        await run((kind.VOICE_ASSISTANT_INTENT_END, {"continue_conversation": "1"}),
                  (kind.VOICE_ASSISTANT_TTS_END, {"url": tts}))
        ha.send_voice_assistant_event(kind.VOICE_ASSISTANT_RUN_END, {})
        await started(3)
        await run()
        await ended()
        satellite.start_listening()
        await started(4)
        await run()
        await ended()
        self.assertEqual(len(sent), 4, sent)
        return sent

    async def test_every_start_sends_audio_settings(self):
        """HA 2026.12 applies the start request's audio settings to the command
        audio; with none, aioesphomeapi reads volume_multiplier 0.0 and speech to
        text hears silence. Every start asks for no processing and volume 1.0,
        on the wire and as HA's client reads it. The continued conversation
        sends no wake word phrase on v1.0.x, as before."""
        from aioesphomeapi.model import VoiceAssistantAudioSettings
        ha = await self.ha()
        sent = await self.every_start(ha)
        self.assertEqual(self.ha_starts, ["alexa", "alexa", None, None])     # the client turns "" into None
        wanted = VoiceAssistantAudioSettings(noise_suppression_level=0, auto_gain=0, volume_multiplier=1.0)
        self.assertEqual([m.wake_word_phrase for m in sent], ["alexa", "alexa", "", ""])
        for path, request, seen in zip(_START_PATHS, sent, self.ha_start_settings, strict=True):
            self.assertTrue(request.start, path)
            self.assertTrue(request.HasField("audio_settings"), f"{path}: no audio settings")
            settings = request.audio_settings
            self.assertEqual((settings.noise_suppression_level, settings.auto_gain, settings.volume_multiplier),
                             (0, 0, 1.0), path)
            self.assertEqual(seen, wanted, f"{path}: HA's client read {seen}")

    async def test_start_requests_decode_under_ha_2026_12_library(self):
        """The bytes of every start request, read as Home Assistant 2026.12's
        client reads them: aioesphomeapi 46.30.0 (what 2026.12.0b2 pins) in the
        interpreter AIOESPHOMEAPI_HA_PYTHON names, api_pb2 then
        VoiceAssistantCommand.from_pb. Each gives 0, 0 and volume_multiplier 1.0."""
        python = os.environ.get("AIOESPHOMEAPI_HA_PYTHON")
        if not python:
            self.skipTest("AIOESPHOMEAPI_HA_PYTHON is not set (a Python with aioesphomeapi 46.30.0)")
        ha = await self.ha()
        sent = await self.every_start(ha)
        payload = "\n".join(m.SerializeToString().hex() for m in sent)
        run = await asyncio.to_thread(subprocess.run, [python, "-I", "-B", "-c", _HA_DECODE], input=payload,
                                      capture_output=True, text=True, timeout=60)
        self.assertEqual(run.returncode, 0, run.stderr)
        lines = run.stdout.splitlines()
        print(f"  decoded with {lines[0]}", flush=True)
        name, _, version = lines[0].partition(" ")
        self.assertEqual(name, "aioesphomeapi")
        self.assertGreaterEqual(int(version.split(".")[0]), 46, "not the library Home Assistant 2026.12 uses")
        self.assertEqual(lines[1:], ["0 0 1.0"] * 4, list(zip(_START_PATHS, lines[1:])))

    async def test_unknown_voice_event_type_dropped(self):
        """An event type this library does not know (13 is WAKE_WORD_REJECTED in
        aioesphomeapi 46.27 and newer, not in 45.3.1) is dropped with a debug
        line. The connection stays open and the next event still counts."""
        kind = self.L.esphome.VoiceAssistantEventType
        self.assertIsNone(kind.convert(13), "this library knows type 13: use a type it does not know")
        lines = []
        handler = logging.Handler(logging.DEBUG)
        handler.emit = lambda record: lines.append(record.getMessage())
        logger = logging.getLogger("linux_voice_assistant")
        self.addCleanup(logger.setLevel, logger.level)
        self.addCleanup(logger.removeHandler, handler)
        logger.setLevel(logging.DEBUG)
        logger.addHandler(handler)
        loop_errors = []
        asyncio.get_running_loop().set_exception_handler(lambda loop, context: loop_errors.append(context))
        ha = await self.ha()
        satellite = self.holder()
        ha.send_voice_assistant_event(13, {})
        ha.send_voice_assistant_event(kind.VOICE_ASSISTANT_STT_END, {"text": "after the unknown event"})
        self.assertTrue(await until(lambda: self.state.peripheral_api.named(self.L.event.STT_TEXT)),
                        "the event after the unknown one was not handled")
        self.assertIn("Ignoring voice event of unknown type 13", lines)
        self.assertIn(satellite, self.state.connections, "the Echo closed Home Assistant's connection")
        self.assertIs(self.holder(), satellite, "Home Assistant lost the role")
        self.assertEqual((await asyncio.wait_for(ha.device_info(), 5)).name, "biscuit-test")
        self.assertEqual([c.get("message") for c in loop_errors], [])


_START_PATHS = ("wake word during the chime", "wake word after the chime", "continued conversation", "button")

_HA_DECODE = '''
import sys
from importlib.metadata import version
from aioesphomeapi import api_pb2
from aioesphomeapi.model import VoiceAssistantCommand
print("aioesphomeapi", version("aioesphomeapi"))
for line in sys.stdin.read().split():
    command = VoiceAssistantCommand.from_pb(api_pb2.VoiceAssistantRequest.FromString(bytes.fromhex(line)))
    settings = command.audio_settings
    print(settings.noise_suppression_level, settings.auto_gain, settings.volume_multiplier)
'''


_BIND_CHILD = '''
import socket
from typing import Optional

%s


def attempt(bind):
    server = listening_socket("192.0.2.1", 0, bind)
    port = server.getsockname()[1]
    client = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    client.settimeout(3)
    client.bind(("198.51.100.1", 0))
    try:
        client.connect(("192.0.2.1", port))
        return "connected"
    except ConnectionRefusedError:
        return "refused"
    except OSError as err:
        return "error " + str(err)
    finally:
        client.close()
        server.close()


print("bound", attempt("d0"))
print("unbound", attempt(None))
'''

_NETNS = ("ip link set lo up && ip link add d0 type dummy && ip addr add 192.0.2.1/24 dev d0 && "
          "ip link set d0 up && ip link add d1 type dummy && ip addr add 198.51.100.1/24 dev d1 && "
          "ip link set d1 up && exec \"$0\" -I -c \"$1\"")


class Bind(Reported, unittest.TestCase):
    """The API listens on one interface. A network namespace without
    root (unshare -rn) with dummy interfaces d0 (192.0.2.1/24) and d1
    (198.51.100.1/24); a client bound to 198.51.100.1 reaches 192.0.2.1 over
    lo. Only listening_socket() from __main__.py is run, so nothing but the
    standard library is needed."""

    def test_j_bind_interface(self):
        import ast
        if not shutil.which("unshare") or not shutil.which("ip"):
            self.skipTest("unshare or ip is missing")
        source = (DEV / "lva-src" / "__main__.py").read_text(encoding="utf-8")
        function = next(node for node in ast.parse(source).body
                        if isinstance(node, ast.FunctionDef) and node.name == "listening_socket")
        child = _BIND_CHILD % ast.get_source_segment(source, function)
        probe = subprocess.run(["unshare", "-rn", "true"], capture_output=True)
        if probe.returncode != 0:
            self.skipTest("unshare -rn is not permitted here: " + probe.stderr.decode(errors="replace").strip())
        run = subprocess.run(["unshare", "-rn", "sh", "-c", _NETNS, sys.executable, child],
                             capture_output=True, text=True, timeout=60)
        self.assertEqual(run.returncode, 0, run.stderr)
        result = dict(line.split(" ", 1) for line in run.stdout.splitlines())
        # Refused or unanswered (WSL's kernel drops the SYN): either way not reached.
        self.assertIn(result.get("bound"), ("refused", "error timed out"),
                      "a client from another interface reached the bound socket")
        self.assertEqual(result.get("unbound"), "connected", "without the bind the client should connect")

    def test_j_main_passes_the_interface(self):
        """main() hands --bind-interface to listening_socket(), and the option
        exists with no default (the init script supplies it)."""
        import ast
        source = (DEV / "lva-src" / "__main__.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        main = next(node for node in tree.body
                    if isinstance(node, ast.AsyncFunctionDef) and node.name == "main")
        calls = [node for node in ast.walk(main) if isinstance(node, ast.Call)
                 and isinstance(node.func, ast.Name) and node.func.id == "listening_socket"]
        self.assertEqual(len(calls), 1, "main() should open the API socket in one place")
        args = [ast.unparse(a) for a in calls[0].args] + \
               [f"{k.arg}={ast.unparse(k.value)}" for k in calls[0].keywords]
        self.assertIn("args.bind_interface", " ".join(args),
                      f"listening_socket() is called without the interface: {args}")
        options = [node for node in ast.walk(tree) if isinstance(node, ast.Call)
                   and isinstance(node.func, ast.Attribute) and node.func.attr == "add_argument"
                   and node.args and isinstance(node.args[0], ast.Constant)
                   and node.args[0].value == "--bind-interface"]
        self.assertEqual(len(options), 1, "no --bind-interface option")
        default = {k.arg: k.value for k in options[0].keywords}.get("default")
        self.assertTrue(default is None or (isinstance(default, ast.Constant) and default.value is None))

    def test_g_main_checks_downloaded_wake_words(self):
        """The start-up list takes downloaded wake words only through
        find_external_wake_words(), never through the unchecked directory scan."""
        import ast
        source = (DEV / "lva-src" / "__main__.py").read_text(encoding="utf-8")
        main = next(node for node in ast.parse(source).body
                    if isinstance(node, ast.AsyncFunctionDef) and node.name == "main")
        text = ast.unparse(main)
        self.assertIn("find_external_wake_words(args.download_dir / 'external_wake_words')", text)
        self.assertNotIn("wake_word_dirs.append(args.download_dir", text,
                         "the download directory is scanned unchecked")

    def test_j_init_script(self):
        """The init script's VA_BIND_IFACE and VA_EXTRA_ARGS, under busybox ash."""
        busybox = shutil.which("busybox")
        if not busybox:
            self.skipTest("busybox is missing")
        initd = DEV / "biscuit-voice-assistant.initd"
        check = subprocess.run([busybox, "sh", "-n", str(initd)], capture_output=True, text=True)
        self.assertEqual(check.returncode, 0, check.stderr)
        cases = (({}, "--bind-interface wlan0"), ({"VA_IFACE": "eth9"}, "--bind-interface eth9"),
                 ({"VA_BIND_IFACE": "wlan1"}, "--bind-interface wlan1"), ({"VA_BIND_IFACE": "any"}, None))
        for env, wanted in cases:
            full = {"PATH": "/nonexistent", **env}
            run = subprocess.run([busybox, "sh", "-c", '. "$1" && printf "%s\\n" "$command_args"', "sh", str(initd)],
                                 capture_output=True, text=True, env=full)
            self.assertEqual(run.returncode, 0, run.stderr)
            args = run.stdout.split()
            if wanted is None:
                self.assertNotIn("--bind-interface", args, f"{env}: {run.stdout}")
            else:
                at = args.index("--bind-interface")
                self.assertEqual(" ".join(args[at:at + 2]), wanted, f"{env}: {run.stdout}")
                self.assertEqual(args.count("--bind-interface"), 1)
            self.assertNotIn("--debug", args, f"{env}: --debug without VA_EXTRA_ARGS")
        # VA_EXTRA_ARGS lands in the command line, once, and the rest is intact.
        run = subprocess.run([busybox, "sh", "-c", '. "$1" && printf "%s\\n" "$command_args"', "sh", str(initd)],
                             capture_output=True, text=True,
                             env={"PATH": "/nonexistent", "VA_EXTRA_ARGS": "--debug"})
        self.assertEqual(run.returncode, 0, run.stderr)
        args = run.stdout.split()
        self.assertEqual(args.count("--debug"), 1, run.stdout)
        self.assertIn("--bind-interface", args)
        self.assertIn("--listen-during-wake-sound", args)


if __name__ == "__main__":
    if sys.platform == "win32" and sys.version_info < (3, 13):
        # Older unittest ignores loop_factory: the server cases would run on
        # the proactor loop, which keeps a connection the Echo would close.
        sys.exit("On Windows this test needs Python 3.13 or newer (see the docstring)")
    unittest.main(verbosity=2)
