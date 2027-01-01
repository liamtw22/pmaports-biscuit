#!/usr/bin/env python3
"""The voice satellite's ESPHome API (device-amazon-biscuit lva-src), on
linux-voice-assistant v2.2.1: frames and connection limits, who may command
and who holds the voice role, external wake-word downloads, the stored wake
words and preferences that an Echo updated from v1.x brings along, the
timer list (#417, now timers.py), and Home Assistant's ordinary use (with the
audio settings of every voice start, which Home Assistant 2026.12 applies),
the run watchdog and a wake word that stays off (CS3), and the encrypted
connection (N-1: plain and encrypted clients on one port, the read-only key
loader, Require, the encrypted path's limits, no key set from the API),
checked against the real protocol code with no Echo. Home Assistant is
aioesphomeapi's own APIClient; wake words come from a local http.server.
The slow-server case takes about 45 seconds. The Bind cases check the API's
interface bind in a network namespace (unshare -rn, iproute2) and the init
script under busybox; they need only the standard library and skip where
those are not available. The update entity (CS14) is also run from the LED
agent's own message (biscuit-va-leds.py, imported from the device folder)
to Home Assistant's client, and its Install and Check from that client to
the agent and back. The firmware version Home Assistant shows (F1) is
compared with the settings page's naming (biscuit_system, from the device
folder) and the Bluetooth proxy's.

Run from the repository root, in a throwaway virtual environment holding
aioesphomeapi==46.33.0 (the version voice-venv-requirements.txt pins), the
versions biscuit-voice.requirements.lock gives its dependencies, and ifaddr
(zeroconf needs it; the Echo has Alpine's):

    python3 -I tools/tests/lva/test_api_hardening.py -v [Class[.test]]

(Run as a script: with -I, "-m unittest PATH" cannot import the file.)

Two kinds of class. The server classes (every ServerCase: Frames, Role,
Logging, WakeWords, HomeAssistantStillWorks and the ones after it) and the
classes that import __main__ (lva_main(); their docstrings say so) need
aioesphomeapi and are skipped without it, each with a SKIP line: a skip is a
case not run. The others need only the standard library: without
aioesphomeapi a stand-in of the few names
their modules import from it (aioesphomeapi.api_pb2 message classes as plain
records, and VoiceAssistantTimerEventType) is installed first, never beside
the real library. Where those classes ran, and with which library, is printed
at the start.

Python 3.13 or newer. Written for Linux, where the Echo runs, and Windows;
so far the server cases have run on Windows only. There they run on a
selector event loop, as the Echo's does; Python before 3.13 cannot be given
that loop, so the file refuses to run under it on Windows. The Bind cases
skip on Windows: run those under WSL, where they need only the standard
library (Python 3.10 will do):
python3 -I -B tools/tests/lva/test_api_hardening.py -v Bind. The start
request decode case reads the bytes with aioesphomeapi 46.30.0 (what Home
Assistant 2026.12.0b2 pins) in the interpreter AIOESPHOMEAPI_HA_PYTHON names,
and skips without it: a release run sets it. The .v1 backup case reads the
v1.1.18 port's models.py with git (git show d6382cb:...). Temporary files go
under BISCUIT_TEST_TMP when it is set.

The package tree is built the way the APKBUILD builds it: the pure-Python
linux_voice_assistant files out of biscuit-voice-venv.tar.gz, which holds
pristine upstream v2.2.1 (built by build-voice-venv.sh; its dist-info is
found by glob), upstream's peripheral_api/ package deleted (it would shadow
lva-src/peripheral_api.py), then lva-src/*.py on top, each file where the
APKBUILD installs it (pipeline_standard.py as pipeline/standard.py,
pipeline_wake_word_verification.py as pipeline/wake_word_verification.py,
wake_word_download.py as wake_word/download.py, libmpv.py as
player/libmpv.py, the rest at the top). A tarball that holds another commit is refused,
because the lva-src files are meant for v2.2.1's other files; LVA_UPSTREAM=DIR
(a checkout of v2.2.1 with DIR/linux_voice_assistant, or the bundle's
site-packages) replaces the tarball's files. LVA_TREE=DIR uses an
already-built tree (DIR/linux_voice_assistant) instead. The microphone,
wake-word engines, mpv, PulseAudio and the peripheral agent are stubs.
Servers listen on 127.0.0.1 only; other clients come from 127.0.0.2/.3.

Every case prints PASS, FAIL or SKIP with its name, beside unittest's report.
Lines starting RECORD state what a case measured where the specification asks
for the result to be recorded (which of two wake words wins, whether v1.1.18
starts with a migrated preferences file).
"""

import ast
import asyncio
import atexit
import base64
import binascii
import dataclasses
import enum
import importlib.util
import json
import logging
import os
import re
import shutil
import socket
import stat
import subprocess
import sys
import tarfile
import tempfile
import textwrap
import threading
import time
import types
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable, Optional
from unittest import mock

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
DEV = REPO / "device" / "testing" / "device-amazon-biscuit"
_SITE = "linux-voice-assistant/lib/python3.15/site-packages/"
_UPSTREAM_COMMIT = "a9363adc83906b06fe9829e9a89f37b4922293fb"      # linux-voice-assistant v2.2.1
# The dist-info is found by glob, never by a version (v2.2.1 is built from a git tag: no 0.0.0).
_DIST_INFO_GLOB = re.compile(re.escape(_SITE) + r"linux_voice_assistant-[^/]+\.dist-info/direct_url\.json$")
# lva-src is flat; where each file lands inside linux_voice_assistant/ (the APKBUILD's case).
_INSTALL_AS = {
    "pipeline_standard.py": "pipeline/standard.py",
    "pipeline_wake_word_verification.py": "pipeline/wake_word_verification.py",
    "wake_word_download.py": "wake_word/download.py",
    "libmpv.py": "player/libmpv.py",
}
_V1_COMMIT = "d6382cb"     # the port on linux-voice-assistant v1.1.18 (v1.0.x of the port)
HA = "127.0.0.1"          # Home Assistant
OTHER = "127.0.0.2"    # another client on the network
SECOND = "127.0.0.3"      # a second Home Assistant
_TMP = os.environ.get("BISCUIT_TEST_TMP") or None   # where temporary files go
# Whether the real aioesphomeapi is installed, decided before any stand-in exists.
_HAVE_ESPHOME = importlib.util.find_spec("aioesphomeapi") is not None
_NO_ESPHOME = "aioesphomeapi is not installed here (see the docstring): not run"
# N-1: synthetic API encryption keys (never a real one), and the key as the settings page writes it.
_KEY = bytes(range(32))
_KEY_TEXT = base64.b64encode(_KEY).decode("ascii")
_OTHER_KEY = bytes(range(1, 33))
_NOISE_PROTOCOL = b"Noise_NNpsk0_25519_ChaChaPoly_SHA256"


# ---------------------------------------------------------------------------
# The package under test
# ---------------------------------------------------------------------------

def build_tree() -> Path:
    """The installed linux_voice_assistant package, as the APKBUILD makes it."""
    if os.environ.get("LVA_TREE"):
        return Path(os.environ["LVA_TREE"])
    root = Path(tempfile.mkdtemp(dir=_TMP, prefix="lva-tree-"))
    atexit.register(shutil.rmtree, root, True)
    pkg = root / "linux_voice_assistant"
    if os.environ.get("LVA_UPSTREAM"):
        shutil.copytree(Path(os.environ["LVA_UPSTREAM"]) / "linux_voice_assistant", pkg,
                        ignore=shutil.ignore_patterns("__pycache__"))
    else:
        prefix = _SITE + "linux_voice_assistant/"
        with tarfile.open(DEV / "biscuit-voice-venv.tar.gz") as tar:
            infos = [m for m in tar.getmembers() if _DIST_INFO_GLOB.search(m.name)]
            if len(infos) != 1:
                raise RuntimeError(f"biscuit-voice-venv.tar.gz holds {len(infos)} linux_voice_assistant "
                                   "dist-info direct_url.json files, not exactly one")
            commit = json.loads(tar.extractfile(infos[0]).read())["vcs_info"]["commit_id"]
            if commit != _UPSTREAM_COMMIT:
                raise RuntimeError(
                    f"biscuit-voice-venv.tar.gz holds linux-voice-assistant {commit[:12]}, not "
                    f"{_UPSTREAM_COMMIT[:12]} (v2.2.1): it has not been rebuilt yet "
                    "(device/testing/device-amazon-biscuit/build-voice-venv.sh); "
                    "set LVA_UPSTREAM to a v2.2.1 checkout to test before that")
            for member in tar:
                if member.isfile() and member.name.startswith(prefix) and member.name.endswith(".py"):
                    dest = root / member.name[len(_SITE):]
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_bytes(tar.extractfile(member).read())
    # As the APKBUILD does: upstream's peripheral_api/ package (#614) goes before
    # lva-src is laid over; a package would win over lva-src/peripheral_api.py.
    shutil.rmtree(pkg / "peripheral_api", ignore_errors=True)
    for src in sorted((DEV / "lva-src").glob("*.py")):
        dest = pkg / _INSTALL_AS.get(src.name, src.name)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dest)
    if (pkg / "peripheral_api").exists():
        raise RuntimeError("linux_voice_assistant/peripheral_api/ is still in the tree")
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
    # v2.0.0's Sendspin stream ducker (sendspin/pulse_stream_ducker.py) talks to
    # PulseAudio; the bridge is off on the Echo (--enable-sendspin-bridge 0).
    module("pulsectl", PulseError=Exception)
    module("pulsectl_asyncio", PulseAsync=_Inert)


def _install_esphome_stand_in() -> None:
    """For the classes that need only the standard library, when aioesphomeapi is
    not installed: the names their modules import from it. Message classes are
    plain records; VoiceAssistantTimerEventType has the values of api.proto."""
    assert not _HAVE_ESPHOME, "never beside the real library"

    class _Record:
        def __init__(self, **fields):
            self.__dict__.update(fields)

    api_pb2 = types.ModuleType("aioesphomeapi.api_pb2")

    def message_class(name):
        if name.startswith("__"):
            raise AttributeError(name)
        cls = type(name, (_Record,), {})
        setattr(api_pb2, name, cls)
        return cls

    api_pb2.__getattr__ = message_class

    class VoiceAssistantTimerEventType(enum.IntEnum):
        VOICE_ASSISTANT_TIMER_STARTED = 0
        VOICE_ASSISTANT_TIMER_UPDATED = 1
        VOICE_ASSISTANT_TIMER_CANCELLED = 2
        VOICE_ASSISTANT_TIMER_FINISHED = 3

    model = types.ModuleType("aioesphomeapi.model")
    model.VoiceAssistantTimerEventType = VoiceAssistantTimerEventType
    package = types.ModuleType("aioesphomeapi")
    package.__path__ = []
    package.api_pb2, package.model, package.STAND_IN = api_pb2, model, True
    sys.modules.update({"aioesphomeapi": package, "aioesphomeapi.api_pb2": api_pb2, "aioesphomeapi.model": model})


_LVA = None
_LIGHT = None


def lva():
    """The modules under test, imported once per run. Needs aioesphomeapi."""
    global _LVA
    if not _HAVE_ESPHOME:
        raise unittest.SkipTest(_NO_ESPHOME)
    if _LVA is None:
        root = build_tree()
        _install_stubs()
        sys.path.insert(0, str(root))
        import linux_voice_assistant.api_server as api_server
        import linux_voice_assistant.models as models
        import linux_voice_assistant.satellite as satellite
        import linux_voice_assistant.wake_word.download as wake_word_download
        from linux_voice_assistant.peripheral_api import LVAEvent
        import aioesphomeapi
        from aioesphomeapi import api_pb2
        from aioesphomeapi._frame_helper.packets import make_plain_text_packets
        _LVA = types.SimpleNamespace(api=api_server, models=models, sat=satellite, pb=api_pb2,
                                     packets=make_plain_text_packets, root=root, event=LVAEvent,
                                     esphome=aioesphomeapi, wwd=wake_word_download)
    return _LVA


def lva_light():
    """The modules that need only the standard library: with aioesphomeapi, the
    same package lva() imports; without it, imported over the stand-in."""
    global _LIGHT
    if _LIGHT is None:
        if _HAVE_ESPHOME:
            root = lva().root
        else:
            root = build_tree()
            _install_stubs()
            _install_esphome_stand_in()
            sys.path.insert(0, str(root))
        import linux_voice_assistant.migrations as migrations
        import linux_voice_assistant.models as models
        import linux_voice_assistant.qualification_v1 as qualification_v1
        import linux_voice_assistant.timers as timers
        import linux_voice_assistant.wake_word.download as wake_word_download
        import linux_voice_assistant.wake_word.names as wake_word_names
        import linux_voice_assistant.wake_word.wake_word as wake_word
        from linux_voice_assistant.peripheral_api import LVAEvent
        _LIGHT = types.SimpleNamespace(models=models, migrations=migrations, ww=wake_word, wwd=wake_word_download,
                                       names=wake_word_names, timers=timers, alarm=timers,
                                       hat=timers.TimerSync, q=qualification_v1, event=LVAEvent, root=root,
                                       stand_in=not _HAVE_ESPHOME)
        print(f"  (standard-library classes: {'aioesphomeapi stand-in' if _LIGHT.stand_in else 'aioesphomeapi'}, "
              f"tree {root})", flush=True)
    return _LIGHT


def lva_main():
    """linux_voice_assistant.__main__ of the tree lva() built, imported as a module
    (main() is not run; the hardware modules are the stubs). Needs aioesphomeapi."""
    lva()
    import linux_voice_assistant.__main__ as main_module
    return main_module


_AGENT = {}


def va_agent():
    """The LED agent, biscuit-va-leds.py, imported from the device folder as
    tools/tests/test_va_gestures.py imports it (its /usr/bin modules from the
    device folder, its __main__ block not run); SkipTest when this host cannot."""
    if "skip" in _AGENT:
        raise unittest.SkipTest(_AGENT["skip"])
    if "mod" not in _AGENT:
        real_spec = importlib.util.spec_from_file_location

        def spec_for(name, location=None, *args, **kwargs):
            if str(location).startswith("/usr/bin/"):
                location = DEV / str(location)[len("/usr/bin/"):]
            return real_spec(name, location, *args, **kwargs)

        sys.path.insert(0, str(DEV))
        try:
            with mock.patch.object(importlib.util, "spec_from_file_location", spec_for):
                spec = real_spec("biscuit_va_leds_in_harness", DEV / "biscuit-va-leds.py")
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
        except Exception as err:  # noqa: BLE001 - reported as the skip reason
            _AGENT["skip"] = f"cannot import biscuit-va-leds.py on this host: {err!r}"
            raise unittest.SkipTest(_AGENT["skip"])
        finally:
            sys.path.remove(str(DEV))
        _AGENT["mod"] = mod
    return _AGENT["mod"]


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


class RecordingPlayer(FakePlayer):
    """A music player that plays (not paused) and records how it is ducked."""

    def __init__(self, playing=True):
        super().__init__()
        self.is_playing = playing
        self.is_paused = False
        self.ducks = []
        self.unducks = []

    def duck(self, *args, **kwargs):
        self.ducks.append(kwargs)

    def unduck(self, *args, **kwargs):
        self.unducks.append(kwargs)


class DuckOrderPlayer(FakePlayer):
    """A music player that records duck/unduck in order, and how often the set of owners was empty."""

    def __init__(self):
        super().__init__()
        self.calls = []
        self.owners = set()
        self.empty_moments = 0

    def duck(self, *args, owner=None, **kwargs):
        self.calls.append(("duck", owner))
        self.owners.add(owner)

    def unduck(self, *args, owner=None, **kwargs):
        self.calls.append(("unduck", owner))
        self.owners.discard(owner)
        if not self.owners:
            self.empty_moments += 1


class FakePeripheralAPI:
    """Records every event the satellite emits."""

    def __init__(self):
        self.events = []
        self.entity_generation = 0
        self.refreshed = 0
        self._loop = None

    def emit_event_sync(self, event, data=None):
        # v2.2.1's satellite emits LVA_STATUS (#720); the port's peripheral_api drops it before it
        # sends anything (test_lva_status_is_never_sent_to_a_peripheral), so the fake does the same.
        if getattr(event, "value", event) == "lva_status":
            return
        self.events.append((event, data))

    def refresh_status_sync(self):
        self.refreshed += 1

    def request_hardware_mute_sync(self, muted):
        pass

    def named(self, wanted):
        return [data for event, data in self.events if event == wanted]


_WAKE_WORD_DIRS = [f"{origin}/{engine}" for origin in ("internal", "downloaded", "custom")
                   for engine in ("microwakeword", "openwakeword")]


def make_state(L, tmp: Path, **overrides):
    """A ServerState as __main__ makes it, with stand-ins; its wake word root
    (tmp/wakewords) has v2.0.0's six directories, empty."""
    root = tmp / "wakewords"
    for d in _WAKE_WORD_DIRS:
        (root / d).mkdir(parents=True, exist_ok=True)
    stop_word = types.SimpleNamespace(id="stop", wake_word="stop", is_active=False)
    values = dict(
        name="biscuit-test", friendly_name="Biscuit test", mac_address="02:00:00:00:00:01",
        ip_address=HA, network_interface="lo", version="0", esphome_version="2025.0.0",
        entities=[], available_wake_words={}, wake_words={},
        active_wake_words=set(), stop_word=stop_word, music_player=FakePlayer(),
        tts_player=FakePlayer(), alarm_player=FakePlayer(), wakeup_sound="wake.flac", start_listening_sound="start.flac",
        processing_sound="processing.flac", timer_finished_sound="timer.flac",
        mute_sound="mute.flac", unmute_sound="unmute.flac", pipeline_ended_sound="ended.flac",
        button_double_press_sound="",
        button_triple_press_sound="", button_long_press_sound="",
        preferences=L.models.Preferences(), preferences_path=tmp / "prefs.json",
        wake_word_root=root,
    )
    values.update(overrides)
    state = L.models.ServerState(**values)
    state.peripheral_api = FakePeripheralAPI()
    return state


class FakeClock:
    """The timer list's wall clock, moved by hand."""

    def __init__(self, now=1_800_000_000.0):
        self.now = now

    def __call__(self):
        return self.now


def posix_shell():
    """A POSIX shell to run the init script's code with (dash, busybox sh, sh), or None."""
    if shutil.which("dash"):
        return [shutil.which("dash")]
    if shutil.which("busybox"):
        return [shutil.which("busybox"), "sh"]
    if shutil.which("sh"):
        return [shutil.which("sh")]
    return None


def posix(path) -> str:
    return str(path).replace("\\", "/")


def initd_block(pattern: str) -> str:
    """One block of the init script's start_pre(), cut out with a regular expression and dedented."""
    text = (DEV / "biscuit-voice-assistant.initd").read_text(encoding="utf-8")
    found = re.search(pattern, text, re.M | re.S)
    if found is None:
        raise AssertionError(f"not found in biscuit-voice-assistant.initd: {pattern}")
    return textwrap.dedent(found.group(0).replace("\t", "    "))


# The copy step of start_pre (from v1.x's local/external_wake_words).
_COPY_STEP = r'^\tif \[ -d "\$_LVA_SP/local/external_wake_words" \]; then\n.*?^\tfi\n'


def run_copy_step(sp: Path) -> str:
    """start_pre's copy step with _LVA_SP=sp: run by a POSIX shell when there is
    one, else done the same way in Python. Returns which."""
    shell = posix_shell()
    if shell is None:
        target = sp / "wakewords" / "downloaded" / "microwakeword"
        for pattern in ("*.json", "*.tflite"):
            for src in sorted((sp / "local" / "external_wake_words").glob(pattern)):
                if src.is_file() and not (target / src.name).exists():
                    shutil.copy(src, target / src.name)
        return "copied in Python (no POSIX shell here)"
    script = sp.parent / "copy-step.sh"
    with open(script, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(f"_LVA_SP='{posix(sp)}'\n" + initd_block(_COPY_STEP))
    run = subprocess.run(shell + [posix(script)], capture_output=True, text=True, timeout=60)
    if run.returncode != 0:
        raise AssertionError(f"the copy step failed: {run.stderr}")
    return "the init script's copy step, run by " + " ".join(shell)


def write_config(directory: Path, file_id: str, phrase: str, cutoff: Optional[float] = None, **extra) -> Path:
    """A microWakeWord config and its model, as upstream ships them."""
    directory.mkdir(parents=True, exist_ok=True)
    config = {"type": "micro", "wake_word": phrase, "model": f"{file_id}.tflite", "trained_languages": ["en"],
              "version": 2, **extra}
    if cutoff is not None:
        config["micro"] = {"probability_cutoff": cutoff}
    (directory / f"{file_id}.json").write_text(json.dumps(config), encoding="utf-8")
    (directory / f"{file_id}.tflite").write_bytes(b"\x00" * 64)
    return directory / f"{file_id}.json"


def bundled_words(root: Path) -> None:
    """The three internal words the port needs, as the tag ships them."""
    internal = root / "internal" / "microwakeword"
    write_config(internal, "alexa", "Alexa", 0.9)
    write_config(internal, "okay_nabu", "Okay Nabu", 0.85)
    write_config(internal, "stop", "Stop", 0.5)


def function_source(path: Path, name: str, cls: Optional[str] = None) -> ast.AST:
    """A top-level function (or a method of a top-level class) of a source file, as an ast node."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    body = tree.body
    if cls is not None:
        body = next(node for node in body if isinstance(node, ast.ClassDef) and node.name == cls).body
    return next(node for node in body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                and node.name == name)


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


class NoiseRawClient(RawClient):
    """N-1: encrypted (Noise) ESPHome frames, as aioesphomeapi's frame helper writes them: the
    client hello (an empty frame) and the handshake at once, then for each message 0x01, a two-byte
    length and the encrypted type, length and data. handshake=False sends the client hello only.
    failure is the reason the server sent when it refused the handshake."""

    def __init__(self, L, port: int, source: str, key: bytes, handshake: bool = True):
        super().__init__(L, port, source)
        self.key, self.handshake = key, handshake
        self.ready = asyncio.Event()
        self.server_hello = None
        self.failure = None
        self.proto = None

    async def open(self):
        from aioesphomeapi._frame_helper.noise_encryption import ESPHOME_NOISE_BACKEND
        from noise.connection import NoiseConnection
        proto = NoiseConnection.from_name(_NOISE_PROTOCOL, backend=ESPHOME_NOISE_BACKEND)
        proto.set_as_initiator()
        proto.set_psks(self.key)
        proto.set_prologue(b"NoiseAPIInit\x00\x00")
        proto.start_handshake()
        self.proto = proto
        await super().open()
        out = b"\x01\x00\x00"
        if self.handshake:
            message = b"\x00" + proto.write_message()
            out += self.header(len(message)) + message
        self.write(out)
        return self

    @staticmethod
    def header(length: int) -> bytes:
        return bytes((0x01, (length >> 8) & 0xFF, length & 0xFF))

    def encrypted(self, msg_type: int, data: bytes, length: Optional[int] = None) -> bytes:
        """One encrypted frame; length is the message's own length field (default: the data's)."""
        length = len(data) if length is None else length
        frame = self.proto.encrypt(bytes((msg_type >> 8, msg_type & 0xFF, length >> 8, length & 0xFF)) + data)
        return self.header(len(frame)) + frame

    def send(self, *msgs) -> None:
        from aioesphomeapi.core import MESSAGE_TYPE_TO_PROTO
        to_type = {v: k for k, v in MESSAGE_TYPE_TO_PROTO.items()}
        self.write(b"".join(self.encrypted(to_type[type(m)], m.SerializeToString()) for m in msgs))

    async def hello(self):
        await asyncio.wait_for(self.ready.wait(), 3)
        return await super().hello()

    async def _read(self):
        from aioesphomeapi.core import MESSAGE_TYPE_TO_PROTO
        try:
            while True:
                header = await self.reader.readexactly(3)
                if header[0] != 0x01:
                    break
                frame = await self.reader.readexactly((header[1] << 8) | header[2])
                if self.server_hello is None:
                    self.server_hello = frame
                elif not self.ready.is_set():
                    if not frame or frame[0] != 0x00:
                        self.failure = frame[1:].decode("ascii", "replace")
                        break
                    self.proto.read_message(frame[1:])
                    self.ready.set()
                else:
                    msg = self.proto.decrypt(frame)
                    self.received.append(MESSAGE_TYPE_TO_PROTO[(msg[0] << 8) | msg[1]].FromString(msg[4:]))
        except Exception:  # noqa: BLE001 - a closed or broken stream ends the reader
            pass
        finally:
            self.eof.set()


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
        if not _HAVE_ESPHOME:
            print(f"SKIP {cls.__name__}: {_NO_ESPHOME}", flush=True)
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
        # v2.2.1 closes every connection a second after a wake word download or
        # a names-changed handshake (wake_word/reload.py), so that Home Assistant
        # reads the wake word list again. Recorded here instead.
        self.reconnects = []
        reconnect = mock.patch.object(sat.VoiceSatelliteProtocol, "reconnect_home_assistant", autospec=True,
                                      side_effect=lambda proto, **kwargs: self.reconnects.append(proto.peer))
        reconnect.start()
        self.addCleanup(reconnect.stop)
        self.state = make_state(self.L, self.tmp)
        self.addCleanup(self.state.timer_alarm.stop_ringing)
        self.ha_states = []
        self.ha_audio = []
        self.ha_audio2 = []
        self.ha_starts = []
        self.ha_start_settings = []
        self.ha_stops = []
        self.ha_announced = []
        loop = asyncio.get_running_loop()
        self.server = await loop.create_server(
            lambda: self.L.sat.VoiceSatelliteProtocol(self.state), "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]
        self.clients = []

    async def asyncTearDown(self):
        task = self.state.wake_word_download
        if task is not None and not task.done():
            task.cancel()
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

    async def ha(self, subscribe=True, noise_psk=None):
        """Home Assistant: aioesphomeapi's client, as the ESPHome integration
        drives it (from 127.0.0.1); encrypted with noise_psk (base64), as an
        entry that has the key (N-1)."""
        client = self.L.esphome.APIClient("127.0.0.1", self.port, None, client_info="Home Assistant test",
                                          noise_psk=noise_psk)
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
                self.ha_stops.append(abort)

            async def handle_audio(data, data2=None):
                self.ha_audio.append(data)
                self.ha_audio2.append(data2)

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

    def snapshot(self):
        """What a message could change on the Echo, for a before-and-after comparison."""
        s = self.state
        role = self.L.sat.ROLE_FILE
        return {
            "satellite": s.satellite, "muted": s.muted, "volume": s.volume,
            "music played": list(s.music_player.played), "tts played": list(s.tts_player.played),
            "active wake words": sorted(s.active_wake_words), "loaded wake words": sorted(s.wake_words),
            "available wake words": sorted(s.available_wake_words), "wake words changed": s.wake_words_changed,
            "preferences": dataclasses.asdict(s.preferences),
            "preferences file": s.preferences_path.read_bytes() if s.preferences_path.exists() else None,
            "role file": role.read_bytes() if role.exists() else None,
            "timers": s.timers.to_dicts(), "timer ringing": s.timer_alarm.ringing,
            "timer list request": (s.timer_sync._pending, s.timer_sync._last_call_id),
            "clock offset": s.home_assistant_time_offset, "wake word list reload": s.wake_word_list_reload,
            "wake word download": s.wake_word_download, "reconnects": list(self.reconnects),
            "peripheral events": list(s.peripheral_api.events),
            "thresholds": (s.wake_word_1_threshold, s.wake_word_2_threshold, s.stop_word_threshold),
            "thinking sound": s.thinking_sound_enabled, "button lock": s.button_controls_locked,
            "connections": [c for c in s.connections if c.peer != OTHER],
            "media player": (getattr(s.media_player_entity, "state", None), getattr(s.media_player_entity, "volume", None),
                             getattr(s.media_player_entity, "muted", None)),
        }

    def changes(self, before, after):
        return sorted(key for key in before if before[key] != after[key])

    async def other_client_commands(self, client):
        """Every kind of message that changes something, from a client that is
        not the satellite: mute, media, an announcement, a number, a select, a
        light, a voice event, a timer event, a wake-word change, an answer to
        the timer list request and the time. What reached an entity, the
        voice-event or timer handler, or the wake-word settings is recorded for
        assert_nothing_happened."""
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
        # v2.2.1 (#730): a voice event goes to the connection's pipeline (either one), a timer event to the satellite.
        standard = sys.modules["linux_voice_assistant.pipeline.standard"].StandardPipeline
        verifying = sys.modules["linux_voice_assistant.pipeline.wake_word_verification"].WakeWordVerificationPipeline
        for owner, name in ((standard, "handle_voice_event"), (verifying, "handle_voice_event"),
                            (proto, "handle_timer_event")):
            patcher = mock.patch.object(owner, name, autospec=True,
                                        side_effect=lambda *a, _n=name: self.gated.append(_n))
            patcher.start()
            patchers.append(patcher)
        changed_before = getattr(self.state, "wake_words_changed", False)
        prefs_before = list(self.state.preferences.active_wake_words)
        timers_before = self.state.timers.to_dicts()
        offset_before = self.state.home_assistant_time_offset
        call_id = self.state.timer_sync.start_request()
        answer = json.dumps({"timers": [{"timer_id": "lan", "name": "x", "status": "active",
                                         "finishes_at": self.state.timer_alarm.now() + 600,
                                         "total_duration": 600}]}).encode()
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
                pb.HomeassistantActionResponse(call_id=call_id, success=True, response_data=answer),
                pb.GetTimeResponse(epoch_seconds=int(time.time()) + 3600),
                pb.PingRequest())
            await client.wait_for(pb.PingResponse)
            await asyncio.sleep(0.1)
        finally:
            for patcher in patchers:
                patcher.stop()
            for entity in spied:
                del entity.handle_message
            self.state.timer_sync.give_up(call_id)
        self.wake_words_obeyed = (getattr(self.state, "wake_words_changed", False) != changed_before
                                  or list(self.state.preferences.active_wake_words) != prefs_before)
        self.timers_obeyed = self.state.timers.to_dicts() != timers_before
        self.time_obeyed = self.state.home_assistant_time_offset != offset_before

    def assert_nothing_happened(self):
        self.assertEqual(self.muted_events(), [], "a mute from a non-satellite was obeyed")
        self.assertFalse(self.state.muted)
        self.assertEqual(self.state.music_player.played, [], "media from a non-satellite was played")
        self.assertEqual(self.state.tts_player.played, [], "an announcement from a non-satellite was played")
        self.assertEqual(getattr(self, "gated", []), [], "messages from a non-satellite were acted on")
        self.assertFalse(getattr(self, "wake_words_obeyed", False),
                         "a wake-word change from a non-satellite was applied")
        self.assertFalse(getattr(self, "timers_obeyed", False),
                         "a timer list answer from a non-satellite was merged")
        self.assertFalse(getattr(self, "time_obeyed", False), "a time from a non-satellite moved the timer clock")

    def open_peers(self):
        return [c.peer for c in self.L.api.APIServer._open]


class Frames(ServerCase):
    """What the frame reader accepts and what it closes."""

    def warnings(self):
        lines = []
        handler = logging.Handler(logging.WARNING)
        handler.emit = lambda record: lines.append(record.getMessage())
        logger = logging.getLogger("linux_voice_assistant")
        logger.addHandler(handler)
        self.addCleanup(logger.removeHandler, handler)
        return lines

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
        """Ruling R11: a client that opens with the encrypted (Noise) preamble 0x01 is
        closed with one log line that says so; any other non-zero first byte is closed
        as not a plain ESPHome frame."""
        lines = self.warnings()
        client = await self.raw(hello=False)
        client.write(b"\x01\x00\x07")
        self.assertTrue(await client.closed_by_server(), "preamble 0x01 was not refused")
        other = await self.raw(source=SECOND, hello=False)
        other.write(b"\x02\x00\x07")
        self.assertTrue(await other.closed_by_server(), "preamble 0x02 was not refused")
        noise = [line for line in lines if OTHER in line]
        plain = [line for line in lines if SECOND in line]
        self.assertEqual(len(noise), 1, lines)
        self.assertIn("encrypted (Noise) client", noise[0])
        self.assertEqual(len(plain), 1, lines)
        self.assertIn("not a plain ESPHome frame", plain[0])
        self.assertNotIn("Noise", plain[0])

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


# Messages the client-to-device case does not send: the connection's own end and
# the barrier the case waits on.
_NOT_SENT = ("DisconnectRequest", "PingRequest")
# The message classes new in aioesphomeapi 46 that a client sends (api.proto ids 149-164).
_NEW_CLIENT_IDS = (149, 156, 158, 159, 161, 163)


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

    async def test_n_effects_hold_twelve_kinds(self):
        """_EFFECTS: the nine kinds of v1.x, the two answers v2.0.0 acts on, and an update
        entity's Install or Check (CS14)."""
        pb = self.L.pb
        names = sorted(cls.__name__ for cls in self.L.sat._EFFECTS)
        self.assertEqual(names, sorted([
            "VoiceAssistantEventResponse", "VoiceAssistantAnnounceRequest", "VoiceAssistantTimerEventResponse",
            "VoiceAssistantSetConfiguration", "MediaPlayerCommandRequest", "SwitchCommandRequest",
            "NumberCommandRequest", "SelectCommandRequest", "LightCommandRequest",
            "HomeassistantActionResponse", "GetTimeResponse", "UpdateCommandRequest"]))
        self.assertIn(pb.HomeassistantActionResponse, self.L.sat._EFFECTS)
        self.assertIn(pb.GetTimeResponse, self.L.sat._EFFECTS)

    async def test_n_timer_list_answer_and_time_only_from_the_satellite(self):
        """The two kinds _EFFECTS gained with v2.0.0: an answer to the timer list
        request (HomeassistantActionResponse) and the time (GetTimeResponse) from a
        client that is not the satellite change nothing; the same from the
        satellite merge the timer and move the timer clock."""
        pb = self.L.pb
        ha = await self.raw(HA)
        ha.send(pb.SubscribeVoiceAssistantRequest(subscribe=True), pb.PingRequest())
        await ha.wait_for(pb.PingResponse)
        self.assertEqual(self.holder_peer(), HA)
        other = await self.raw(OTHER)
        call_id = self.state.timer_sync.start_request()
        answer = json.dumps({"timers": [{"timer_id": "h1", "name": "pasta", "status": "active",
                                         "finishes_at": self.state.timer_alarm.now() + 600,
                                         "total_duration": 600}]}).encode()
        epoch = int(time.time()) + 3600
        for client in (other, ha):
            client.received.clear()
            client.send(pb.HomeassistantActionResponse(call_id=call_id, success=True, response_data=answer),
                        pb.GetTimeResponse(epoch_seconds=epoch), pb.PingRequest())
            await client.wait_for(pb.PingResponse)
            await asyncio.sleep(0.05)
            if client is other:
                self.assertNotIn("h1", self.state.timers.timers, "a non-satellite's timer list was merged")
                self.assertEqual(self.state.timer_sync._pending, call_id, "a non-satellite answered the request")
                self.assertEqual(self.state.home_assistant_time_offset, 0.0, "a non-satellite moved the timer clock")
        self.assertIn("h1", self.state.timers.timers, "the satellite's timer list was not merged")
        self.assertAlmostEqual(self.state.home_assistant_time_offset, 3600.0, delta=5.0)

    async def every_client_message(self, step):
        """Each client-to-device message class of the library that is not in
        _EFFECTS, sent default-made by a client that is not the satellite, with
        the wake word list reload at the given step. Returns the classes sent and
        {class: what changed}."""
        from aioesphomeapi import api_options_pb2
        from aioesphomeapi.core import MESSAGE_TYPE_TO_PROTO
        pb = self.L.pb
        await self.ha()
        self.assertEqual(self.holder_peer(), HA)
        other = await self.raw(OTHER)
        self.state.wake_word_list_reload = step
        sent, changed = {}, {}
        for msg_type, cls in sorted(MESSAGE_TYPE_TO_PROTO.items()):
            source = cls.DESCRIPTOR.GetOptions().Extensions[api_options_pb2.source]
            if source == api_options_pb2.SOURCE_SERVER or cls in self.L.sat._EFFECTS or cls.__name__ in _NOT_SENT:
                continue
            sent[msg_type] = cls.__name__
            before = self.snapshot()
            other.received.clear()
            other.send(cls(), pb.PingRequest())
            try:
                await other.wait_for(pb.PingResponse)
            except AssertionError:
                changed[cls.__name__] = ["no answer to the ping after it"]
                break
            await asyncio.sleep(0.02)
            after = self.snapshot()
            difference = self.changes(before, after)
            if other.eof.is_set():
                difference.append("the sender's connection closed")
            if difference:
                changed[cls.__name__] = difference
            if other.eof.is_set():
                break
        return sent, changed

    async def test_n_every_client_message_from_a_non_satellite_changes_nothing(self):
        """Every client-to-device message class of aioesphomeapi 46.33.0 (the classes
        whose api.proto source is not SOURCE_SERVER, ids 149-164 among them) that is
        not in _EFFECTS, sent by a client that is not the satellite, leaves the Echo
        as it was (see snapshot()), with the wake word list reload idle and in each
        of its two steps."""
        WakeWordListReload = sys.modules["linux_voice_assistant.wake_word.reload"].WakeWordListReload
        found = {}
        for step in (WakeWordListReload.NONE, WakeWordListReload.NAMES_CHANGED, WakeWordListReload.RESTORE_SELECTION):
            sent, changed = await self.every_client_message(step)
            for msg_type in _NEW_CLIENT_IDS:
                self.assertIn(msg_type, sent, f"message id {msg_type} was not sent: not aioesphomeapi 46.33.0?")
            print(f"  reload step {step.value}: {len(sent)} message classes sent", flush=True)
            for name, what in changed.items():
                found[f"{name} (reload step {step.value})"] = what
            for client in self.clients:
                if isinstance(client, RawClient):
                    client.close()
                else:
                    await asyncio.wait_for(client.disconnect(), 2)
            self.clients.clear()
            await until(lambda: not self.state.connections)
            self.state = make_state(self.L, self.tmp / step.value)
            self.reconnects.clear()
        self.assertEqual(found, {}, "messages from a non-satellite changed the Echo")

    @staticmethod
    def timer_list_requests(client):
        return [m for m in client.received if isinstance(m, client.L.pb.HomeassistantActionRequest)
                and m.service == "timer_list.get_timers"]

    async def test_n_timer_list_asked_by_the_satellite_only(self):
        """Home Assistant's SubscribeHomeassistantServicesRequest (sent before its
        voice subscription) asks it for v2.0.0's timer list, and its answer is
        merged. The same message from another client asks nothing and leaves the
        satellite's request pending, so the satellite's answer still counts."""
        pb = self.L.pb
        ha = await self.raw(HA)
        ha.send(pb.SubscribeHomeassistantServicesRequest(), pb.SubscribeVoiceAssistantRequest(subscribe=True),
                pb.PingRequest())
        await ha.wait_for(pb.PingResponse)
        self.assertEqual(self.holder_peer(), HA)
        self.assertTrue(await until(lambda: self.timer_list_requests(ha)), "Home Assistant was not asked")
        [request] = self.timer_list_requests(ha)
        self.assertEqual(self.state.timer_sync._pending, request.call_id)
        other = await self.raw(OTHER)
        other.send(pb.SubscribeHomeassistantServicesRequest(), pb.PingRequest())
        await other.wait_for(pb.PingResponse)
        await asyncio.sleep(0.05)
        self.assertEqual(self.timer_list_requests(other), [], "a non-satellite was asked for the timer list")
        self.assertEqual(self.state.timer_sync._pending, request.call_id, "a non-satellite replaced the request")
        answer = json.dumps({"timers": [{"timer_id": "h2", "name": "tea", "status": "active",
                                         "finishes_at": self.state.timer_alarm.now() + 300,
                                         "total_duration": 300}]}).encode()
        ha.send(pb.HomeassistantActionResponse(call_id=request.call_id, success=True, response_data=answer),
                pb.PingRequest())
        self.assertTrue(await until(lambda: "h2" in self.state.timers.timers), "the satellite's answer was dropped")

    async def test_n_timer_list_asked_once_a_reconnect_holds_the_role(self):
        """Home Assistant back on a new connection before its old one was seen to
        end subscribes to actions while the old one still holds the role: it is
        asked for the timer list as soon as its voice subscription takes the role."""
        pb = self.L.pb
        old = await self.raw(HA)
        old.send(pb.SubscribeHomeassistantServicesRequest(), pb.SubscribeVoiceAssistantRequest(subscribe=True),
                 pb.PingRequest())
        await old.wait_for(pb.PingResponse)
        self.assertTrue(await until(lambda: self.timer_list_requests(old)))
        first = self.state.timer_sync._pending
        new = await self.raw(HA)
        new.send(pb.SubscribeHomeassistantServicesRequest(), pb.PingRequest())
        await new.wait_for(pb.PingResponse)
        await asyncio.sleep(0.05)
        self.assertEqual(self.timer_list_requests(new), [], "asked before it holds the role")
        self.assertEqual(self.state.timer_sync._pending, first)
        new.received.clear()
        new.send(pb.SubscribeVoiceAssistantRequest(subscribe=True), pb.PingRequest())
        await new.wait_for(pb.PingResponse)
        self.assertIs(self.holder(), self.protocols(HA)[-1], "the new connection did not take the role")
        self.assertTrue(await until(lambda: self.timer_list_requests(new)), "not asked once it holds the role")
        [request] = self.timer_list_requests(new)
        self.assertEqual(self.state.timer_sync._pending, request.call_id)
        self.assertNotEqual(request.call_id, first)

    async def test_n_waiting_voice_client_is_answered_and_moves_no_reload_step(self):
        """A second voice client that waits (Home Assistant holds the role) gets
        its configuration answer, and its handshake neither moves the wake word
        list reload on nor reconnects anyone; Home Assistant's own handshake
        still does both."""
        pb = self.L.pb
        WakeWordListReload = sys.modules["linux_voice_assistant.wake_word.reload"].WakeWordListReload
        ha = await self.raw(HA)
        ha.send(pb.SubscribeVoiceAssistantRequest(subscribe=True), pb.PingRequest())
        await ha.wait_for(pb.PingResponse)
        self.state.wake_word_list_reload = WakeWordListReload.NAMES_CHANGED
        second = await self.raw(SECOND)
        second.send(pb.SubscribeVoiceAssistantRequest(subscribe=True), pb.VoiceAssistantConfigurationRequest(),
                    pb.PingRequest())
        await second.wait_for(pb.VoiceAssistantConfigurationResponse)
        await second.wait_for(pb.PingResponse)
        await asyncio.sleep(0.05)
        self.assertEqual(self.holder_peer(), HA)
        self.assertEqual(self.state.wake_word_list_reload, WakeWordListReload.NAMES_CHANGED,
                         "a waiting client moved the reload step")
        self.assertEqual(self.reconnects, [], "a waiting client reconnected the clients")
        ha.send(pb.VoiceAssistantConfigurationRequest(), pb.PingRequest())
        await ha.wait_for(pb.VoiceAssistantConfigurationResponse)
        self.assertTrue(await until(lambda: self.reconnects == [HA]), "Home Assistant's handshake did not reconnect")
        self.assertEqual(self.state.wake_word_list_reload, WakeWordListReload.RESTORE_SELECTION)

    async def test_h_button_lock_only_from_the_satellite(self):
        """(h) v1.1.18's "Disable button controls" switch is a switch command like any other:
        a client that is not the satellite cannot flip it; Home Assistant can, and the
        peripheral is told. [added with the move to v1.1.18]"""
        self.state.pending_button_lock = True        # a peripheral registered it
        ha = await self.ha()
        lock = self.state.button_lock_entity
        self.assertIsNotNone(lock, "the button lock entity was not created for the satellite")
        other = await self.raw(OTHER)
        other.send(self.L.pb.SwitchCommandRequest(key=lock.key, state=True), self.L.pb.PingRequest())
        await other.wait_for(self.L.pb.PingResponse)
        await asyncio.sleep(0.1)
        self.assertFalse(self.state.button_controls_locked, "the button lock was flipped by a non-satellite")
        self.assertEqual(self.state.peripheral_api.named(self.L.event.BUTTON_LOCK_CHANGED), [])
        ha.switch_command(lock.key, True)
        self.assertTrue(await until(lambda: self.state.button_controls_locked), "Home Assistant's lock was not obeyed")
        self.assertEqual(self.state.peripheral_api.named(self.L.event.BUTTON_LOCK_CHANGED), [{"locked": True}])
        self.assertEqual(self.state.preferences.button_controls_locked, 1)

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


class ButtonEvents(ServerCase):
    """HA-5: the action button's event entity as Home Assistant's own client reads it: five
    event types, and a hold reported as long_press_start (with the long-press sound) and
    long_press_end (no sound), from the peripheral API commands biscuit-va-leds.py sends.
    The old button_long_press is not accepted any more."""

    async def test_ha5_five_event_types_and_a_hold(self):
        self.state.pending_button = True           # the peripheral registered the button before HA came
        self.state.button_long_press_sound = "long.flac"
        ha = await self.ha()
        entities, _ = await ha.list_entities_services()
        [button] = [e for e in entities if e.object_id == "button_press_event"]
        self.assertEqual(list(button.event_types),
                         ["single_press", "double_press", "triple_press", "long_press_start", "long_press_end"])
        api = sys.modules["linux_voice_assistant.peripheral_api"].PeripheralAPIServer()
        api.set_state(self.state)

        def seen():
            return [s.event_type for s in self.ha_states if getattr(s, "key", None) == button.key]

        for command in ("button_long_press_start", "button_long_press_end", "button_long_press",
                        "button_single_press"):
            await api._dispatch_command(json.dumps({"command": command}))
        self.assertTrue(await until(lambda: len(seen()) >= 3), "Home Assistant saw no button events")
        await asyncio.sleep(0.1)
        self.assertEqual(seen(), ["long_press_start", "long_press_end", "single_press"])
        self.assertEqual(self.state.tts_player.played.count("long.flac"), 1, "the end played the sound too")
        print(f"  RECORD HA-5: {len(button.event_types)} event types; a hold gave {len(seen()) - 1} events",
              flush=True)


class UpdateEntity(ServerCase):
    """CS14, the assistant's part: an update entity a peripheral registers (register_update) is
    listed to Home Assistant's own client, and its state (update_state) reaches it, also when it
    was sent before Home Assistant came, as at a start. Home Assistant's Install and Check go
    back to the peripheral as update_command events, from the satellite only; the assistant
    itself does nothing else with them. The last cases send the LED agent's own registration
    and the message it makes from a state file as the settings server writes it, and run its
    answer to an Install, which starts nothing, and its Check, which asks the settings server."""

    URL = "https://example.invalid/echo/releases/tag/v1.2"
    REG = {"object_id": "software_update", "name": "Software", "device_class": "firmware",
           "entity_category": "config"}
    STATE = {"object_id": "software_update", "title": "Echo software", "current_version": "v1.1",
             "latest_version": "v1.2", "in_progress": False, "release_url": URL,
             "release_summary": "Install this from the Echo's settings page (Settings, Updates).\n\n"
                                "### Fixes\n\n- The ring no longer stays lit."}
    FIELDS = ("current_version", "latest_version", "title", "release_summary", "release_url", "in_progress")

    async def peripheral(self, *commands):
        """The peripheral API server on this case's state, given these commands."""
        api = sys.modules["linux_voice_assistant.peripheral_api"].PeripheralAPIServer()
        api.set_state(self.state)
        for command in commands:
            await api._dispatch_command(json.dumps(command))
        return api

    async def listed(self, ha):
        entities, _ = await ha.list_entities_services()
        return [e for e in entities if type(e).__name__ == "UpdateInfo"]

    def seen(self, key):
        return [s for s in self.ha_states if type(s).__name__ == "UpdateState" and s.key == key]

    def commands(self):
        return self.state.peripheral_api.named("update_command")

    async def test_cs14_listed_with_its_state(self):
        from aioesphomeapi.model import EntityCategory
        api = await self.peripheral({"command": "register_update", "data": self.REG},
                                    {"command": "update_state", "data": self.STATE})
        ha = await self.ha()
        [update] = await self.listed(ha)
        self.assertEqual((update.object_id, update.name, update.device_class, update.entity_category),
                         ("software_update", "Software", "firmware", EntityCategory.CONFIG))
        self.assertTrue(await until(lambda: self.seen(update.key)), "Home Assistant got no update state")
        state = self.seen(update.key)[-1]
        self.assertFalse(state.missing_state)
        self.assertEqual({f: getattr(state, f) for f in self.FIELDS}, {f: self.STATE[f] for f in self.FIELDS})
        # A change while Home Assistant is connected is pushed to it.
        installing = dict(self.STATE, in_progress=True)
        await api._dispatch_command(json.dumps({"command": "update_state", "data": installing}))
        self.assertTrue(await until(lambda: self.seen(update.key)[-1].in_progress), "the change was not pushed")
        # A field of the wrong kind is sent as nothing.
        odd = dict(self.STATE, current_version=5, title=None, release_url=["x"], in_progress="yes")
        await api._dispatch_command(json.dumps({"command": "update_state", "data": odd}))
        self.assertTrue(await until(lambda: self.seen(update.key)[-1].current_version == ""), "no third state")
        last = self.seen(update.key)[-1]
        self.assertEqual((last.title, last.release_url, last.in_progress, last.latest_version), ("", "", False, "v1.2"))
        print(f"  RECORD CS14: {len(self.seen(update.key))} update states reached Home Assistant", flush=True)

    async def test_cs14_install_and_check_go_to_the_peripheral(self):
        from aioesphomeapi.model import UpdateCommand
        await self.peripheral({"command": "register_update", "data": self.REG},
                              {"command": "update_state", "data": self.STATE})
        ha = await self.ha()
        [update] = await self.listed(ha)
        before = self.snapshot()
        ha.update_command(update.key, UpdateCommand.INSTALL)
        ha.update_command(update.key, UpdateCommand.CHECK)
        ha.update_command(update.key, UpdateCommand.NONE)
        ha.update_command(update.key + 1, UpdateCommand.CHECK)          # no entity has that key
        self.assertTrue(await until(lambda: len(self.commands()) >= 2), "Install and Check did not reach the peripheral")
        await asyncio.sleep(0.1)
        self.assertEqual(self.commands(), [{"object_id": "software_update", "command": "install"},
                                           {"object_id": "software_update", "command": "check"}])
        self.assertEqual(self.changes(before, self.snapshot()), ["peripheral events"],
                         "Install or Check changed something in the assistant itself")

    async def test_cs14_only_the_satellite_installs_or_checks(self):
        from aioesphomeapi.model import UpdateCommand
        pb = self.L.pb
        await self.peripheral({"command": "register_update", "data": self.REG})
        ha = await self.ha()
        [update] = await self.listed(ha)
        other = await self.raw(OTHER)
        other.send(pb.UpdateCommandRequest(key=update.key, command=UpdateCommand.INSTALL),
                   pb.UpdateCommandRequest(key=update.key, command=UpdateCommand.CHECK), pb.PingRequest())
        await other.wait_for(pb.PingResponse)
        await asyncio.sleep(0.1)
        self.assertEqual(self.commands(), [], "a client that is not the satellite installed or checked")
        self.assertIn(pb.UpdateCommandRequest, self.L.sat._EFFECTS)
        ha.update_command(update.key, UpdateCommand.CHECK)
        self.assertTrue(await until(lambda: self.commands() == [{"object_id": "software_update", "command": "check"}]),
                        "the satellite's Check did not reach the peripheral")

    async def test_cs14_a_repeat_registration_changes_nothing(self):
        api = await self.peripheral({"command": "register_update", "data": self.REG})
        generation = api.entity_generation
        await api._dispatch_command(json.dumps({"command": "register_update", "data": self.REG}))
        self.assertEqual(api.entity_generation, generation, "a repeat made Home Assistant read the entities again")
        await api._dispatch_command(json.dumps({"command": "register_update",
                                                "data": dict(self.REG, name="Echo software")}))
        self.assertEqual(api.entity_generation, generation + 1, "a changed name was not taken")
        ha = await self.ha()
        self.assertEqual([u.name for u in await self.listed(ha)], ["Echo software"])

    async def test_cs14_the_agents_message_reaches_home_assistant(self):
        """The LED agent's registration and its update_state from a state file in the shape the
        settings server writes (biscuit_system.write_ha_update_state: sorted keys, UTF-8, LF)."""
        mod = va_agent()
        file_state = {"current_version": "v1.1", "in_progress": False, "latest_version": "v1.2",
                      "notes": "### Fixes\n\n- The ring no longer stays lit.\n", "object_id": "software_update",
                      "release_summary": self.STATE["release_summary"] + "\n", "release_url": self.URL,
                      "summary": "Install this from the Echo's settings page (Settings, Updates).",
                      "title": "Echo software"}
        path = self.tmp / "ha-update.json"
        path.write_bytes((json.dumps(file_state, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8"))
        with mock.patch.object(mod, "HA_UPDATE_FILE", str(path)):
            message = mod.update_message(mod.read_update_state())
        raw = json.dumps(message)
        self.assertTrue(sys.modules["linux_voice_assistant.peripheral_transport"].valid_command(raw))
        await self.peripheral(mod.UPDATE_REGISTRATION, message)
        ha = await self.ha()
        [update] = await self.listed(ha)
        self.assertEqual(update.object_id, mod.HA_UPDATE_ID)
        self.assertTrue(await until(lambda: self.seen(update.key)), "Home Assistant got no update state")
        state = self.seen(update.key)[-1]
        self.assertEqual({f: getattr(state, f) for f in self.FIELDS}, {f: message["data"][f] for f in self.FIELDS})
        self.assertEqual((state.current_version, state.latest_version, state.title), ("v1.1", "v1.2", "Echo software"))
        self.assertTrue(state.release_summary.startswith(file_state["summary"]))

    async def test_cs14_a_40_kb_note_is_cut_under_the_cap(self):
        """Notes of 40 KB (more than the settings server keeps): the agent's message stays under
        its 12000-byte budget, the transport takes it (it refuses over 16384 bytes, as it would
        the notes uncut), and Home Assistant gets the lead, whole paragraphs and the release page."""
        mod = va_agent()
        summary = "Install this from the Echo's settings page (Settings, Updates)."
        notes = "\n\n".join(f"Paragraph {i}. " + "y" * 400 for i in range(100))
        file_state = {"current_version": "v1.1", "in_progress": False, "latest_version": "v1.2", "notes": notes,
                      "object_id": "software_update", "release_summary": summary + "\n\n" + notes,
                      "release_url": self.URL, "summary": summary, "title": "Echo software"}
        path = self.tmp / "ha-update.json"
        path.write_bytes((json.dumps(file_state, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8"))
        with mock.patch.object(mod, "HA_UPDATE_FILE", str(path)):
            message = mod.update_message(mod.read_update_state())
        raw = json.dumps(message)
        transport = sys.modules["linux_voice_assistant.peripheral_transport"]
        self.assertLess(len(raw.encode("utf-8")), 12000)
        self.assertTrue(transport.valid_command(raw))
        uncut = dict(message, data=dict(message["data"], release_summary=file_state["release_summary"]))
        self.assertFalse(transport.valid_command(json.dumps(uncut)), "the transport would take the notes uncut")
        await self.peripheral(mod.UPDATE_REGISTRATION, message)
        ha = await self.ha()
        [update] = await self.listed(ha)
        self.assertTrue(await until(lambda: self.seen(update.key)), "Home Assistant got no update state")
        text = self.seen(update.key)[-1].release_summary
        self.assertEqual(text, message["data"]["release_summary"])
        self.assertTrue(text.startswith(summary + "\n\nParagraph 0. "))
        self.assertTrue(text.endswith("\n\nMore in the release notes: " + self.URL))
        kept = text[len(summary) + 2:-len("\n\nMore in the release notes: " + self.URL)]
        self.assertTrue(notes.startswith(kept + "\n\n"), "not cut at a paragraph")
        print(f"  RECORD CS14: 40 KB of notes gave a {len(raw)}-byte message, "
              f"{kept.count(chr(10) * 2) + 1} paragraphs kept", flush=True)

    async def test_cs14_an_install_is_answered_with_the_settings_page(self):
        """Home Assistant's Install, end to end: it reaches the LED agent's Ring as update_command,
        as run() hands events over; the agent starts nothing and its watch_update() sends the
        state again at once, the settings page's sentence first. Before it, after a failed
        update, the settings server's summary has that sentence last."""
        from aioesphomeapi.model import UpdateCommand
        mod = va_agent()
        hint = "Install this from the Echo's settings page (Settings, Updates)."
        summary = "The last update failed: not enough space " + hint
        notes = "### Fixes\n\n- The ring no longer stays lit.\n"
        file_state = {"current_version": "v1.1", "in_progress": False, "latest_version": "v1.2", "notes": notes,
                      "object_id": "software_update", "release_summary": summary + "\n\n" + notes.strip(),
                      "release_url": self.URL, "summary": summary, "title": "Echo software"}
        folder = self.tmp / "packages"
        folder.mkdir()
        path = folder / "ha-update.json"
        path.write_bytes((json.dumps(file_state, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8"))
        transport = sys.modules["linux_voice_assistant.peripheral_transport"]
        api = await self.peripheral(mod.UPDATE_REGISTRATION)
        sent = []

        class Link:
            """The agent's connection: each message as the assistant takes it from the transport."""
            async def send(self, text):
                sent.append(transport.valid_command(text))
                await api._dispatch_command(text)

        system_used = mock.MagicMock()
        with (mock.patch.object(mod, "HA_UPDATE_FILE", str(path)), mock.patch.object(mod, "UPDATE_POLL_S", 60),
              mock.patch.dict(sys.modules, {"biscuit_system": system_used}),
              mock.patch("subprocess.Popen") as popen):
            first = mod.read_update_state()
            await Link().send(json.dumps(mod.update_message(first)))      # as run() sends it on connect
            ring = mod.Ring()
            watcher = asyncio.create_task(mod.watch_update(Link(), ring, first))
            try:
                ha = await self.ha()
                [update] = await self.listed(ha)
                self.assertTrue(await until(lambda: self.seen(update.key)), "Home Assistant got no update state")
                self.assertTrue(self.seen(update.key)[-1].release_summary.startswith(summary + "\n\n### Fixes"))
                before = sorted((p.name, p.read_bytes()) for p in folder.iterdir())
                ha.update_command(update.key, UpdateCommand.INSTALL)
                self.assertTrue(await until(lambda: self.commands()), "the Install did not reach the peripheral")
                for command in self.commands():
                    ring.event("update_command", command)       # as run() hands the event over
                answered = hint + " The last update failed: not enough space\n\n### Fixes"
                self.assertTrue(await until(lambda: self.seen(update.key)[-1].release_summary.startswith(answered)),
                                "Home Assistant was not answered with the settings page first")
                state = self.seen(update.key)[-1]
                self.assertEqual((state.current_version, state.latest_version, state.in_progress, state.release_url),
                                 ("v1.1", "v1.2", False, self.URL))
                self.assertTrue(state.release_summary.endswith(self.URL))
            finally:
                watcher.cancel()
                try:
                    await watcher
                except asyncio.CancelledError:
                    pass
        self.assertEqual(sent, [True, True], "a message the transport would refuse, or not one answer")
        self.assertEqual(sorted((p.name, p.read_bytes()) for p in folder.iterdir()), before, "a file changed")
        popen.assert_not_called()
        self.assertEqual(system_used.mock_calls, [], "biscuit_system was used")
        self.assertEqual((ring.jobs._queue, ring.jobs._task), ([], None), "a job was queued")
        print(f"  RECORD CS14: Install answered with {len(state.release_summary)} characters of notes, "
              "the settings page first; no job, process or file", flush=True)

    async def test_cs14_a_check_is_asked_of_the_settings_server(self):
        """Home Assistant's Check, end to end: aioesphomeapi's client presses it, the assistant's
        update_command event goes to the LED agent's Ring, whose job queue calls
        biscuit_system.ha_update_command("check") (imported from the device folder, its run
        directory here). The request is left for the settings server, which takes it; within
        five minutes of the last check none is left. The agent runs no process."""
        from aioesphomeapi.model import UpdateCommand
        mod = va_agent()
        spec = importlib.util.spec_from_file_location("biscuit_system_check", DEV / "biscuit_system.py")
        system = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(system)
        run_dir = self.tmp / "packages"
        run_dir.mkdir()
        updates = run_dir / "updates"
        for name, value in (("PKG_RUNDIR", str(run_dir)), ("UPDATES_FILE", str(updates)),
                            ("HA_CHECK_REQUEST", str(run_dir / "ha-check"))):
            patcher = mock.patch.object(system, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        await self.peripheral(mod.UPDATE_REGISTRATION, {"command": "update_state", "data": self.STATE})
        ha = await self.ha()
        [update] = await self.listed(ha)
        ring = mod.Ring()
        taken = []
        with mock.patch.dict(sys.modules, {"biscuit_system": system}), mock.patch("subprocess.Popen") as popen:
            for minutes in (1, 60):
                updates.write_text(f"checked={int(time.time()) - minutes * 60}\nok=1\n", encoding="ascii")
                done = len(self.commands())
                ha.update_command(update.key, UpdateCommand.CHECK)
                self.assertTrue(await until(lambda: len(self.commands()) > done),
                                "the Check did not reach the peripheral")
                ring.event("update_command", self.commands()[-1])       # as run() hands the event over
                self.assertTrue(await until(lambda: not ring.jobs._queue and ring.jobs._task.done()),
                                "the agent's job did not run")
                taken.append(system.take_ha_check_request())
        self.assertEqual(taken, [False, True], "a check within five minutes, or none after an hour")
        popen.assert_not_called()
        self.assertFalse(ring.update_install.is_set())
        print("  RECORD CS14: Check asked of the settings server after an hour, not after a minute", flush=True)


class DeviceBuild(ServerCase):
    """F1 (CS14): the firmware version Home Assistant shows on the voice assistant's device
    (DeviceInfoResponse.project_version, from __main__.device_build) is the installed build named
    as the settings page names it (biscuit_system.display_version, imported from the device
    folder, its release file and apk database here): the release when the release file names
    this build, a fork's suffix left out, else the build. Compared file by file with the page,
    and with the Bluetooth proxy's release_label (taken from biscuit-btproxy.py with ast), which
    names the same release except for a suffixed name and a file naming another build, and no
    build where there is no release."""

    BUILD = "6-r353"
    CASES = [(None, "r353"),
             ("release=v1.1\nbuild=6-r353\n", "v1.1"),
             ("release=v1.0.1\nbuild=6-r353\n", "v1.0.1"),
             ("build=6-r353\nrelease=v1.1\n", "v1.1"),
             ("release = v1.1 \n build = 6-r353 \n", "v1.1"),
             ("release=v1.1\r\nbuild=6-r353\r\n", "v1.1"),
             ("release=v1.1-jr\nbuild=6-r353\n", "v1.1"),
             ("release=\nbuild=6-r353\n", "r353"),
             ("release=v1.1\n", "r353"),
             ("release=v1.1\nbuild=r353\n", "r353"),
             ("release=1.1\nbuild=6-r353\n", "r353"),
             ("release=v1.1;x\nbuild=6-r353\n", "r353"),
             ("release=V1.1\nbuild=6-r353\n", "r353"),
             ("release=v1.1\nbuild=6-r352\n", "r353"),
             (b"release=v1.1\xff\nbuild=6-r353\n", "r353"),
             (b"\xef\xbb\xbfrelease=v1.1\nbuild=6-r353\n", "r353"),
             ("", "r353")]
    # The case where the proxy names the release otherwise: a release file naming another build
    # (the proxy does not compare builds). A fork's suffix is left out by both since cfd79b5.
    PROXY_DIFFERS = {13: "v1.1"}

    async def asyncSetUp(self):
        await super().asyncSetUp()
        import importlib.util
        spec = importlib.util.spec_from_file_location("biscuit_system_device_build", DEV / "biscuit_system.py")
        self.system = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.system)
        self.release_file = self.tmp / "release"
        self.apk_db = self.tmp / "installed"
        self.apk_db.write_text(f"P:linux-amazon-biscuit\nV:7.0.0-r247\n\n"
                               f"P:device-amazon-biscuit\nV:{self.BUILD}\nI:4096\n\n", encoding="utf-8")
        for name, value in (("RELEASE_FILE", str(self.release_file)), ("APK_DB", str(self.apk_db))):
            patcher = mock.patch.object(self.system, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        tree = ast.parse((DEV / "biscuit-btproxy.py").read_text(encoding="utf-8"))
        [function] = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "release_label"]
        [proxy_file] = [n.value.value for n in tree.body if isinstance(n, ast.Assign)
                        and [ast.unparse(t) for t in n.targets] == ["RELEASE_FILE"]]
        self.proxy_file = proxy_file
        namespace = {"re": re, "RELEASE_FILE": str(self.release_file)}
        exec(compile(ast.Module(body=[function], type_ignores=[]), "biscuit-btproxy.py", "exec"), namespace)
        self.release_label = namespace["release_label"]

    def write(self, content):
        if content is None:
            self.release_file.unlink(missing_ok=True)
        elif isinstance(content, bytes):
            self.release_file.write_bytes(content)
        else:
            self.release_file.write_bytes(content.encode("utf-8"))

    def device_build(self, db=None):
        return lva_main().device_build(db=self.apk_db if db is None else db, release_file=self.release_file)

    async def test_f1_named_as_the_page_names_it(self):
        main = lva_main()
        self.assertEqual(main._RELEASE_NAME.pattern, self.system.RELEASE_NAME.pattern)
        self.assertEqual(main._RELEASE_FILE.as_posix(), "/usr/share/biscuit/release")
        self.assertEqual(self.proxy_file, "/usr/share/biscuit/release")
        differs = {}
        for index, (content, wanted) in enumerate(self.CASES):
            self.write(content)
            self.assertEqual(self.device_build(), wanted, f"case {index}")
            self.assertEqual(self.system.display_version(self.BUILD), wanted, f"the page names case {index} otherwise")
            proxy = self.release_label()
            if proxy != (wanted if wanted.startswith("v") else ""):       # the proxy names no build
                differs[index] = proxy
        self.assertEqual(differs, self.PROXY_DIFFERS)
        # No apk database, or no device package in it: nothing, and the assistant's own version is shown.
        self.write(self.CASES[1][0])
        self.assertIsNone(self.device_build(db=self.tmp / "no-such-db"))
        other = self.tmp / "other-db"
        other.write_text("P:linux-amazon-biscuit\nV:7.0.0-r247\n\n", encoding="utf-8")
        self.assertIsNone(self.device_build(db=other))
        print(f"  RECORD F1: the firmware named as the page names it in {len(self.CASES)} cases; the proxy differs "
              f"in {len(differs)} (a file naming another build)", flush=True)

    async def test_f1_project_version_over_the_wire(self):
        ha = await self.ha()
        for content, wanted in ((self.CASES[1][0], "v1.1"), (self.CASES[6][0], "v1.1"), (None, "r353")):
            self.write(content)
            self.state.device_build = self.device_build()
            info = await asyncio.wait_for(ha.device_info(), 5)
            self.assertEqual(info.project_version, wanted)
        self.state.device_build = self.device_build(db=self.tmp / "no-such-db")
        info = await asyncio.wait_for(ha.device_info(), 5)
        self.assertEqual(info.project_version, self.state.version)


class VisitLink(ServerCase):
    """CS12, the satellite part: DeviceInfoResponse.webserver_port is the settings page's
    port, so Home Assistant shows "Visit" on the device page. Read from the page's file as
    the page reads it (biscuit_system.settings_port, imported from the device directory and
    compared case by case), as aioesphomeapi's client gets it."""

    async def test_cs12_webserver_port_is_the_settings_page(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("biscuit_system_under_test", DEV / "biscuit_system.py")
        system = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(system)
        port_file = self.tmp / "settings-port"
        for module in (self.L.sat, system):
            patcher = mock.patch.object(module, "SETTINGS_PORT_FILE", str(port_file))
            patcher.start()
            self.addCleanup(patcher.stop)
        ha = await self.ha()
        cases = [(None, 8080), ("8000\n", 8000), ("80\n", 80), ("1024", 1024), ("65535\n", 65535), ("", 8080),
                 ("eighty", 8080), ("443\n", 8080), ("65536", 8080), ("-1", 8080), (b"\xff\xfe", 8080)]
        for content, wanted in cases:
            if content is None:
                port_file.unlink(missing_ok=True)
            elif isinstance(content, bytes):
                port_file.write_bytes(content)
            else:
                port_file.write_text(content, encoding="ascii")
            info = await asyncio.wait_for(ha.device_info(), 5)
            self.assertEqual(info.webserver_port, wanted, f"case {cases.index((content, wanted))}")
            self.assertEqual(system.settings_port(), wanted, f"the page reads case {cases.index((content, wanted))} otherwise")
        print(f"  RECORD CS12: webserver_port as the page reads it in {len(cases)} cases", flush=True)


class Encryption(ServerCase):
    """N-1, the encrypted connection: plain and encrypted (Noise) clients on one port, the first
    byte of each connection choosing its kind, with the key the settings page made (loaded by
    __main__'s read-only loader from the page's file format; synthetic). Home Assistant is
    aioesphomeapi's own client, with the key and without it; raw clients speak each kind by hand."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.L.api._HANDSHAKES.clear()
        self.addCleanup(self.L.api._HANDSHAKES.clear)
        self.persist = self.tmp / "persist"
        self.persist.mkdir()
        self.key_file = self.persist / "encryption.key"
        # As main() does before it serves (its check of VoiceSatelliteProtocol's start): the
        # entities exist before the first connection, so a snapshot before it compares like for like.
        self.L.sat.VoiceSatelliteProtocol(self.state).state.satellite = None

    def with_key(self, require=False):
        """As after the page made a key (and Require encryption, if asked) and the service restarted:
        the key loaded from the page's file by __main__'s loader; new connections are served with it."""
        self.key_file.write_bytes(_KEY_TEXT.encode("ascii") + b"\n")
        os.chmod(self.key_file, 0o600)
        self.state.noise_psk = lva_main().read_encryption_key(self.key_file)
        self.assertEqual(self.state.noise_psk, _KEY, "the loader did not read the page's key file")
        self.state.require_encryption = require

    async def noise_client(self, source=OTHER, key=_KEY, hello=True, handshake=True) -> NoiseRawClient:
        client = await NoiseRawClient(self.L, self.port, source, key, handshake).open()
        self.clients.append(client)
        if hello:
            await client.hello()
        return client

    def kinds(self):
        return sorted(c._kind for c in self.state.connections)

    async def plain_bytes(self, hello: bytes) -> bytes:
        """What the server answers a plain client that sends these bytes, read to the end."""
        reader, writer = await asyncio.open_connection("127.0.0.1", self.port, local_addr=(SECOND, 0))
        try:
            writer.write(hello)
            return await asyncio.wait_for(reader.read(), 3)
        finally:
            writer.close()

    def plain_hello(self) -> bytes:
        pb = self.L.pb
        return b"".join(self.L.packets([(1, pb.HelloRequest(client_info="raw", api_version_major=1,
                                                             api_version_minor=10).SerializeToString())]))

    async def test_n1_both_kinds_on_one_port(self):
        """With a key and without Require: Home Assistant with the key (encrypted) and an entry
        without it (plain) are both served on the one port, beside a raw client of each kind; the
        encrypted Home Assistant holds the role and its commands count."""
        pb = self.L.pb
        self.with_key()
        ha = await self.ha(noise_psk=_KEY_TEXT)
        self.assertEqual(self.holder_peer(), HA)
        satellite = self.holder()
        self.assertEqual(satellite._kind, "noise")
        plain = await self.ha(subscribe=False)
        info = await asyncio.wait_for(plain.device_info(), 5)
        self.assertEqual(info.name, self.state.name)
        raw_plain = await self.raw(OTHER)
        raw_noise = await self.noise_client(SECOND)
        for client in (raw_plain, raw_noise):
            client.send(pb.DeviceInfoRequest(), pb.PingRequest())
            await client.wait_for(pb.PingResponse)
            await client.wait_for(pb.DeviceInfoResponse)
        self.assertEqual(self.kinds(), ["noise", "noise", "plain", "plain"])
        ha.switch_command(self.state.mute_switch_entity.key, True)
        self.assertTrue(await until(lambda: self.state.muted), "the encrypted Home Assistant's mute was not obeyed")
        self.assertIs(self.holder(), satellite)
        self.assertFalse(any(c.eof.is_set() for c in (raw_plain, raw_noise)))
        print(f"  RECORD N-1: {len(self.state.connections)} clients served on one port, kinds {self.kinds()}", flush=True)

    async def test_n1_wrong_key_closes_with_no_effect(self):
        """A client with another key is refused at the handshake (aioesphomeapi: an invalid key; a
        raw client: "Handshake MAC failure"), its connection closed, and nothing on the Echo changes;
        the encrypted Home Assistant keeps the role and is still served."""
        self.with_key()
        ha = await self.ha(noise_psk=_KEY_TEXT)
        satellite = self.holder()
        before = self.snapshot()
        wrong = self.L.esphome.APIClient("127.0.0.1", self.port, None, client_info="wrong key",
                                         noise_psk=base64.b64encode(_OTHER_KEY).decode("ascii"))
        with self.assertRaises(self.L.esphome.InvalidEncryptionKeyAPIError):
            await asyncio.wait_for(wrong.connect(login=True), 5)
        raw = await self.noise_client(OTHER, key=_OTHER_KEY, hello=False)
        self.assertTrue(await raw.closed_by_server(), "a wrong key was not closed")
        self.assertEqual(raw.failure, "Handshake MAC failure")
        self.assertTrue(await until(lambda: self.state.connections == [satellite]))
        self.assertEqual(self.changes(before, self.snapshot()), [], "a wrong key changed the Echo")
        self.assertIs(self.holder(), satellite)
        await asyncio.wait_for(ha.device_info(), 5)

    async def test_n1_wrong_key_never_holds_the_role(self):
        """With nobody connected and the role free: a wrong key never takes the role, so its close
        tells the light ring nothing (no disconnected event) and leaves no satellite."""
        self.with_key()
        before = self.snapshot()
        raw = await self.noise_client(OTHER, key=_OTHER_KEY, hello=False)
        self.assertTrue(await raw.closed_by_server())
        self.assertTrue(await until(lambda: not self.state.connections))
        self.assertIsNone(self.holder())
        self.assertEqual(self.state.peripheral_api.events, [], "the ring was told something")
        self.assertEqual(self.changes(before, self.snapshot()), [])

    async def test_n1_a_refused_connection_never_holds_the_role(self):
        """A connection refused at its first byte lingers up to 2 s after its reason, and never holds
        the voice role meanwhile. Home Assistant's encrypted entry holds the role; a client from its
        own address is refused (with Require on: a plain one; with Require off: one with another
        key); Home Assistant's connection ends: nobody holds the role, never the refused
        connection, and the ring is told Home Assistant went then, not when the refusal closes."""
        cases = ((True, "a plain client while encryption is required"), (False, "a client with another key"))
        for require, label in cases:
            self.with_key(require=require)
            ha = await self.ha(noise_psk=_KEY_TEXT, subscribe=False)
            self.assertEqual(self.holder_peer(), HA)
            if require:
                refused = await RawClient(self.L, self.port, HA).open()
                refused.write(self.plain_hello())
            else:
                refused = await NoiseRawClient(self.L, self.port, HA, _OTHER_KEY).open()
            self.clients.append(refused)
            self.assertTrue(await until(lambda: [c._kind for c in self.state.connections].count("refused") == 1),
                            f"{label}: not refused")
            self.state.peripheral_api.events.clear()
            await asyncio.wait_for(ha.disconnect(), 2)
            self.clients.remove(ha)
            self.assertTrue(await until(lambda: len(self.state.connections) == 1), f"{label}: Home Assistant stayed")
            await asyncio.sleep(0.1)
            self.assertIsNone(self.holder(), f"{label}: the refused connection took the role")
            self.assertEqual([e for e, _ in self.state.peripheral_api.events], [self.L.event.DISCONNECTED], label)
            self.assertTrue(await until(lambda: not self.state.connections, timeout=4), f"{label}: still open")
            self.assertIsNone(self.holder())
            self.assertEqual([e for e, _ in self.state.peripheral_api.events], [self.L.event.DISCONNECTED],
                             f"{label}: the refused connection's close told the ring something")
            refused.close()
            self.clients.remove(refused)

    async def test_n1_without_a_key_a_refused_connection_gives_the_role_back(self):
        """With no key loaded and Require off, a connection takes the role when it opens, as before
        N-1; one refused at its first byte (here it opens with the encrypted hello) gives the role
        back then, so nobody holds it and its close tells the ring nothing. With Require on and no
        key loaded, a connection does not take the role when it opens."""
        before = self.snapshot()
        raw = await self.noise_client(HA, hello=False)
        self.assertTrue(await raw.closed_by_server(), "the encrypted hello was not refused")
        self.assertIsNone(self.holder(), "the refused connection kept the role")
        raw.close()
        self.assertTrue(await until(lambda: not self.state.connections))
        self.assertIsNone(self.holder())
        self.assertEqual(self.state.peripheral_api.events, [], "the ring was told something")
        self.assertEqual(self.changes(before, self.snapshot()), [])
        self.state.require_encryption = True
        waiting = await self.raw(HA, hello=False)
        self.assertTrue(await until(lambda: len(self.state.connections) == 1))
        self.assertIsNone(self.holder(), "a connection took the role when it opened while encryption is required")
        waiting.write(self.plain_hello())
        self.assertTrue(await waiting.closed_by_server(), "a plain client was served while encryption is required")
        self.assertIsNone(self.holder())
        self.assertEqual(self.state.peripheral_api.events, [])

    async def test_n1_plain_refused_when_required(self):
        """With Require: a plain client is refused as ESPHome refuses it (an encrypted frame "Bad
        indicator byte"), so aioesphomeapi reports that the device requires encryption; nothing
        changes, the role is never taken, and Home Assistant with the key is served."""
        self.with_key(require=True)
        before = self.snapshot()
        plain = self.L.esphome.APIClient("127.0.0.1", self.port, None, client_info="no key")
        with self.assertRaises(self.L.esphome.RequiresEncryptionAPIError):
            await asyncio.wait_for(plain.connect(login=True), 5)
        self.assertEqual(await self.plain_bytes(self.plain_hello()), b"\x01\x00\x13\x01Bad indicator byte")
        self.assertTrue(await until(lambda: not self.state.connections))
        self.assertEqual(self.changes(before, self.snapshot()), [], "a refused plain client changed the Echo")
        self.assertEqual(self.state.peripheral_api.events, [])
        await self.ha(noise_psk=_KEY_TEXT)
        self.assertEqual(self.holder_peer(), HA)
        self.assertEqual(self.kinds(), ["noise"])

    async def test_n1_required_without_a_key_refuses_everyone(self):
        """--require-encryption with no key loaded (a broken key file): plain clients are still
        refused (never a fall back to plain) and an encrypted one is closed as without a key."""
        self.state.require_encryption = True
        plain = self.L.esphome.APIClient("127.0.0.1", self.port, None, client_info="no key")
        with self.assertRaises(self.L.esphome.RequiresEncryptionAPIError):
            await asyncio.wait_for(plain.connect(login=True), 5)
        raw = await self.noise_client(OTHER, hello=False)
        self.assertTrue(await raw.closed_by_server())
        self.assertIsNone(raw.server_hello, "an encrypted client got a server hello with no key loaded")
        self.assertIsNone(self.holder())

    async def test_n1_every_client_message_over_noise_from_a_non_satellite_changes_nothing(self):
        """Over an encrypted connection: every client-to-device message class of aioesphomeapi
        46.33.0 that is not in _EFFECTS (ids 149-164 among them), sent by an encrypted client that is
        not the satellite, is decoded and answered (a ping after each) and leaves the Echo as it was."""
        from aioesphomeapi import api_options_pb2
        from aioesphomeapi.core import MESSAGE_TYPE_TO_PROTO
        pb = self.L.pb
        self.with_key()
        await self.ha(noise_psk=_KEY_TEXT)
        self.assertEqual(self.holder_peer(), HA)
        other = await self.noise_client(OTHER)
        sent, changed = {}, {}
        for msg_type, cls in sorted(MESSAGE_TYPE_TO_PROTO.items()):
            source = cls.DESCRIPTOR.GetOptions().Extensions[api_options_pb2.source]
            if source == api_options_pb2.SOURCE_SERVER or cls in self.L.sat._EFFECTS or cls.__name__ in _NOT_SENT:
                continue
            sent[msg_type] = cls.__name__
            before = self.snapshot()
            other.received.clear()
            other.send(cls(), pb.PingRequest())
            try:
                await other.wait_for(pb.PingResponse)
            except AssertionError:
                changed[cls.__name__] = ["no answer to the ping after it"]
                break
            await asyncio.sleep(0.02)
            difference = self.changes(before, self.snapshot())
            if other.eof.is_set():
                difference.append("the sender's connection closed")
            if difference:
                changed[cls.__name__] = difference
                break
        for msg_type in _NEW_CLIENT_IDS:
            self.assertIn(msg_type, sent, f"message id {msg_type} was not sent: not aioesphomeapi 46.33.0?")
        self.assertEqual(changed, {}, "messages over an encrypted connection changed the Echo")
        print(f"  RECORD N-1: {len(sent)} client message classes over Noise, ids "
              f"{min(i for i in sent if i >= 149)}-{max(sent)} among them", flush=True)

    async def test_n1_a_plain_entry_still_served_after_a_key_appears(self):
        """A Home Assistant entry set up without a key: served before the key exists, and still
        served (role, commands, the voice handshake) after the page made a key and the service
        restarted with it, while Require is off; an encrypted client is served beside it."""
        pb = self.L.pb
        ha = await self.ha()
        ha.switch_command(self.state.mute_switch_entity.key, True)
        self.assertTrue(await until(lambda: self.state.muted))
        await asyncio.wait_for(ha.disconnect(), 2)
        self.clients.remove(ha)
        self.assertTrue(await until(lambda: not self.state.connections))
        self.with_key()
        ha = await self.ha()
        self.assertEqual(self.holder_peer(), HA, "the plain entry did not get the role back")
        self.assertEqual(self.kinds(), ["plain"])
        ha.switch_command(self.state.mute_switch_entity.key, False)
        self.assertTrue(await until(lambda: not self.state.muted), "the plain entry's command was not obeyed")
        encrypted = await self.noise_client(OTHER)
        encrypted.send(pb.PingRequest())
        await encrypted.wait_for(pb.PingResponse)
        await asyncio.wait_for(ha.device_info(), 5)

    async def test_n1_api_encryption_supported_is_false_with_and_without_a_key(self):
        """DeviceInfoResponse never says Home Assistant may set the key (api_encryption_supported, and
        api_encryption_provisionable), without a key, and with one on both kinds of connection."""
        pb = self.L.pb
        seen = []
        client = await self.ha(subscribe=False)
        seen.append(("no key, plain", await asyncio.wait_for(client.device_info(), 5)))
        self.with_key()
        for label, psk in (("key, plain", None), ("key, encrypted", _KEY_TEXT)):
            client = await self.ha(subscribe=False, noise_psk=psk)
            seen.append((label, await asyncio.wait_for(client.device_info(), 5)))
        for label, info in seen:
            self.assertIs(info.api_encryption_supported, False, label)
            self.assertIs(info.api_encryption_provisionable, False, label)
        raw = await self.noise_client(OTHER)
        raw.send(pb.DeviceInfoRequest())
        answer = await raw.wait_for(pb.DeviceInfoResponse)
        self.assertFalse(answer.api_encryption_supported)
        print(f"  RECORD N-1: api_encryption_supported false in {len(seen) + 1} cases", flush=True)

    async def test_n1_set_key_is_refused_on_both_paths(self):
        """NoiseEncryptionSetKeyRequest (id 124), from the encrypted satellite, a plain entry and raw
        clients of each kind: each gets NoiseEncryptionSetKeyResponse(success=False) and stays
        connected; the key in use, the key file (byte for byte, and its time) and its directory are
        unchanged. Also without any key. Id 124 is not in _EFFECTS."""
        pb = self.L.pb
        self.with_key()
        key_bytes, key_time = self.key_file.read_bytes(), os.stat(self.key_file).st_mtime_ns
        listing = sorted(os.listdir(self.persist))
        new_key = _OTHER_KEY
        ha = await self.ha(noise_psk=_KEY_TEXT)
        self.assertEqual(self.holder_peer(), HA)
        self.assertIs(await asyncio.wait_for(ha.noise_encryption_set_key(new_key), 5), False, "the satellite set a key")
        await asyncio.wait_for(ha.device_info(), 5)
        plain = await self.ha(subscribe=False)
        self.assertIs(await asyncio.wait_for(plain.noise_encryption_set_key(new_key), 5), False, "a plain entry set a key")
        await asyncio.wait_for(plain.device_info(), 5)
        answered = 2
        for client in (await self.raw(OTHER), await self.noise_client(SECOND)):
            client.send(pb.NoiseEncryptionSetKeyRequest(key=new_key), pb.PingRequest())
            await client.wait_for(pb.PingResponse)
            [answer] = [m for m in client.received if isinstance(m, pb.NoiseEncryptionSetKeyResponse)]
            self.assertFalse(answer.success)
            self.assertFalse(client.eof.is_set(), "the connection closed")
            answered += 1
        self.state.noise_psk = None
        bare = await self.raw(OTHER)
        bare.send(pb.NoiseEncryptionSetKeyRequest(key=new_key), pb.PingRequest())
        await bare.wait_for(pb.PingResponse)
        [answer] = [m for m in bare.received if isinstance(m, pb.NoiseEncryptionSetKeyResponse)]
        self.assertFalse(answer.success)
        answered += 1
        await asyncio.sleep(0.1)
        self.assertEqual(self.key_file.read_bytes(), key_bytes, "the key file changed")
        self.assertEqual(os.stat(self.key_file).st_mtime_ns, key_time, "the key file was written")
        self.assertEqual(sorted(os.listdir(self.persist)), listing, "a file appeared beside the key")
        self.assertFalse(any(c.eof.is_set() for c in self.clients if isinstance(c, RawClient)))
        self.assertNotIn(pb.NoiseEncryptionSetKeyRequest, self.L.sat._EFFECTS)
        print(f"  RECORD N-1: id 124 answered success=False {answered} times; key file unchanged", flush=True)

    async def test_n1_at_most_five_handshakes_per_address_a_minute(self):
        """At most HANDSHAKES_PER_MINUTE (5) encrypted handshakes per source address in a minute:
        the sixth gets the server hello and "Too many handshakes" before any key work; another
        address and plain clients are not held back; a minute later the address may again.
        aioesphomeapi reports a handshake failure then, not a wrong key."""
        api = self.L.api
        self.assertEqual(api.HANDSHAKES_PER_MINUTE, 5)
        self.with_key()
        clock = FakeClock(1000.0)
        made = []
        real = api.APIServer._noise_handle_hello

        def counted(proto):
            made.append(proto.peer)         # the server starts its key work here
            return real(proto)

        with mock.patch.object(api, "_handshake_clock", clock), \
                mock.patch.object(api.APIServer, "_noise_handle_hello", autospec=True, side_effect=counted):
            for _ in range(5):
                client = await self.noise_client(OTHER)
                clock.now += 5
            self.assertEqual(len(made), 5)
            refused = await self.noise_client(OTHER, hello=False)
            self.assertTrue(await refused.closed_by_server(), "the sixth handshake in a minute was served")
            self.assertEqual(refused.failure, "Too many handshakes")
            self.assertIsNotNone(refused.server_hello)
            self.assertEqual(len(made), 5, "key work was done for a refused handshake")
            await self.noise_client(SECOND)
            await self.raw(OTHER)
            clock.now += 60
            await self.noise_client(OTHER)
            with mock.patch.object(api, "HANDSHAKES_PER_MINUTE", 0):
                limited = self.L.esphome.APIClient("127.0.0.1", self.port, None, client_info="limited",
                                                   noise_psk=_KEY_TEXT)
                with self.assertRaises(self.L.esphome.HandshakeAPIError) as caught:
                    await asyncio.wait_for(limited.connect(login=True), 5)
                self.assertNotIsInstance(caught.exception, self.L.esphome.InvalidEncryptionKeyAPIError)
                self.assertIn("Too many handshakes", str(caught.exception))

    async def test_n1_an_unfinished_handshake_is_closed_after_the_first_frame_time(self):
        """The first-frame timeout on the encrypted path: a client that sent only the client hello
        is closed after FIRST_FRAME_S (patched to 1 s); one whose handshake finished is kept."""
        self.with_key()
        with mock.patch.object(self.L.api, "FIRST_FRAME_S", 1.0):
            waiting = await self.noise_client(OTHER, hello=False, handshake=False)
            finished = await self.noise_client(SECOND, hello=False)
            await asyncio.wait_for(finished.ready.wait(), 3)
            began = time.monotonic()
            self.assertTrue(await waiting.closed_by_server(timeout=3), "an unfinished handshake stayed open")
            self.assertLess(time.monotonic() - began, 2.5)
            await asyncio.sleep(0.5)
            self.assertFalse(finished.eof.is_set(), "a finished handshake was closed")

    async def test_n1_connection_cap_counts_encrypted_connections(self):
        """The connection cap (8) holds for encrypted connections: a ninth closes the oldest one that
        does not hold the role; the encrypted Home Assistant keeps it."""
        self.with_key()
        await self.ha(noise_psk=_KEY_TEXT)
        satellite = self.holder()
        first = await self.noise_client(OTHER, hello=False, handshake=False)
        await until(lambda: len(self.L.api.APIServer._open) == 2)
        others = [await self.noise_client(SECOND if i % 2 else OTHER, hello=False, handshake=False) for i in range(7)]
        self.assertTrue(await first.closed_by_server(), "the ninth connection did not close the oldest idle one")
        await asyncio.sleep(0.2)
        self.assertFalse(any(c.eof.is_set() for c in others))
        self.assertIs(self.holder(), satellite)
        self.assertEqual(len(self.L.api.APIServer._open), 8)

    async def test_n1_bad_encrypted_messages_close(self):
        """On the encrypted path, as on the plain one: an unknown message type, a message whose own
        length is not what follows it, and a later frame that is not an encrypted one each close the
        connection; Home Assistant's connection is not touched."""
        pb = self.L.pb
        self.with_key()
        ha = await self.ha(noise_psk=_KEY_TEXT)
        unknown = await self.noise_client(OTHER)
        unknown.write(unknown.encrypted(9999, b""))
        self.assertTrue(await unknown.closed_by_server(), "message type 9999 was not refused")
        wrong_length = await self.noise_client(SECOND)
        wrong_length.write(wrong_length.encrypted(7, b"", length=5))
        self.assertTrue(await wrong_length.closed_by_server(), "a wrong message length was not refused")
        plain_later = await self.noise_client(OTHER)
        plain_later.write(b"".join(self.L.packets([(7, pb.PingRequest().SerializeToString())])))
        self.assertTrue(await plain_later.closed_by_server(), "a plain frame on an encrypted connection was not refused")
        await asyncio.wait_for(ha.device_info(), 5)

    async def test_n1_a_message_too_long_for_an_encrypted_frame_is_left_out(self):
        """Encrypted frames cannot exceed 65535 bytes: a longer message is left out (with a log
        line) rather than sent with a cut length, and the connection stays in step."""
        pb = self.L.pb
        self.with_key()
        client = await self.noise_client(OTHER)
        [proto] = self.protocols(OTHER)
        big = pb.VoiceAssistantConfigurationResponse(available_wake_words=[
            pb.VoiceAssistantWakeWord(id=f"word_{i:04d}", wake_word="x" * 200) for i in range(400)])
        self.assertGreater(big.ByteSize(), 65535)
        proto.send_messages([big, pb.PingResponse()])
        await client.wait_for(pb.PingResponse)
        self.assertFalse(any(isinstance(m, pb.VoiceAssistantConfigurationResponse) for m in client.received))
        client.received.clear()
        client.send(pb.PingRequest())
        await client.wait_for(pb.PingResponse)
        self.assertFalse(client.eof.is_set())

    async def test_n1_refusals_on_the_encrypted_path_are_rate_limited(self):
        """Thirty wrong keys (the handshake limit raised for the case) give at most eleven warning
        lines, as every refusal of the API does."""
        self.with_key()
        records = []
        handler = logging.Handler(logging.WARNING)
        handler.emit = records.append
        logger = logging.getLogger("linux_voice_assistant")
        logger.addHandler(handler)
        self.addCleanup(logger.removeHandler, handler)
        with mock.patch.object(self.L.api, "HANDSHAKES_PER_MINUTE", 100):
            for i in range(30):
                client = await self.noise_client(SECOND if i % 2 else OTHER, key=_OTHER_KEY, hello=False)
                self.assertTrue(await client.closed_by_server())
                client.close()
        self.assertGreaterEqual(len(records), 1)
        self.assertLessEqual(len(records), 11, f"{len(records)} warning lines for 30 wrong keys")
        self.assertFalse(any(_KEY_TEXT in r.getMessage() for r in records))


    async def noise_hello_answer(self, source=OTHER) -> bytes:
        """What the server sends a client that opens with the encrypted client hello, read to the end."""
        reader, writer = await asyncio.open_connection("127.0.0.1", self.port, local_addr=(source, 0))
        try:
            writer.write(b"\x01\x00\x00")
            return await asyncio.wait_for(reader.read(), 3)
        except ConnectionError:
            return b""
        finally:
            writer.close()

    async def test_n1_a_client_with_a_key_is_told_the_api_is_plain(self):
        """No key loaded and Require off (the default, and after "Remove key"): a client with a key,
        another key, or Home Assistant's zero-key probe gets the plain frame ESPHome devices without
        encryption send (0x00 "Bad indicator byte"), then the gentle close, so aioesphomeapi
        reports that the device uses plain text (Home Assistant then offers to remove the key from
        its entry). Nothing changes on the Echo, the role is never taken, one log line each. With
        Require on and no key loaded the close stays as it was: no reason (aioesphomeapi: the
        hello failed, or on Windows now and then a reset, as the close leaves the client's
        handshake unread), nothing that invites a client to drop its key."""
        esphome = self.L.esphome
        lines = Frames.warnings(self)
        before = self.snapshot()
        keys = (_KEY_TEXT, base64.b64encode(_OTHER_KEY).decode("ascii"), base64.b64encode(bytes(32)).decode("ascii"))
        for key in keys:
            client = esphome.APIClient("127.0.0.1", self.port, None, client_info="entry with a key", noise_psk=key)
            with self.assertRaises(esphome.EncryptionPlaintextAPIError):
                await asyncio.wait_for(client.connect(login=True), 5)
        self.assertEqual(await self.noise_hello_answer(), b"\x00Bad indicator byte")
        self.assertTrue(await until(lambda: not self.state.connections), "a refused client stayed")
        self.assertEqual(self.changes(before, self.snapshot()), [], "a refused client changed the Echo")
        self.assertIsNone(self.holder())
        self.assertEqual(self.state.peripheral_api.events, [], "the ring was told something")
        told = [line for line in lines if "encrypted (Noise) client" in line]
        self.assertEqual(len(told), len(keys) + 1, lines)
        self.state.require_encryption = True
        client = esphome.APIClient("127.0.0.1", self.port, None, client_info="entry with a key", noise_psk=_KEY_TEXT)
        with self.assertRaises(esphome.HandshakeAPIError) as caught:
            await asyncio.wait_for(client.connect(login=True), 5)
        self.assertNotIsInstance(caught.exception, (esphome.EncryptionPlaintextAPIError, esphome.InvalidEncryptionKeyAPIError),
                                 "Require without a key gave a reason")
        self.assertEqual(await self.noise_hello_answer(), b"", "Require without a key gave a reason")
        print(f"  RECORD N-1: {len(keys) + 1} clients with a key told the API is plain; none with Require on", flush=True)

class EncryptionKeyFile(Reported, unittest.TestCase):
    """N-1: read_encryption_key, __main__.py's read-only key loader, cut out with ast and run with
    the standard library (so it also runs under WSL, where the link, FIFO and mode cases need a
    Linux file system). The settings page's file (the base64 text of 32 bytes and one line end) is
    the only thing it loads; anything else loads no key, with one log line that never holds the
    file's content; nothing is ever created or changed. By reading: main() never calls upstream's
    read_or_create_encryption_key, and the key it loads is what the API and the mDNS record get."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(dir=_TMP, prefix="lva-key-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.path = self.tmp / "encryption.key"
        self.lines = []
        self.logger = logging.getLogger("lva-test.key")
        self.logger.propagate = False
        handler = logging.Handler(logging.DEBUG)
        handler.emit = lambda record: self.lines.append(record.getMessage())
        self.logger.addHandler(handler)
        self.addCleanup(self.logger.removeHandler, handler)
        node = function_source(DEV / "lva-src" / "__main__.py", "read_encryption_key")
        namespace = {"os": os, "stat": stat, "base64": base64, "binascii": binascii, "Path": Path,
                     "Optional": Optional, "_LOGGER": self.logger}
        module = ast.Module(body=[node], type_ignores=[])
        exec(compile(ast.fix_missing_locations(module), "<lva-src __main__.py>", "exec"), namespace)  # noqa: S102 - the port's own code
        self.read = namespace["read_encryption_key"]

    def put(self, content: bytes, mode=0o600) -> None:
        self.path.write_bytes(content)
        os.chmod(self.path, mode)

    def refused(self, label: str, secret: Optional[str] = None) -> None:
        """The file loads no key, with one log line not holding the secret; the file is as it was."""
        before = (self.path.read_bytes(), os.stat(self.path).st_mtime_ns) if self.path.is_file() and not self.path.is_symlink() else None
        self.lines.clear()
        self.assertIsNone(self.read(self.path), f"{label}: a key was loaded")
        self.assertEqual(len(self.lines), 1, f"{label}: {self.lines}")
        for text in filter(None, (secret, _KEY_TEXT)):
            for at in range(0, len(text) - 8, 4):
                self.assertNotIn(text[at:at + 8], self.lines[0], f"{label}: the log line holds the content")
        if before is not None:
            self.assertEqual((self.path.read_bytes(), os.stat(self.path).st_mtime_ns), before, f"{label}: changed")

    def test_n1_the_pages_key_file_is_loaded(self):
        for _ in range(20):
            text = base64.b64encode(os.urandom(32))          # as the page's new_encryption_key()
            self.put(text + b"\n")
            self.lines.clear()
            self.assertEqual(self.read(self.path), base64.b64decode(text))
            self.assertEqual(self.lines, [], "a good key file was logged about")
        self.put(_KEY_TEXT.encode("ascii") + b"\n")
        self.assertEqual(self.read(self.path), _KEY)
        self.assertEqual(self.path.read_bytes(), _KEY_TEXT.encode("ascii") + b"\n", "the loader changed the file")

    def test_n1_anything_else_loads_no_key(self):
        text = _KEY_TEXT.encode("ascii")
        last = text[42:43]
        alphabet = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
        loose = alphabet[alphabet.index(last) + 1:alphabet.index(last) + 2]   # same 32 bytes, other unused bits
        self.assertEqual(base64.b64decode(text[:42] + loose + b"="), _KEY)
        cases = {
            "empty": b"", "no line end": text, "CR LF": text + b"\r\n", "two line ends": text + b"\n\n",
            "a space before": b" " + text + b"\n", "a space after": text + b" \n", "a byte more": text + b"\nx",
            "31 bytes": base64.b64encode(bytes(31)) + b"\n", "33 bytes": base64.b64encode(bytes(33)) + b"\n",
            "not the page's text for its bytes": text[:42] + loose + b"=\n",
            "URL-safe alphabet": base64.urlsafe_b64encode(b"\xfb\xff" * 16) + b"\n",
            "hexadecimal": _KEY.hex().encode("ascii") + b"\n", "no padding": text[:43] + b"\n",
            "a line end inside": text[:20] + b"\n" + text[20:43] + b"\n", "not ASCII": b"\xff" * 44 + b"\n",
            "a large file": text + b"\n" + b"A" * 100000,
        }
        for label, content in cases.items():
            self.put(content)
            self.refused(label, secret=content.decode("ascii", "replace"))
        self.path.unlink()
        self.refused("no file")
        self.assertFalse(self.path.exists(), "a key file was made")
        self.path.mkdir()
        self.refused("a directory")
        print(f"  RECORD N-1: {len(cases) + 2} key files refused, one log line each", flush=True)

    def test_n1_the_keys_anyone_knows_load_no_key(self):
        """The two keys anyone knows, written as the page writes a key: 32 zero bytes (aioesphomeapi's
        ZERO_NOISE_PSK, with which Home Assistant offers a device a key) and 32 '0' characters (Home
        Assistant's PROBE_NOISE_PSK). Each loads no key, with the same one line as any other file
        that is not the page's."""
        self.put(b"")
        self.refused("empty")
        line = self.lines[0]
        for label, key in (("32 zero bytes", bytes(32)), ("32 '0' characters", b"0" * 32)):
            text = base64.b64encode(key)
            self.put(text + b"\n")
            self.refused(label, secret=text.decode("ascii"))
            self.assertEqual(self.lines, [line], f"{label}: another line")

    @unittest.skipIf(os.name != "posix", "links, FIFOs and file modes: run under Linux (WSL)")
    def test_n1_links_fifos_and_modes(self):
        """A link to a good key file is not followed; a FIFO is refused without waiting; a key file
        others may read is loaded, with one warning."""
        good = self.tmp / "good.key"
        good.write_bytes(_KEY_TEXT.encode("ascii") + b"\n")
        os.chmod(good, 0o600)
        os.symlink(good, self.path)
        self.refused("a link to a good key file")
        self.path.unlink()
        os.mkfifo(self.path)
        result = []
        worker = threading.Thread(target=lambda: result.append(self.read(self.path)), daemon=True)
        self.lines.clear()
        worker.start()
        worker.join(5)
        self.assertFalse(worker.is_alive(), "reading a FIFO waited")
        self.assertEqual(result, [None])
        self.assertEqual(len(self.lines), 1, self.lines)
        self.path.unlink()
        self.put(_KEY_TEXT.encode("ascii") + b"\n", mode=0o644)
        self.lines.clear()
        self.assertEqual(self.read(self.path), _KEY)
        self.assertEqual(len(self.lines), 1, self.lines)
        self.assertIn("0644", self.lines[0])
        self.assertNotIn(_KEY_TEXT[:8], self.lines[0])

    def test_n1_no_key_is_ever_made(self):
        """No file appears where the key would be, and by reading: nothing in lva-src calls upstream's
        read_or_create_encryption_key or create_encryption_key_file (upstream's api_server.py keeps
        the latter, uncalled; upstream's encryption.py, which calls both, is imported by __main__ only
        for encryption_key_path); main() loads the key with load_api_encryption, which reads it with
        read_encryption_key, and does not have upstream's path check make the key's directory; the
        package's install scripts never name the key file."""
        self.assertIsNone(self.read(self.tmp / "missing" / "encryption.key"))
        self.assertIsNone(self.read(self.path))
        self.assertEqual(sorted(os.listdir(self.tmp)), [], "a file or a directory was made")
        for path in sorted((DEV / "lva-src").glob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Call):
                    name = ast.unparse(node.func).rsplit(".", 1)[-1]
                    self.assertNotIn(name, ("read_or_create_encryption_key", "create_encryption_key_file"),
                                     f"{path.name}:{node.lineno} calls {name}")
                if isinstance(node, ast.ImportFrom) and node.module == "encryption":
                    self.assertEqual([a.name for a in node.names], ["encryption_key_path"], path.name)
        main = function_source(DEV / "lva-src" / "__main__.py", "main")
        text = ast.unparse(main)
        self.assertIn("noise_psk = load_api_encryption(args.enable_encryption, args.require_encryption, key_path)", text)
        assigned = [n for n in ast.walk(main) if isinstance(n, (ast.Assign, ast.AnnAssign))
                    and "noise_psk" in [ast.unparse(t) for t in (n.targets if isinstance(n, ast.Assign) else [n.target])]]
        self.assertEqual(len(assigned), 1, "noise_psk is set elsewhere in main()")
        self.assertIn("encryption_enabled=False", text)
        self.assertIn("state.require_encryption = args.require_encryption", text)
        load = ast.unparse(function_source(DEV / "lva-src" / "__main__.py", "load_api_encryption"))
        self.assertIn("read_encryption_key(key_path) if enable_encryption else None", load)
        for name in ("device-amazon-biscuit.post-install", "device-amazon-biscuit.post-upgrade",
                     "device-amazon-biscuit.pre-upgrade"):
            self.assertNotIn("encryption", (DEV / name).read_text(encoding="utf-8"), name)
        initd = (DEV / "biscuit-voice-assistant.initd").read_text(encoding="utf-8")
        self.assertEqual(re.findall(r"[^\n]*>[^\n]*encryption\.key", initd), [], "the init script writes the key file")

    def test_n1_main_keeps_starting_and_loads_only_the_pages_key(self):
        """main() run to just past the key step (stopped at get_version), with --enable-encryption:
        a missing key file is not made and the start goes on; the page's key is loaded; Require
        without a key logs an error and goes on; the key text is in no log line. Imports __main__
        (lva_main())."""
        import contextlib
        import io
        M = lva_main()

        class Stopped(Exception):
            pass

        def run(*argv):
            lines = []
            handler = logging.Handler(logging.DEBUG)
            handler.emit = lambda record: lines.append(f"{record.levelname} {record.getMessage()}")
            logger = logging.getLogger("linux_voice_assistant")
            logger.addHandler(handler)
            level = logger.level
            logger.setLevel(logging.INFO)
            try:
                with mock.patch.object(sys, "argv", ["linux_voice_assistant", "--name", "test", "--network-interface", "lo",
                                                     "--host", "127.0.0.1", "--mac-address", "02:00:00:00:00:01",
                                                     "--preferences-file", str(self.tmp / "prefs.json"), *argv]), \
                        mock.patch.object(M.logging, "basicConfig", mock.Mock()), \
                        mock.patch.object(M, "get_version", mock.Mock(side_effect=Stopped)), \
                        contextlib.redirect_stderr(io.StringIO()):
                    with self.assertRaises(Stopped, msg=f"main() stopped before the key step's end: {argv}"):
                        asyncio.run(M.main())
            finally:
                logger.removeHandler(handler)
                logger.setLevel(level)
            return [line for line in lines if "encryption" in line.lower()]

        key = ["--enable-encryption", "--encryption-key-file", str(self.path)]
        lines = run(*key)
        self.assertFalse(self.path.exists(), "main() made a key file")
        self.assertEqual(len(lines), 2, lines)
        self.assertIn("does not exist", lines[0])
        self.assertIn("API encryption: disabled", lines[1])
        self.put(_KEY_TEXT.encode("ascii") + b"\n")
        lines = run(*key)
        self.assertEqual(len(lines), 1, lines)
        self.assertIn("API encryption: enabled", lines[0])
        lines = run(*key, "--require-encryption")
        self.assertIn("API encryption: required", lines[-1])
        self.put(b"broken\n")
        lines = run(*key, "--require-encryption")
        self.assertTrue(lines[-1].startswith("ERROR") and "every client is refused" in lines[-1], lines)
        lines = run()
        self.assertEqual(lines, ["INFO API encryption: disabled (plaintext)"])
        self.assertEqual(self.path.read_bytes(), b"broken\n")


class EncryptionAdvertised(Reported, unittest.TestCase):
    """N-1: the mDNS record carries api_encryption only when a key was loaded. Upstream's
    start_discovery (zeroconf.py, unchanged) with a stand-in for AsyncZeroconf that records the
    service, given what main() gives it (encrypted=noise_psk is not None, noise_psk from
    load_api_encryption). Imports __main__ (lva_main())."""

    def test_n1_advertising_follows_the_key(self):
        M = lva_main()
        zeroconf = sys.modules["linux_voice_assistant.zeroconf"]
        tmp = Path(tempfile.mkdtemp(dir=_TMP, prefix="lva-mdns-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        path = tmp / "encryption.key"
        registered = []

        class StandIn:
            async def async_register_service(self, info):
                registered.append(info)

        cases = ((True, _KEY_TEXT.encode("ascii") + b"\n", True), (True, None, False),
                 (False, _KEY_TEXT.encode("ascii") + b"\n", False), (True, b"broken\n", False))
        with mock.patch.object(zeroconf, "AsyncZeroconf", StandIn), \
                self.assertLogs("linux_voice_assistant", logging.INFO):
            for enable, content, wanted in cases:
                if content is None:
                    path.unlink(missing_ok=True)
                else:
                    path.write_bytes(content)
                psk = M.load_api_encryption(enable, False, path)
                asyncio.run(zeroconf.start_discovery(enabled=True, port=6053, mac_address="02:00:00:00:00:01",
                                                     host_ip_address="192.0.2.10", name="biscuit-test",
                                                     encrypted=psk is not None))
                properties = registered[-1].properties
                self.assertEqual(b"api_encryption" in properties, wanted, (enable, content))
                if wanted:
                    self.assertEqual(properties[b"api_encryption"], _NOISE_PROTOCOL)
        main = function_source(DEV / "lva-src" / "__main__.py", "main")
        calls = [n for n in ast.walk(main) if isinstance(n, ast.Call) and ast.unparse(n.func) == "start_discovery"]
        self.assertEqual(len(calls), 1)
        self.assertEqual({k.arg: ast.unparse(k.value) for k in calls[0].keywords}.get("encrypted"), "noise_psk is not None")
        print(f"  RECORD N-1: api_encryption advertised in {sum(c[2] for c in cases)} of {len(cases)} cases", flush=True)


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
    """External wake words offered by Home Assistant, end to end: v2.0.0 lists
    an offered word under its name ("Download - MWW - <phrase>"), downloads it
    in a worker thread when Home Assistant chooses it, into
    wakewords/downloaded/microwakeword, with the port's hardening
    (wake_word_download.py)."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.web = WakeWordServer()
        self.addCleanup(self.web.close)
        self.loaded = sys.modules["pymicro_wakeword"].MicroWakeWord.loaded
        self.loaded.clear()
        self.dl_dir = self.state.wake_word_root / "downloaded" / "microwakeword"
        self.outside = [Path("/tmp/x.json"), Path("/tmp/x.tflite"), self.state.wake_word_root / "x.json",
                        self.state.wake_word_root / "downloaded" / "x.json", self.tmp / "x.json"]
        self.existed = {p for p in self.outside if p.exists()}

    def assert_confined(self):
        """Nothing written outside downloaded/microwakeword, and no .part left."""
        for path in self.state.wake_word_root.rglob("*"):
            if path.is_file():
                self.assertEqual(path.resolve().parent, self.dl_dir.resolve(),
                                 f"{path} is outside the download directory")
                self.assertFalse(path.name.endswith(".part"), f"{path} was left behind")
        for path in self.outside:
            if path not in self.existed:
                self.assertFalse(path.exists(), f"{path} was written")

    @staticmethod
    def word(eww_id, url, phrase=None):
        return types.SimpleNamespace(id=eww_id, wake_word=phrase or f"Test {eww_id}", trained_languages=["en"],
                                     model_type="micro", model_size=len(WakeWordServer.MODEL),
                                     model_hash="0" * 64, url=url)

    @staticmethod
    def listed(phrase):
        """The id v2.0.0 lists an offered wake word under (external_wake_word_id)."""
        return f"Download - MWW - {phrase}"

    async def choose(self, ha, eww_id, url, phrase=None):
        """HA offers one external wake word and then chooses it. Returns the listed id."""
        word = self.word(eww_id, url, phrase)
        await ha.get_voice_assistant_configuration(5, external_wake_words=[word])
        listed = self.listed(word.wake_word)
        await ha.set_voice_assistant_configuration([listed])
        await asyncio.wait_for(ha.device_info(), 5)        # the choice has reached the Echo
        return listed

    async def download_done(self, timeout=60.0):
        """Waits for the download the choice started, if any. Returns its seconds."""
        began = time.monotonic()
        task = self.state.wake_word_download
        if task is not None:
            await asyncio.wait_for(asyncio.shield(task), timeout)
        return time.monotonic() - began

    async def offer(self, ha, eww_id, url, phrase=None):
        listed = await self.choose(ha, eww_id, url, phrase)
        await self.download_done()
        return listed

    def active(self, listed):
        return listed in self.state.wake_words

    async def test_g_bad_ids(self):
        ha = await self.ha()
        for bad in ("../x", "/tmp/x", "a/b", ".x", "x" * 65):
            listed = await self.offer(ha, bad, f"{self.web.base}/good/x.json")
            self.assertFalse(self.active(listed), f"wake word id {bad!r} was accepted")
            self.assertNotIn(listed, self.holder()._external_wake_words, f"wake word id {bad!r} was listed")
            # The download checks the id itself too, whoever asks for it.
            self.assertIsNone(self.L.wwd.download_external_wake_word(
                self.word(bad, f"{self.web.base}/good/x.json"), self.dl_dir))
        self.assertEqual(self.web.requests, [], "a download ran for an invalid id")
        self.assert_confined()

    async def test_g_bad_schemes(self):
        ha = await self.ha()
        for url in ("file:///etc/hostname", "data:,{}", "ftp://h/x"):
            listed = await self.offer(ha, "ok_test", url)
            self.assertFalse(self.active(listed), f"{url} was accepted")
            self.assertFalse((self.dl_dir / "ok_test.json").exists(), f"{url} was written")
        self.assert_confined()

    async def test_g_too_large(self):
        ha = await self.ha()
        listed = await self.offer(ha, "ok_test", f"{self.web.base}/big/ok_test.json")
        self.assertFalse(self.active(listed))
        self.assertFalse((self.dl_dir / "ok_test.json").exists(), "a 5 MiB file was kept")
        self.assert_confined()

    async def test_g_redirect_to_file(self):
        ha = await self.ha()
        listed = await self.offer(ha, "ok_test", f"{self.web.base}/redirect/ok_test.json")
        self.assertFalse(self.active(listed))
        self.assertFalse((self.dl_dir / "ok_test.json").exists(), "a redirect to file: was followed")
        self.assert_confined()

    async def test_g_closed_mid_body(self):
        ha = await self.ha()
        listed = await self.offer(ha, "cut_test", f"{self.web.base}/cutjson/cut_test.json")
        self.assertFalse(self.active(listed), "a config cut short was accepted")
        listed = await self.offer(ha, "cut_test", f"{self.web.base}/cut/cut_test.json")
        self.assertFalse(self.active(listed), "a model cut short was accepted")
        self.assertFalse((self.dl_dir / "cut_test.tflite").exists(), "a model cut short was kept")
        self.assertFalse((self.dl_dir / "cut_test.json").exists(), "the config of a refused word was kept")
        self.assertIn(self.holder(), self.state.connections, "Home Assistant's connection was lost")
        self.assert_confined()

    async def test_g_model_outside_directory(self):
        ha = await self.ha()
        listed = await self.offer(ha, "evil_test", f"{self.web.base}/evil/evil_test.json")
        self.assertFalse(self.active(listed), "a config naming ../x.tflite was accepted")
        self.assertEqual(self.loaded, [])
        self.assert_confined()

    async def test_g_refused_config_leaves_nothing(self):
        """A refused config is not kept for the next start to list."""
        ha = await self.ha()
        for kind in ("evil", "junk", "oww"):
            listed = await self.offer(ha, f"{kind}_test", f"{self.web.base}/{kind}/{kind}_test.json")
            self.assertFalse(self.active(listed), f"the {kind} config was accepted")
        left = sorted(p.name for p in self.dl_dir.iterdir())
        self.assertEqual(left, [], "refused wake word files were kept")
        self.assertFalse(any(r.endswith(".tflite") for r in self.web.requests),
                         "a model was fetched for a refused config")
        self.assertEqual(self.loaded, [])
        self.assertEqual(self.reconnects, [], "Home Assistant was reconnected though nothing was downloaded")

    async def test_g_good_and_dotted_ids(self):
        ha = await self.ha()
        for eww_id in ("ok_test", "hey.v2"):
            listed = await self.offer(ha, eww_id, f"{self.web.base}/good/{eww_id}.json")
            self.assertTrue(self.active(listed), f"good wake word {eww_id} was not loaded")
            self.assertEqual((self.dl_dir / f"{eww_id}.tflite").read_bytes(), WakeWordServer.MODEL)
            word = self.state.available_wake_words[listed]
            self.assertEqual((word.origin, word.file_id), ("downloaded", eww_id))
        self.assertEqual([p.name for p in self.loaded], ["ok_test.json", "hey.v2.json"])
        self.assertTrue(self.reconnects, "v2.0.0 reconnects Home Assistant after a download, so it reads the names")
        self.assert_confined()

    async def test_g_slow_server(self):
        """A byte every 5 s: the download ends within 45 s, and Home Assistant is
        answered while it runs (v2.0.0 downloads in a worker thread)."""
        ha = await self.ha()
        listed = await self.choose(ha, "ok_test", f"{self.web.base}/slow/ok_test.json")
        task = self.state.wake_word_download
        self.assertIsNotNone(task, "no download was started")
        began = time.monotonic()
        await asyncio.wait_for(ha.device_info(), 5)
        self.assertLess(time.monotonic() - began, 2.0, "Home Assistant waited for the download")
        self.assertFalse(task.done(), "the trickling download ended at once")
        took = await self.download_done()
        print(f"  slow server: the download ended after {took:.1f}s more", flush=True)
        self.assertFalse(self.active(listed))
        self.assertLess(took, 45.0, "a trickling download was not cut off")
        self.assertIn(self.holder(), self.state.connections, "Home Assistant's connection was lost")
        self.assert_confined()

    async def test_g_stalled_server(self):
        """Headers and then silence: refused after one operation's timeout."""
        ha = await self.ha()
        listed = await self.choose(ha, "ok_test", f"{self.web.base}/stall/ok_test.json")
        took = await self.download_done()
        self.assertFalse(self.active(listed))
        self.assertLess(took, 12.0, "a stalled download ran for 12 s or more")
        await asyncio.wait_for(ha.device_info(), 5)
        self.assert_confined()

    async def test_g_not_satellite(self):
        """A client that is not the satellite gets nothing fetched."""
        pb = self.L.pb
        await self.ha()
        other = await self.raw(OTHER)
        other.send(pb.VoiceAssistantConfigurationRequest(external_wake_words=[
            pb.VoiceAssistantExternalWakeWord(id="ok_test", wake_word="Test ok_test", trained_languages=["en"],
                                              model_type="micro", model_size=60000, model_hash="0" * 64,
                                              url=f"{self.web.base}/good/ok_test.json")]))
        await other.wait_for(pb.VoiceAssistantConfigurationResponse)
        listed = self.listed("Test ok_test")
        other.send(pb.VoiceAssistantSetConfiguration(active_wake_words=[listed]), pb.PingRequest())
        await other.wait_for(pb.PingResponse)
        proto = self.protocols(OTHER)[0]
        self.assertIn(listed, proto._external_wake_words)
        proto._set_active_wake_words([listed])      # past _EFFECTS: the download's own check
        await self.download_done()
        self.assertEqual(self.web.requests, [], "a non-satellite caused a download")
        self.assertFalse(self.active(listed))
        self.assert_confined()

    def listening_to_alexa(self):
        """The bundled Alexa listens and is stored, as on an Echo; returns its id."""
        bundled_words(self.state.wake_word_root)
        self.state.available_wake_words = self.L.wwd.load_checked_wake_words(self.state.wake_word_root, "stop").available
        alexa = "Internal - MWW - Alexa"
        self.state.wake_words = {alexa: self.state.available_wake_words[alexa].load()}
        self.state.active_wake_words = {alexa}
        self.state.preferences.active_wake_words = [self.state.available_wake_words[alexa].selection]
        self.state.save_preferences()
        return alexa

    async def test_cs3_failed_download_leaves_the_selection_and_the_file(self):
        """CS3, the download guard: Home Assistant chooses an offered word whose download
        fails (the server answers 404). The word listening before goes on listening, and the
        preferences file is the same byte for byte (upstream stored "no wake word" then)."""
        alexa = self.listening_to_alexa()
        ha = await self.ha()
        word = self.word("gone_test", f"{self.web.base}/missing/gone_test.json")
        await ha.get_voice_assistant_configuration(5, external_wake_words=[word])
        before = self.state.preferences_path.read_bytes()
        changed_before = self.state.wake_words_changed
        reconnects_before = list(self.reconnects)
        await ha.set_voice_assistant_configuration([self.listed(word.wake_word)])
        await asyncio.wait_for(ha.device_info(), 5)
        self.assertIsNotNone(self.state.wake_word_download, "no download was started")
        await self.download_done()
        self.assertIn("/missing/gone_test.json", self.web.requests)
        self.assertEqual(self.state.active_wake_words, {alexa}, "the wake word listening before was dropped")
        self.assertEqual(sorted(self.state.wake_words), [alexa])
        self.assertEqual(self.state.preferences_path.read_bytes(), before, "the preferences file changed")
        self.assertEqual(self.state.wake_words_changed, changed_before)
        self.assertEqual(self.reconnects, reconnects_before, "Home Assistant was reconnected though nothing changed")
        self.assertEqual(list(self.dl_dir.iterdir()), [], "the failed download left a file")

    async def test_cs3_explicit_empty_selection_still_saves_no_wake_word(self):
        """CS3, the download guard leaves "No wake word" alone: an empty selection from Home
        Assistant switches the wake word off and stores both slots empty."""
        self.listening_to_alexa()
        ha = await self.ha()
        await ha.set_voice_assistant_configuration([])
        await asyncio.wait_for(ha.device_info(), 5)
        self.assertEqual(self.state.active_wake_words, set())
        stored = json.loads(self.state.preferences_path.read_text(encoding="utf-8"))["active_wake_words"]
        self.assertEqual(stored, [None, None])


class WakeWordFetch(Reported, unittest.TestCase):
    """External wake words, the download function itself: one deadline for everything the
    download waits on (headers, chunk lines, redirects, a TLS handshake), with
    a 2 s operation timeout and a 3 s deadline; and the checks made before
    anything is opened. wake_word_download.py; standard library only."""

    @classmethod
    def setUpClass(cls):
        cls.L = lva_light()
        cls.web = WakeWordServer()

    @classmethod
    def tearDownClass(cls):
        cls.web.close()

    def setUp(self):
        self.wwd = self.L.wwd
        self.tmp = Path(tempfile.mkdtemp(dir=_TMP, prefix="lva-fetch-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        patcher = mock.patch.object(self.wwd, "_EWW_OP_TIMEOUT_S", 2)
        patcher.start()
        self.addCleanup(patcher.stop)

    def timed_fetch(self, url, deadline_s=3.0):
        dest = self.tmp / "x.json"
        began = time.monotonic()
        ok = self.wwd._fetch(url, dest, began + deadline_s)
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
        self.assertLessEqual(self.wwd._HttpOnlyRedirects.max_redirections, 4)
        self.assertLess(took, 6.5, "more than four redirects were followed")
        ok, took = self.timed_fetch(f"{self.web.base}/redirchain/x.json")
        self.assertFalse(ok)
        self.assertLess(took, 4.5, "a redirect chain outlasted the deadline")

    def test_g_stalled_tls_handshake_ends_at_the_deadline(self):
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(4)
        self.addCleanup(listener.close)
        with mock.patch.object(self.wwd, "_EWW_OP_TIMEOUT_S", 10):
            ok, took = self.timed_fetch(f"https://127.0.0.1:{listener.getsockname()[1]}/x.json")
        self.assertFalse(ok)
        self.assertLess(took, 4.5, "a TLS handshake that never answers outlasted the deadline")

    def test_g_ordinary_download_still_works(self):
        ok, took = self.timed_fetch(f"{self.web.base}/good/x.json")
        self.assertTrue(ok)
        self.assertEqual(json.loads((self.tmp / "x.json").read_text())["model"], "x.tflite")

    def test_g_scheme_checked_before_anything_is_opened(self):
        with mock.patch.object(self.wwd, "_OPENER") as opener:
            for url in ("file:///etc/hostname", "data:,{}", "ftp://h/x", "http:///x", ""):
                self.assertFalse(self.wwd._fetch(url, self.tmp / "x.json", time.monotonic() + 3))
        opener.open.assert_not_called()

    def test_g_redirect_handler_refuses_other_schemes(self):
        from urllib.error import URLError
        from urllib.request import Request
        handler = self.wwd._HttpOnlyRedirects()
        req = Request("http://127.0.0.1/x.json")
        for target in ("file:///etc/hostname", "ftp://h/x", "data:,{}"):
            with self.assertRaises(URLError, msg=target):
                handler.redirect_request(req, None, 302, "Found", {}, target)
        self.assertIsNotNone(handler.redirect_request(req, None, 302, "Found", {}, "http://127.0.0.1/y.json"))


class WakeWordDownload(Reported, unittest.TestCase):
    """download_external_wake_word() of wake_word_download.py, called as the
    satellite calls it, against the local server: the port's hardening re-applied
    to v2.0.0's download. Standard library only."""

    @classmethod
    def setUpClass(cls):
        cls.L = lva_light()
        cls.web = WakeWordServer()

    @classmethod
    def tearDownClass(cls):
        cls.web.close()

    def setUp(self):
        self.wwd = self.L.wwd
        self.tmp = Path(tempfile.mkdtemp(dir=_TMP, prefix="lva-download-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.dir = self.tmp / "wakewords" / "downloaded" / "microwakeword"
        self.web.requests.clear()

    def download(self, eww_id, kind, phrase="Test"):
        word = types.SimpleNamespace(id=eww_id, wake_word=phrase, trained_languages=["en"], model_type="micro",
                                     model_size=len(WakeWordServer.MODEL), model_hash="0" * 64,
                                     url=f"{self.web.base}/{kind}/{eww_id}.json")
        return self.wwd.download_external_wake_word(word, self.dir)

    def files(self):
        return sorted(p.name for p in self.tmp.rglob("*") if p.is_file())

    def test_g_good_word_is_stored_by_its_id(self):
        found = self.download("ok_test", "good", "Okay Test")
        self.assertIsNotNone(found)
        self.assertEqual((found.id, found.origin, found.file_id), ("Download - MWW - Okay Test", "downloaded", "ok_test"))
        self.assertEqual(found.wake_word_path, self.dir.resolve() / "ok_test.json")
        self.assertEqual(self.files(), ["ok_test.json", "ok_test.tflite"])

    def test_g_bad_ids_fetch_nothing(self):
        for bad in ("../x", "/tmp/x", "a/b", ".x", "x" * 65, ""):
            self.assertIsNone(self.download(bad, "good"), bad)
        self.assertEqual(self.web.requests, [])
        self.assertEqual(self.files(), [])

    def test_g_refused_words_leave_nothing(self):
        for kind in ("evil", "junk", "oww", "cut", "cutjson", "big", "redirect"):
            with self.subTest(kind=kind):
                self.assertIsNone(self.download(f"{kind}_test", kind), kind)
                self.assertEqual(self.files(), [], f"files of the refused {kind} word were kept")
        self.assertFalse(any(r.endswith(".tflite") and not r.startswith("/cut/") for r in self.web.requests),
                         f"a model was fetched for a refused config: {self.web.requests}")

    def test_g_external_wake_word_ok(self):
        ok = self.wwd.external_wake_word_ok
        good = {"type": "micro", "wake_word": "Good", "model": "good.tflite"}
        self.assertTrue(ok(good, "good"))
        for config in ({**good, "model": "../good.tflite"}, {**good, "model": "/etc/hostname"},
                       {**good, "model": "other.tflite"}, {**good, "type": "openWakeWord"},
                       {"type": "micro", "model": "good.tflite"}, [1, 2], None, "text"):
            self.assertFalse(ok(config, "good"), config)
        self.assertFalse(ok(good, "../good"))


class WakeWordStartup(Reported, unittest.TestCase):
    """Ruling R5: the downloaded wake words listed at start-up
    (load_checked_wake_words): every stored downloaded word passes
    external_wake_word_ok first; a file that is not a usable config is skipped
    with a warning, left where it is, never fatal, and never names a model
    elsewhere. Standard library only."""

    def setUp(self):
        self.L = lva_light()
        self.tmp = Path(tempfile.mkdtemp(dir=_TMP, prefix="lva-scan-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def stored(self, directory: Path):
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
        directory.mkdir(parents=True, exist_ok=True)
        for name, config in files.items():
            (directory / f"{name}.json").write_text(json.dumps(config), encoding="utf-8")
        (directory / "junk.json").write_text("<html>", encoding="utf-8")
        (directory / "binary.json").write_bytes(b"\xff\xfe\x00")
        (directory / "good.tflite").write_bytes(b"\x00")
        return sorted(p.name for p in directory.iterdir())

    def test_g_startup_scan(self):
        L = self.L
        stored = self.stored(self.tmp)
        with self.assertLogs("linux_voice_assistant.wake_word.download", logging.WARNING) as logs:
            found = L.wwd.find_downloaded_wake_words(self.tmp, "stop")
        self.assertEqual(sorted(found), ["Download - MWW - Good"])
        good = found["Download - MWW - Good"]
        self.assertEqual(good.wake_word_path, self.tmp / "good.json")
        self.assertEqual(good.type, L.models.WakeWordType.MICRO_WAKE_WORD)
        self.assertEqual((good.probability_cutoff, good.origin, good.file_id), (0.9, "downloaded", "good"))
        self.assertEqual(len(logs.records), 8, [r.getMessage() for r in logs.records])
        self.assertEqual(sorted(p.name for p in self.tmp.iterdir()), stored, "a refused file was moved or deleted")
        self.assertEqual(L.wwd.find_downloaded_wake_words(self.tmp / "missing", "stop"), {})

    def test_r5_load_checked_wake_words(self):
        """The whole start-up list: the internal words as upstream lists them, the
        downloaded ones only when they pass the check."""
        L = self.L
        root = self.tmp / "wakewords"
        for d in _WAKE_WORD_DIRS:
            (root / d).mkdir(parents=True)
        bundled_words(root)
        self.stored(root / "downloaded" / "microwakeword")
        write_config(root / "custom" / "microwakeword", "mine", "Mine", 0.6)
        loaded = L.wwd.load_checked_wake_words(root, "stop")
        self.assertIsNotNone(loaded)
        self.assertEqual(loaded.dirs, [root / d for d in _WAKE_WORD_DIRS])
        self.assertEqual(sorted(loaded.available), ["Custom - MWW - Mine", "Download - MWW - Good",
                                                    "Internal - MWW - Alexa", "Internal - MWW - Okay Nabu"])
        self.assertTrue((root / "downloaded" / "microwakeword" / "abs.json").exists())

    def test_r5_main_uses_the_checked_list(self):
        """__main__ lists the wake words with load_checked_wake_words, not upstream's unchecked loader."""
        main = function_source(DEV / "lva-src" / "__main__.py", "main")
        text = ast.unparse(main)
        self.assertIn("load_checked_wake_words(wake_word_root, args.stop_model)", text)
        self.assertNotIn("load_available_wake_words(", text, "the downloaded wake words are loaded unchecked")


class WakeWordsKeptOff(Reported, unittest.TestCase):
    """CS3, a wake word that stays off: Home Assistant's "No wake word" stores both slots
    empty ([None, None]). At start-up that loads no wake word (upstream loaded --wake-model
    and saved it, so the wake word came back at every restart). An empty or missing list,
    a stored word that is gone, and one empty slot still load as before. Imports __main__
    (lva_main())."""

    def setUp(self):
        self.M = lva_main()
        self.L = lva()
        self.tmp = Path(tempfile.mkdtemp(dir=_TMP, prefix="lva-off-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        root = self.tmp / "wakewords"
        for d in _WAKE_WORD_DIRS:
            (root / d).mkdir(parents=True)
        bundled_words(root)
        self.available = self.L.wwd.load_checked_wake_words(root, "stop").available
        self.alexa = "Internal - MWW - Alexa"
        self.nabu = "Internal - MWW - Okay Nabu"

    def start(self, stored, default="okay_nabu"):
        """What main() loads for a stored list, as main() calls it: (loaded ids, slots, default loaded)."""
        M = self.M
        ids = M.replace_hidden_wake_words(M.wake_word_ids_for_selections(stored, self.available), self.available)
        models, slots, loaded_default = M.load_startup_wake_models(stored, ids, self.available,
                                                                   first_default_wake_word_id=default,
                                                                   second_default_wake_word_id="")
        return sorted(models), slots, loaded_default

    def test_cs3_both_slots_empty_load_no_wake_word(self):
        with self.assertLogs("linux_voice_assistant.__main__", logging.INFO) as logs:
            self.assertEqual(self.start([None, None]), ([], [], False))
        self.assertEqual(len([r for r in logs.records if "listening for none" in r.getMessage()]), 1)
        self.assertEqual(self.start([None]), ([], [], False))

    def test_cs3_the_default_still_comes_where_it_came(self):
        gone = self.L.models.WakeWordSelection("downloaded", "mww", "gone_test")
        self.assertEqual(self.start([]), ([self.nabu], [self.nabu], True), "an empty list")
        self.assertEqual(self.start([], default="alexa"), ([self.alexa], [self.alexa], True), "--wake-model alexa")
        self.assertEqual(self.start([gone]), ([self.nabu], [self.nabu], True), "a stored word that is gone")
        self.assertEqual(self.start([gone, None]), ([self.nabu], [self.nabu], True), "a gone word and an empty slot")
        alexa = self.available[self.alexa].selection
        self.assertEqual(self.start([None, alexa]), ([self.alexa], [self.alexa], False), "one empty slot")
        self.assertEqual(self.start([alexa, None]), ([self.alexa], [self.alexa], False))

    def test_cs3_main_loads_through_the_keep_off(self):
        """By reading the code: main() loads the start-up wake words with load_startup_wake_models,
        given the stored list, never with upstream's load_wake_models directly."""
        main = ast.unparse(function_source(DEV / "lva-src" / "__main__.py", "main"))
        self.assertIn("load_startup_wake_models(preferences.active_wake_words, active_wake_word_ids", main)
        self.assertNotIn("load_wake_models(", main.replace("load_startup_wake_models(", ""))


class RunStallOption(Reported, unittest.TestCase):
    """CS3: --run-stall-seconds as main() reads it: 120 by default, 0 is off, a negative
    or not finite value is refused; main() puts it on the state for satellite.py. main()
    runs only to its argument checks (stopped where it would set up logging). Imports
    __main__ (lva_main())."""

    class Stopped(Exception):
        """main() got past the argument checks."""

    def run_main(self, *argv):
        """(the parsed arguments, SystemExit code or None, what argparse wrote to stderr)."""
        import argparse
        import contextlib
        import io
        M = lva_main()
        parsed = {}
        real = argparse.ArgumentParser.parse_args

        def parse_args(parser, args=None, namespace=None):
            parsed["args"] = real(parser, args, namespace)
            return parsed["args"]

        stop = mock.Mock(side_effect=self.Stopped)
        err = io.StringIO()
        code = None
        with mock.patch.object(sys, "argv", ["linux_voice_assistant", "--name", "test", *argv]), \
                mock.patch.object(argparse.ArgumentParser, "parse_args", parse_args), \
                mock.patch.object(M.logging, "basicConfig", stop), \
                mock.patch.object(M, "_setup_logging", stop), \
                contextlib.redirect_stderr(err):
            try:
                asyncio.run(M.main())
            except self.Stopped:
                pass
            except SystemExit as exit_:
                code = exit_.code
        return parsed.get("args"), code, err.getvalue()

    def test_cs3_run_stall_seconds(self):
        args, code, _ = self.run_main()
        self.assertIsNone(code)
        self.assertEqual(args.run_stall_seconds, 120.0)
        args, code, _ = self.run_main("--run-stall-seconds", "0")
        self.assertEqual((args.run_stall_seconds, code), (0.0, None))
        args, code, _ = self.run_main("--run-stall-seconds", "45")
        self.assertEqual((args.run_stall_seconds, code), (45.0, None))
        for bad in ("-1", "nan", "inf"):
            _, code, err = self.run_main(f"--run-stall-seconds={bad}")
            self.assertEqual(code, 2, bad)
            self.assertIn("--run-stall-seconds must be 0 (off) or a number of seconds", err, bad)

    def test_wc_options_the_port_does_not_have_are_refused(self):
        """v2.2.1's --peripheral-host (#717) and --enable-volume-hardware-sync (#726) do not exist here: the port has
        no network peripheral socket and the volume is the device's master. They are refused (exit 2), as is the
        port's earlier --peripheral-port."""
        for option in (("--peripheral-host", "0.0.0.0"), ("--peripheral-port", "6055"), ("--enable-volume-hardware-sync", "1")):
            args, code, err = self.run_main(*option)
            self.assertEqual(code, 2, option)
            self.assertIn("unrecognized arguments", err, option)

    def test_v11_listen_all_addresses_option(self):
        """--listen-all-addresses (VA_BIND_IFACE=any) is off unless given, takes no value, and goes with
        --bind-interface or without it."""
        args, code, _ = self.run_main()
        self.assertEqual((code, args.listen_all_addresses, args.bind_interface), (None, False, None))
        args, code, _ = self.run_main("--listen-all-addresses")
        self.assertEqual((code, args.listen_all_addresses), (None, True))
        args, code, _ = self.run_main("--listen-all-addresses", "--bind-interface", "wlan0")
        self.assertEqual((code, args.listen_all_addresses, args.bind_interface), (None, True, "wlan0"))
        _, code, err = self.run_main("--listen-all-addresses=1")
        self.assertEqual(code, 2, err)

    def test_wc_voice_pipeline_option(self):
        """--voice-pipeline exists (upstream's), has no default (the init script does not pass it, so Home Assistant's
        choice is never overwritten at a start), and takes the three choices only."""
        args, code, _ = self.run_main()
        self.assertEqual((code, args.voice_pipeline), (None, None))
        for name in ("standard", "second_verification", "incubator"):
            args, code, _ = self.run_main("--voice-pipeline", name)
            self.assertEqual((code, args.voice_pipeline), (None, name))
        _, code, err = self.run_main("--voice-pipeline", "verified")
        self.assertEqual(code, 2)
        self.assertIn("invalid choice", err)

    def test_cs3_main_puts_it_on_the_state(self):
        """By reading the code: main() sets state.run_stall_seconds from the option, which
        the pipelines read (pipeline_standard.py's run_stall_seconds; ServerState comes from
        upstream's models.py), and the satellite's timer asks the same function."""
        main = ast.unparse(function_source(DEV / "lva-src" / "__main__.py", "main"))
        self.assertIn("state.run_stall_seconds = args.run_stall_seconds", main)
        std = (DEV / "lva-src" / "pipeline_standard.py").read_text(encoding="utf-8")
        self.assertIn('getattr(state, "run_stall_seconds", DEFAULT_RUN_STALL_S)', std)
        ver = (DEV / "lva-src" / "pipeline_wake_word_verification.py").read_text(encoding="utf-8")
        self.assertIn("run_stall_seconds(self.state)", ver)
        sat = (DEV / "lva-src" / "satellite.py").read_text(encoding="utf-8")
        self.assertIn("run_stall_seconds(self.state)", sat)


class Migration(Reported, unittest.TestCase):
    """An Echo updated from v1.x: the preferences file and the wake words Home
    Assistant sent, as start_pre carries them over and v2.0.0's Migration591 reads
    them. Standard library only (plus a POSIX shell for start_pre's copy step,
    done in Python where there is none, and git for v1.1.18's models.py)."""

    def setUp(self):
        self.L = lva_light()
        self.tmp = Path(tempfile.mkdtemp(dir=_TMP, prefix="lva-migrate-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        # site-packages as installed: the tag's layout, and v1.x's download folder.
        self.sp = self.tmp / "site-packages"
        self.root = self.sp / "wakewords"
        for d in _WAKE_WORD_DIRS:
            (self.root / d).mkdir(parents=True)
        bundled_words(self.root)
        self.old = self.sp / "local" / "external_wake_words"
        self.loaded = sys.modules["pymicro_wakeword"].MicroWakeWord.loaded
        self.loaded.clear()

    def sent_by_ha(self, file_id, phrase):
        """A word Home Assistant sent to v1.x: <id>.json naming <id>.tflite beside it."""
        write_config(self.old, file_id, phrase, 0.8)

    def start(self, active):
        """v2.0.0's start on a v1.x preferences file: copy step, wake word list, migration."""
        how = run_copy_step(self.sp)
        print(f"  start_pre copy step: {how}", flush=True)
        available = self.L.wwd.load_checked_wake_words(self.root, "stop").available
        prefs = self.L.models.Preferences.from_dict({"active_wake_words": active, "volume": 0.4})
        migrated = self.L.migrations.migrate_preferences(prefs, available)
        return available, migrated

    def selection(self, origin, file_id):
        return self.L.models.WakeWordSelection(origin, "mww", file_id)

    def test_m591_alexa(self):
        available, migrated = self.start(["alexa"])
        self.assertEqual(migrated.active_wake_words, [self.selection("internal", "alexa")])
        self.assertEqual(migrated.applied_migrations, [591, 644])
        self.assertTrue(migrated.wake_word_names_changed)
        self.assertEqual(self.L.ww.wake_word_ids_for_selections(migrated.active_wake_words, available),
                         ["Internal - MWW - Alexa"])

    def test_m591_word_sent_by_ha_before(self):
        """An HA-sent id whose two files the copy step put under downloaded/microwakeword:
        the word loads under v2.0.0's loader and the stored id becomes a downloaded selection."""
        self.sent_by_ha("hey_custom", "Hey Custom")
        available, migrated = self.start(["hey_custom", "alexa"])
        dl = self.root / "downloaded" / "microwakeword"
        self.assertEqual(sorted(p.name for p in dl.iterdir()), ["hey_custom.json", "hey_custom.tflite"])
        self.assertEqual(migrated.active_wake_words, [self.selection("downloaded", "hey_custom"),
                                                      self.selection("internal", "alexa")])
        ids = self.L.ww.wake_word_ids_for_selections(migrated.active_wake_words, available)
        self.assertEqual(ids, ["Download - MWW - Hey Custom", "Internal - MWW - Alexa"])
        available[ids[0]].load()
        self.assertEqual(self.loaded, [dl / "hey_custom.json"])
        # The copy step again (the next start) changes nothing.
        run_copy_step(self.sp)
        self.assertEqual(sorted(p.name for p in dl.iterdir()), ["hey_custom.json", "hey_custom.tflite"])

    def test_m591_word_sent_by_ha_with_a_bundled_id(self):
        """An HA-sent okay_nabu beside the bundled okay_nabu: which one the stored id becomes."""
        self.sent_by_ha("okay_nabu", "Okay Nabu")
        available, migrated = self.start(["okay_nabu"])
        self.assertIn("Internal - MWW - Okay Nabu", available)
        self.assertIn("Download - MWW - Okay Nabu", available)
        [chosen] = migrated.active_wake_words
        ids = self.L.ww.wake_word_ids_for_selections(migrated.active_wake_words, available)
        shown = self.L.names.replace_hidden_wake_words(ids, available)
        print(f"RECORD Migration591, HA-sent okay_nabu beside the bundled one: the stored id becomes "
              f"{chosen.origin}/{chosen.engine}/{chosen.file_id} ({ids[0]}); after replace_hidden_wake_words "
              f"the Echo listens for {shown[0]}", flush=True)
        # Read from upstream: find_matching_wake_word_id() takes the last file_id match in dictionary
        # order, and the list is internal, then downloaded; the downloaded one also wins the name.
        self.assertEqual(chosen, self.selection("downloaded", "okay_nabu"))
        self.assertEqual(shown, ["Download - MWW - Okay Nabu"])

    def test_v1_backup_and_a_reflash_to_v1(self):
        """start_pre's .v1 backup loads under v1.1.18's loader (the port's models.py of
        d6382cb); and whether that loader starts with the migrated file is recorded."""
        try:
            source = subprocess.run(["git", "-C", str(REPO), "show",
                                     f"{_V1_COMMIT}:device/testing/device-amazon-biscuit/lva-src/models.py"],
                                    capture_output=True, check=True, timeout=60).stdout
        except (OSError, subprocess.SubprocessError) as err:
            self.skipTest(f"git show {_V1_COMMIT} is not possible here: {err}")
        path = self.tmp / "v1" / "models.py"
        path.parent.mkdir()
        path.write_bytes(source)
        spec = importlib.util.spec_from_file_location("lva_v1_models_under_test", path)
        v1 = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = v1
        self.addCleanup(sys.modules.pop, spec.name, None)
        spec.loader.exec_module(v1)
        # The file v1.x wrote (button_controls_locked left out while 0, as its save does).
        written = dataclasses.asdict(v1.Preferences(active_wake_words=["hey_custom", "alexa"], volume=0.4))
        written.pop("button_controls_locked", None)
        prefs_path = self.tmp / "voice-assistant-prefs.json"
        prefs_path.write_text(json.dumps(written, indent=4), encoding="utf-8")
        backup = Path(str(prefs_path) + ".v1")
        shutil.copy2(prefs_path, backup)             # start_pre's backup step (test-voice-initd.sh runs it)
        # v2.0.0's start migrates and saves.
        self.sent_by_ha("hey_custom", "Hey Custom")
        run_copy_step(self.sp)
        available = self.L.wwd.load_checked_wake_words(self.root, "stop").available
        loaded = self.L.models.Preferences.from_dict(json.loads(prefs_path.read_text(encoding="utf-8")))
        migrated = self.L.migrations.migrate_preferences(loaded, available)
        self.assertNotEqual(migrated, loaded)
        migrated.save(prefs_path)
        # The backup under v1.1.18's loader: what v1.x wrote.
        restored = v1.Preferences.from_dict(json.loads(backup.read_text(encoding="utf-8")))
        self.assertEqual(restored.active_wake_words, ["hey_custom", "alexa"])
        self.assertEqual(restored.volume, 0.4)
        # The migrated file under v1.1.18's loader. Its start-up then looks each stored
        # wake word up by id (v1.1.18 wake_word.py load_wake_models:
        # available_wake_words.get(wake_word_id)).
        on_v1 = v1.Preferences.from_dict(json.loads(prefs_path.read_text(encoding="utf-8")))
        v1_available = {"alexa": object(), "hey_custom": object()}
        try:
            found = [v1_available.get(word) for word in on_v1.active_wake_words if word is not None]
            starts = all(found)
            why = f"stored words {on_v1.active_wake_words!r} looked up: {['found' if f else 'unknown' for f in found]}"
        except TypeError as err:
            starts = False
            why = f"stored words are {[type(w).__name__ for w in on_v1.active_wake_words]}: lookup raises TypeError ({err})"
        print(f"RECORD v1.1.18 starts with the migrated preferences file: {'yes' if starts else 'no'} ({why}); "
              f"the .v1 backup loads", flush=True)
        self.assertFalse(starts, "v1.1.18 would start with the migrated file: the docs line of 3.16 is optional then")


class WakeDefaultV11(Reported, unittest.TestCase):
    """v1.1's default wake word, Okay Nabu (WAKE_MODEL=okay_nabu): an Echo updated with
    the old default, Alexa, as its stored wake word moves to the default once
    (apply_wake_default_v11, marker voice-wake-default-v11 beside the preferences
    file). Both rules (narrow, shipped; broad) against synthetic preferences files,
    through main()'s start-up steps in main()'s order (start()). Imports __main__
    (lva_main())."""

    ALEXA = "Internal - MWW - Alexa"
    NABU = "Internal - MWW - Okay Nabu"

    def setUp(self):
        self.M = lva_main()
        self.L = lva()
        self.tmp = Path(tempfile.mkdtemp(dir=_TMP, prefix="lva-default-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = self.tmp / "wakewords"
        for d in _WAKE_WORD_DIRS:
            (self.root / d).mkdir(parents=True)
        bundled_words(self.root)
        self.persist = self.tmp / "persist"
        self.persist.mkdir()
        self.prefs = self.persist / "voice-assistant-prefs.json"
        self.marker = self.persist / "voice-wake-default-v11"

    def available(self):
        return self.L.wwd.load_checked_wake_words(self.root, "stop").available

    def sel(self, file_id, origin="internal"):
        return {"origin": origin, "engine": "mww", "file_id": file_id}

    def write(self, active, **extra):
        """A preferences file as v2.0.0 writes it (migrations applied), or v1.x's (plain strings)."""
        data = {"active_wake_words": active, "volume": 0.4, **extra}
        if all(not isinstance(word, str) for word in active):
            data.setdefault("applied_migrations", [591, 644])
        self.prefs.write_text(json.dumps(data), encoding="utf-8")

    def start(self, wake_model="okay_nabu", rule="narrow"):
        """main()'s start-up steps, in its order: the file (made when missing), migrate_preferences,
        apply_wake_default_v11, the stored ids, load_startup_wake_models, the slot sensitivities, the
        save of the default. Returns (the slots listening, the file as saved)."""
        M, models = self.M, self.L.models
        available = self.available()
        if self.prefs.exists():
            prefs = models.Preferences.from_dict(json.loads(self.prefs.read_text(encoding="utf-8")))
        else:
            prefs = models.Preferences()
            prefs.save(self.prefs)
        migrated = M.migrate_preferences(prefs, available)
        if migrated != prefs:
            prefs = migrated
            prefs.save(self.prefs)
        prefs = M.apply_wake_default_v11(prefs, self.prefs, available, wake_model, rule=rule)
        ids = M.replace_hidden_wake_words(M.wake_word_ids_for_selections(prefs.active_wake_words, available), available)
        _, slots, loaded_default = M.load_startup_wake_models(prefs.active_wake_words, ids, available,
                                                              first_default_wake_word_id=wake_model,
                                                              second_default_wake_word_id="")
        layout = list(slots) if loaded_default else ids
        first, second = M.stored_slot_sensitivities(ids, layout, available, first_sensitivity=prefs.wake_word_1_sensitivity,
                                                    second_sensitivity=prefs.wake_word_2_sensitivity)
        if (first, second) != (prefs.wake_word_1_sensitivity, prefs.wake_word_2_sensitivity):
            prefs.wake_word_1_sensitivity, prefs.wake_word_2_sensitivity = first, second
            prefs.save(self.prefs)
        if loaded_default:
            prefs.active_wake_words = M.wake_word_selections_for_ids(list(slots), available)
            prefs.save(self.prefs)
        return list(slots), json.loads(self.prefs.read_text(encoding="utf-8"))

    def marker_says(self):
        return self.marker.read_text(encoding="ascii").split()

    def test_v11_the_shipped_rule_is_narrow(self):
        self.assertEqual(self.M.WAKE_DEFAULT_RULE, "narrow")
        self.assertEqual(self.M.WAKE_DEFAULT_RULES, ("narrow", "broad"))
        self.assertEqual(self.M._BUNDLED_ALEXA, self.available()[self.ALEXA].selection)
        with self.assertRaises(ValueError):
            self.M.wake_default_matches([], "wide")

    def test_v11_no_file_gets_okay_nabu(self):
        slots, saved = self.start()
        self.assertEqual(slots, [self.NABU])
        self.assertEqual(saved["active_wake_words"], [self.sel("okay_nabu")])
        self.assertEqual(saved["wake_word_1_sensitivity"], 0.85)
        self.assertEqual(self.marker_says(), ["narrow", "unchanged"])

    def test_v11_one_alexa_from_v1_moves_to_okay_nabu(self):
        """A v1.x file (["alexa"]): Migration591 makes it the bundled Alexa, and both rules move it."""
        for rule in ("narrow", "broad"):
            with self.subTest(rule=rule):
                self.marker.unlink(missing_ok=True)
                self.write(["alexa"])
                slots, saved = self.start(rule=rule)
                self.assertEqual(slots, [self.NABU])
                self.assertEqual(saved["active_wake_words"], [self.sel("okay_nabu")])
                self.assertEqual(self.marker_says(), [rule, "changed"])

    def test_v11_alexa_sensitivity_is_not_carried_over(self):
        """Alexa with a stored sensitivity: Okay Nabu starts at its own cutoff (0.85); the stop
        word's sensitivity and the rest of the file stay."""
        self.write([self.sel("alexa")], wake_word_1_sensitivity=0.6, wake_word_2_sensitivity=0.3,
                   stop_word_sensitivity=0.45)
        slots, saved = self.start()
        self.assertEqual(slots, [self.NABU])
        self.assertEqual(saved["wake_word_1_sensitivity"], 0.85)
        self.assertIsNone(saved["wake_word_2_sensitivity"])
        self.assertEqual((saved["stop_word_sensitivity"], saved["volume"]), (0.45, 0.4))

    def test_v11_lists_that_are_never_touched(self):
        """By both rules: no wake word (all slots empty), another word, a downloaded Alexa, and
        two words."""
        write_config(self.root / "downloaded" / "microwakeword", "test_word", "Test Word", 0.7)
        cases = {
            "off": ([None, None], []),
            "another word": ([self.sel("test_word", "downloaded")], ["Download - MWW - Test Word"]),
            "Okay Nabu": ([self.sel("okay_nabu")], [self.NABU]),
            "two words": ([self.sel("alexa"), self.sel("okay_nabu")], [self.ALEXA, self.NABU]),
        }
        untouched = 0
        for rule in ("narrow", "broad"):
            for name, (active, listening) in cases.items():
                with self.subTest(rule=rule, case=name):
                    self.marker.unlink(missing_ok=True)
                    self.write(active, wake_word_1_sensitivity=0.6)
                    slots, saved = self.start(rule=rule)
                    self.assertEqual(slots, listening)
                    self.assertEqual(saved["active_wake_words"], active)
                    if active[0] is not None:
                        self.assertEqual(saved["wake_word_1_sensitivity"], 0.6)
                    self.assertEqual(self.marker_says(), [rule, "unchanged"])
                    untouched += 1
        # A downloaded Alexa (Home Assistant sent one) is not the bundled one.
        write_config(self.root / "downloaded" / "microwakeword", "alexa", "Alexa", 0.9)
        self.marker.unlink()
        self.write([self.sel("alexa", "downloaded")])
        slots, saved = self.start(rule="broad")
        self.assertEqual(slots, ["Download - MWW - Alexa"])
        self.assertEqual(self.marker_says(), ["broad", "unchanged"])
        print(f"  RECORD wake default: {untouched + 1} untouched lists kept by both rules", flush=True)

    def test_v11_two_slots_whose_only_word_is_alexa(self):
        """narrow keeps them; broad moves them to the default."""
        for active in ([self.sel("alexa"), None], [None, self.sel("alexa")]):
            with self.subTest(active=[word is not None for word in active]):
                self.marker.unlink(missing_ok=True)
                self.write(active)
                slots, saved = self.start(rule="narrow")
                self.assertEqual(slots, [self.ALEXA])
                self.assertEqual(saved["active_wake_words"], active)
                self.assertEqual(self.marker_says(), ["narrow", "unchanged"])
                self.marker.unlink()
                slots, saved = self.start(rule="broad")
                self.assertEqual(slots, [self.NABU])
                self.assertEqual(saved["active_wake_words"], [self.sel("okay_nabu")])
                self.assertEqual(self.marker_says(), ["broad", "changed"])
        alexa = self.L.models.WakeWordSelection("internal", "mww", "alexa")
        self.assertTrue(self.M.wake_default_matches([alexa, alexa], "broad"))
        self.assertFalse(self.M.wake_default_matches([alexa, alexa], "narrow"))
        self.assertFalse(self.M.wake_default_matches([alexa, alexa, None], "broad"))

    def test_v11_the_marker_makes_it_once(self):
        """With the marker there, nothing is read or written: the file stays byte for byte, also
        when it says Alexa (chosen again in Home Assistant after the move)."""
        self.write(["alexa"])
        self.assertEqual(self.start()[0], [self.NABU])
        said = self.marker.read_bytes()
        self.write([self.sel("alexa")], wake_word_1_sensitivity=0.6)
        before = self.prefs.read_bytes()
        available = self.available()
        prefs = self.L.models.Preferences.from_dict(json.loads(before))
        self.assertIs(self.M.apply_wake_default_v11(prefs, self.prefs, available, "okay_nabu"), prefs)
        self.assertEqual(self.prefs.read_bytes(), before)
        self.assertEqual(self.start(), ([self.ALEXA], json.loads(before)))
        self.assertEqual(self.marker.read_bytes(), said)

    def test_v11_a_marker_that_is_a_link_is_not_written_through(self):
        target = self.tmp / "elsewhere"
        try:
            self.marker.symlink_to(target)
        except (OSError, NotImplementedError) as err:
            self.skipTest(f"no symbolic link here: {type(err).__name__}")
        self.write([self.sel("alexa")])
        self.assertEqual(self.start()[0], [self.ALEXA])
        self.assertFalse(target.exists())
        self.assertTrue(self.marker.is_symlink())

    def test_v11_wake_model_alexa_is_the_off_switch(self):
        """WAKE_MODEL=alexa in conf.d (--wake-model alexa): Alexa stays with its sensitivity, by both
        rules; the marker is written."""
        for rule in ("narrow", "broad"):
            with self.subTest(rule=rule):
                self.marker.unlink(missing_ok=True)
                self.write([self.sel("alexa")], wake_word_1_sensitivity=0.6)
                slots, saved = self.start(wake_model="alexa", rule=rule)
                self.assertEqual(slots, [self.ALEXA])
                self.assertEqual(saved["wake_word_1_sensitivity"], 0.6)
                self.assertEqual(self.marker_says(), [rule, "unchanged"])

    def test_v11_a_failed_save_leaves_no_marker(self):
        self.write([self.sel("alexa")])
        available = self.available()
        prefs = self.M.migrate_preferences(
            self.L.models.Preferences.from_dict(json.loads(self.prefs.read_text(encoding="utf-8"))), available)
        before = self.prefs.read_bytes()
        with mock.patch.object(self.L.models.Preferences, "save", side_effect=OSError("read-only")), \
                self.assertLogs("linux_voice_assistant.__main__", logging.WARNING):
            moved = self.M.apply_wake_default_v11(prefs, self.prefs, available, "okay_nabu")
        self.assertEqual(moved.active_wake_words, [])
        self.assertFalse(self.marker.exists(), "the marker was written though the move was not saved")
        self.assertEqual(self.prefs.read_bytes(), before)

    def test_v11_keep_off_and_the_move_never_meet(self):
        """Every list of up to two slots over no word, the bundled Alexa, Okay Nabu and a downloaded
        Alexa: no list is both kept off (non-empty, all empty slots) and moved, by either rule."""
        import itertools
        S = self.L.models.WakeWordSelection
        words = [None, S("internal", "mww", "alexa"), S("internal", "mww", "okay_nabu"), S("downloaded", "mww", "alexa")]
        lists = [list(c) for n in range(3) for c in itertools.product(words, repeat=n)]
        moved = {rule: sum(self.M.wake_default_matches(stored, rule) for stored in lists) for rule in ("narrow", "broad")}
        for rule in ("narrow", "broad"):
            for stored in lists:
                off = bool(stored) and all(word is None for word in stored)
                self.assertFalse(off and self.M.wake_default_matches(stored, rule))
        self.assertEqual((moved["narrow"], moved["broad"]), (1, 4))
        print(f"  RECORD wake default: {len(lists)} lists; narrow moves {moved['narrow']}, broad {moved['broad']}; "
              "none is also kept off", flush=True)

    def test_v11_main_order_init_script_and_reset(self):
        """By reading the code: main() makes the move after migrate_preferences and before the stored
        ids are read; the init script's default is okay_nabu and its preferences file is in
        /opt/persist, so the marker is /opt/persist/voice-wake-default-v11, which the settings reset
        erases with the preferences."""
        main = function_source(DEV / "lva-src" / "__main__.py", "main")
        calls = [ast.unparse(node.func) for node in ast.walk(main) if isinstance(node, ast.Call)]
        lines = {}
        for node in ast.walk(main):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                lines.setdefault(node.func.id, node.lineno)
        self.assertEqual(calls.count("apply_wake_default_v11"), 1)
        self.assertLess(lines["migrate_preferences"], lines["apply_wake_default_v11"])
        self.assertLess(lines["apply_wake_default_v11"], lines["wake_word_ids_for_selections"])
        self.assertLess(lines["apply_wake_default_v11"], lines["load_startup_wake_models"])
        initd = (DEV / "biscuit-voice-assistant.initd").read_text(encoding="utf-8")
        self.assertIn("\n: ${WAKE_MODEL:=okay_nabu}\n", initd)
        self.assertIn("--preferences-file /opt/persist/voice-assistant-prefs.json ", initd)
        self.assertEqual(self.M.WAKE_DEFAULT_MARKER_NAME, "voice-wake-default-v11")
        rows = [line.split(None, 2) for line in (DEV / "biscuit-reset.conf").read_text(encoding="utf-8").splitlines()
                if line.strip() and not line.startswith("#")]
        paths = [row[1] for row in rows]
        at = paths.index("voice-wake-default-v11")
        self.assertEqual(rows[at - 1][:2], ["settings", "voice-assistant-prefs.json"])
        self.assertEqual(rows[at][0], "settings")
        self.assertEqual(rows[at][2], rows[at - 1][2], "the page would list the marker as a line of its own")
        self.assertEqual(paths.count("voice-wake-default-v11"), 1)


class Timers417(Reported, unittest.TestCase):
    """v2.0.0's timer list (#417) on a fake clock: a ringing timer survives a
    restart, a timer Home Assistant lost still rings, a paused one is kept, Home
    Assistant's list (a get_timers answer) is merged, and a refused request logs
    one info line. Standard library only."""

    def setUp(self):
        self.L = lva_light()
        self.tmp = Path(tempfile.mkdtemp(dir=_TMP, prefix="lva-timers-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.clock = FakeClock()
        self.kind = self.L.timers.VoiceAssistantTimerEventType

    def state(self, sub="a", **overrides):
        state = make_state(self.L, self.tmp / sub, **overrides)
        state.timer_alarm = self.L.alarm.TimerAlarm(state, clock=self.clock)
        self.addCleanup(state.timer_alarm.stop_ringing)
        return state

    def event(self, kind, timer_id="t1", seconds_left=60, active=True):
        return self.L.timers.TimerEvent(getattr(self.kind, f"VOICE_ASSISTANT_TIMER_{kind}"), timer_id, "tea", 60,
                                        seconds_left, active)

    def restarted(self, state, sub):
        """The next start of LVA, as __main__ makes its state from the preferences file."""
        prefs = self.L.models.Preferences.from_dict(json.loads(state.preferences_path.read_text(encoding="utf-8")))
        return self.state(sub, preferences=prefs, timers=self.L.timers.TimerList.from_dicts(prefs.timers))

    def ringing_events(self, state):
        return state.peripheral_api.named(self.L.event.TIMER_RINGING)

    def test_t417_ringing_timer_survives_a_restart(self):
        state = self.state()
        state.timer_alarm.handle_event(self.event("STARTED"))
        self.clock.now += 61
        state.timer_alarm.tick()
        self.assertTrue(state.timer_alarm.ringing)
        self.assertIn("timer.flac", state.alarm_player.played)      # v2.2.1 (#693): the alarm has its own player
        again = self.restarted(state, "b")
        self.assertFalse(again.timer_alarm.ringing)
        self.clock.now += 5
        again.timer_alarm.restore()
        self.assertTrue(again.timer_alarm.ringing, "a timer that rang before the restart does not ring")
        self.assertEqual([e["id"] for e in self.ringing_events(again)], ["t1"])
        self.assertIn("timer.flac", again.alarm_player.played)

    def test_t417_timer_ha_lost_still_rings(self):
        state = self.state()
        state.timer_alarm.handle_event(self.event("STARTED", seconds_left=300))
        call_id = state.timer_sync.start_request()
        timers = state.timer_sync.handle_response(call_id, True, "", json.dumps({"timers": []}).encode(),
                                                  state.timer_alarm.now())
        self.assertEqual(timers, [])
        state.timer_alarm.merge(timers)
        self.assertIn("t1", state.timers.timers, "a timer Home Assistant does not report was dropped")
        self.clock.now += 301
        state.timer_alarm.tick()
        self.assertTrue(state.timer_alarm.ringing, "a timer Home Assistant lost does not ring")

    def test_t417_paused_timer_is_kept(self):
        state = self.state()
        state.timer_alarm.handle_event(self.event("UPDATED", seconds_left=40, active=False))
        call_id = state.timer_sync.start_request()
        state.timer_alarm.merge(state.timer_sync.handle_response(call_id, True, "", b"{}", state.timer_alarm.now()))
        self.clock.now += 24 * 3600
        state.timer_alarm.tick()
        again = self.restarted(state, "b")
        again.timer_alarm.tick()
        timer = again.timers.timers.get("t1")
        self.assertIsNotNone(timer, "the paused timer was dropped")
        self.assertEqual((timer.status.value, timer.paused_remaining), ("paused", 40.0))
        self.assertFalse(again.timer_alarm.ringing)

    def test_t417_merge_from_a_get_timers_answer(self):
        state = self.state()
        call_id = state.timer_sync.start_request()
        request = self.L.hat.get_timers_request(call_id)
        self.assertEqual((request.service, request.call_id), ("timer_list.get_timers", call_id))
        now = state.timer_alarm.now()
        answer = {"timer_list.voice": {"timers": [
            {"timer_id": "h1", "name": "pasta", "status": "active", "finishes_at": now + 600, "total_duration": "0:10:00"},
            {"timer_id": "h2", "name": "bread", "status": "paused", "paused_remaining": 120, "total_duration": 300},
            {"timer_id": "h3", "name": "old", "status": "finished", "ended_at": now - 50, "total_duration": 60}]}}
        timers = state.timer_sync.handle_response(call_id, True, "", json.dumps(answer).encode(), now)
        state.timer_alarm.merge(timers)
        self.assertEqual(sorted(state.timers.timers), ["h1", "h2"])
        self.assertEqual(state.timers.timers["h1"].total_seconds, 600)
        self.assertEqual(state.peripheral_api.refreshed, 1)
        stored = json.loads(state.preferences_path.read_text(encoding="utf-8"))["timers"]
        self.assertEqual(sorted(t["timer_id"] for t in stored), ["h1", "h2"])
        self.clock.now += 601
        state.timer_alarm.tick()
        self.assertTrue(state.timer_alarm.ringing)
        self.assertEqual([e["id"] for e in self.ringing_events(state)], ["h1"])
        # An answer to an older request is ignored.
        self.assertIsNone(state.timer_sync.handle_response(call_id, True, "", json.dumps(answer).encode(), now))

    def test_t417_refused_permission_logs_one_info_line(self):
        state = self.state()
        logger = logging.getLogger("linux_voice_assistant.timers")
        records = []
        handler = logging.Handler(logging.DEBUG)
        handler.emit = records.append
        logger.addHandler(handler)
        self.addCleanup(logger.removeHandler, handler)
        self.addCleanup(logger.setLevel, logger.level)
        logger.setLevel(logging.DEBUG)
        for _ in range(3):
            call_id = state.timer_sync.start_request()
            self.assertIsNone(state.timer_sync.handle_response(call_id, False, "Not allowed", b"", state.timer_alarm.now()))
        call_id = state.timer_sync.start_request()
        state.timer_sync.give_up(call_id)
        info = [r.getMessage() for r in records if r.levelno >= logging.INFO]
        self.assertEqual(len(info), 1, info)
        self.assertIn("Not allowed", info[0])
        self.assertIn("LVA keeps its own timer list", info[0])


class TimerLight(Reported, unittest.IsolatedAsyncioTestCase):
    """v1.1, the timer light: the peripheral API (lva-src/peripheral_api.py) follows idle and
    disconnected with timer_ticking while a timer counts down, as the ring clears on both and the
    end of a run hid a running timer until it rang; that timer is then the state a client that
    connects later is shown. Not while a timer rings, not for a paused timer, not with no timer or
    after the last one was cancelled, and never after another event. The timers are v2.2.1's on a
    fake clock, the client a recorder. Standard library only."""

    class Client:
        """A connected peripheral: what it was sent, in order."""

        def __init__(self):
            self.sent = []

        async def send(self, raw):
            self.sent.append(json.loads(raw))

    def setUp(self):
        self.L = lva_light()
        self.tmp = Path(tempfile.mkdtemp(dir=_TMP, prefix="lva-timer-light-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.clock = FakeClock()
        self.kind = self.L.timers.VoiceAssistantTimerEventType
        self.server_state = make_state(self.L, self.tmp)
        self.server_state.timer_alarm = self.L.alarm.TimerAlarm(self.server_state, clock=self.clock)
        self.addCleanup(self.server_state.timer_alarm.stop_ringing)
        self.api = sys.modules["linux_voice_assistant.peripheral_api"].PeripheralAPIServer()
        self.api.set_state(self.server_state)
        self.client = self.Client()
        self.api._clients.add(self.client)

    def timer(self, kind, timer_id="t1", seconds_left=300, active=True):
        """A timer event of Home Assistant, as the satellite hands it to the alarm."""
        self.server_state.timer_alarm.handle_event(self.L.timers.TimerEvent(
            getattr(self.kind, f"VOICE_ASSISTANT_TIMER_{kind}"), timer_id, "tea", 300, seconds_left, active))

    def sent(self):
        return [(m["event"], m.get("data")) for m in self.client.sent]

    def ticking(self, timer_id, seconds_left):
        return ("timer_ticking", {"id": timer_id, "name": "tea", "total_seconds": 300, "seconds_left": seconds_left})

    async def test_idle_with_a_running_timer_is_followed_by_timer_ticking(self):
        self.timer("STARTED")
        self.clock.now += 100
        await self.api.emit_event(self.L.event.IDLE)
        self.assertEqual(self.sent(), [("idle", None), self.ticking("t1", 200)])
        self.assertEqual(self.api._current_state, self.L.event.TIMER_TICKING)
        self.assertEqual(self.api._current_state_data["seconds_left"], 200)

    async def test_disconnected_with_a_running_timer_is_followed_by_timer_ticking(self):
        self.timer("STARTED")
        await self.api.emit_event(self.L.event.DISCONNECTED)
        self.assertEqual(self.sent(), [("disconnected", None), self.ticking("t1", 300)])

    async def test_the_timer_that_ends_first_is_shown(self):
        self.timer("STARTED", "t1", seconds_left=600)
        self.timer("STARTED", "t2", seconds_left=120)
        await self.api.emit_event(self.L.event.IDLE)
        self.assertEqual(self.sent()[1], self.ticking("t2", 120))

    async def test_with_no_client_it_is_the_state_shown_later(self):
        self.api._clients.clear()
        self.timer("STARTED")
        await self.api.emit_event(self.L.event.IDLE)
        self.assertEqual(self.client.sent, [])
        self.assertEqual((self.api._current_state, self.api._current_state_data["id"]),
                         (self.L.event.TIMER_TICKING, "t1"))

    async def test_no_timer_idle_alone(self):
        await self.api.emit_event(self.L.event.IDLE)
        self.assertEqual(self.sent(), [("idle", None)])
        self.assertEqual(self.api._current_state, self.L.event.IDLE)

    async def test_ringing_timer_idle_alone(self):
        self.timer("STARTED", seconds_left=60)
        self.clock.now += 61
        self.server_state.timer_alarm.tick()
        self.assertTrue(self.server_state.timer_alarm.ringing)
        await self.api.emit_event(self.L.event.IDLE)
        self.assertEqual(self.sent(), [("idle", None)])

    async def test_a_second_timer_shows_again_once_the_first_stopped_ringing(self):
        self.timer("STARTED", "t1", seconds_left=60)
        self.timer("STARTED", "t2", seconds_left=600)
        self.clock.now += 61
        self.server_state.timer_alarm.tick()
        self.server_state.timer_alarm.stop_ringing()
        await self.api.emit_event(self.L.event.IDLE)
        self.assertEqual(self.sent(), [("idle", None), self.ticking("t2", 539)])

    async def test_paused_timer_idle_alone(self):
        self.timer("UPDATED", seconds_left=40, active=False)
        self.assertEqual(self.server_state.timers.timers["t1"].status.value, "paused")
        await self.api.emit_event(self.L.event.IDLE)
        self.assertEqual(self.sent(), [("idle", None)])

    async def test_cancelled_timer_idle_alone_and_the_other_one_stays(self):
        self.timer("STARTED", "t1")
        self.timer("CANCELLED", "t1", seconds_left=0)
        await self.api.emit_event(self.L.event.IDLE)
        self.assertEqual(self.sent(), [("idle", None)])
        self.client.sent.clear()
        self.timer("STARTED", "t1")
        self.timer("STARTED", "t2", seconds_left=120)
        self.timer("CANCELLED", "t2", seconds_left=0)
        await self.api.emit_event(self.L.event.IDLE)
        self.assertEqual(self.sent(), [("idle", None), self.ticking("t1", 300)])

    async def test_other_events_are_not_followed(self):
        self.timer("STARTED")
        for event in (self.L.event.WAKE_WORD_DETECTED, self.L.event.TTS_FINISHED, self.L.event.PIPELINE_ERROR,
                      self.L.event.MUTED, self.L.event.TIMER_UPDATED):
            await self.api.emit_event(event)
        self.assertNotIn("timer_ticking", [event for event, _ in self.sent()])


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
        satellite.pipeline.wakeup(types.SimpleNamespace(wake_word="alexa", id="alexa"))
        self.assertTrue(await until(lambda: self.ha_starts == ["alexa"]), "HA was not asked to start a run")
        await asyncio.sleep(0.05)
        satellite.pipeline.handle_audio(b"\x01\x00" * 160)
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
        # As on the Echo, where __main__ loads the wake word (--wake-model) and it is active (the button
        # starts a run also with none: test_button_starts_a_run_without_a_wake_word).
        self.state.wake_words, self.state.active_wake_words = {word.id: word}, {word.id}

        async def started(count):
            self.assertTrue(await until(lambda: len(self.ha_starts) == count),
                            f"HA was not asked to start a run: {_START_PATHS[count - 1]}")

        async def run(*events):
            for event, data in ((kind.VOICE_ASSISTANT_RUN_START, {}), *events):
                ha.send_voice_assistant_event(event, data)

        async def ended():
            ha.send_voice_assistant_event(kind.VOICE_ASSISTANT_RUN_END, {})
            self.assertTrue(await until(lambda: not satellite.pipeline._pipeline_active), "the run did not end")

        self.state.listen_during_wake_sound = True
        satellite.pipeline.wakeup(word)
        await started(1)
        await run()
        await ended()
        self.state.listen_during_wake_sound = False
        satellite.pipeline.wakeup(word)
        await started(2)
        tts = "http://192.0.2.8/reply.flac"
        await run((kind.VOICE_ASSISTANT_INTENT_END, {"continue_conversation": "1"}),
                  (kind.VOICE_ASSISTANT_TTS_END, {"url": tts}))
        ha.send_voice_assistant_event(kind.VOICE_ASSISTANT_RUN_END, {})
        await started(3)
        await run()
        await ended()
        await self.press_button()
        await started(4)
        self.assertIn(self.state.start_listening_sound, self.state.tts_player.played, "no start-listening sound")
        await run()
        await ended()
        self.assertEqual(len(sent), 4, sent)
        return sent

    async def press_button(self):
        """The action button's single press as the Echo sends it: biscuit-va-leds.py
        maps it to the peripheral API command start_listening (BUTTON_ACTIONS),
        which the real command handler gives to satellite.start_listening()."""
        api = sys.modules["linux_voice_assistant.peripheral_api"].PeripheralAPIServer()
        api.set_state(self.state)
        await api._dispatch_command(json.dumps({"command": "start_listening"}))

    async def test_every_start_sends_audio_settings(self):
        """HA 2026.12 applies the start request's audio settings to the command
        audio; with none, aioesphomeapi reads volume_multiplier 0.0 and speech to
        text hears silence. Every start asks for no processing and volume 1.0,
        on the wire and as HA's client reads it."""
        from aioesphomeapi.model import VoiceAssistantAudioSettings
        ha = await self.ha()
        sent = await self.every_start(ha)
        self.assertEqual(self.ha_starts, ["alexa", "alexa", "alexa", None])     # the client turns "" into None
        wanted = VoiceAssistantAudioSettings(noise_suppression_level=0, auto_gain=0, volume_multiplier=1.0)
        self.assertEqual([m.wake_word_phrase for m in sent], ["alexa", "alexa", "alexa", ""])
        for path, request, seen in zip(_START_PATHS, sent, self.ha_start_settings, strict=True):
            self.assertTrue(request.start, path)
            self.assertTrue(request.HasField("audio_settings"), f"{path}: no audio settings")
            settings = request.audio_settings
            self.assertEqual((settings.noise_suppression_level, settings.auto_gain, settings.volume_multiplier),
                             (0, 0, 1.0), path)
            self.assertEqual(seen, wanted, f"{path}: HA's client read {seen}")

    async def test_button_starts_a_run_without_a_wake_word(self):
        """R12 (owner decision): the action button starts a run also while no wake word is
        active, as on v1.0.1 (v2.0.0's #591 ignores the press then): with both wake word
        selects at "No wake word" a press plays the start sound and asks Home Assistant to
        start a run, with no wake word phrase."""
        kind = self.L.esphome.VoiceAssistantEventType
        ha = await self.ha()
        satellite = self.holder()
        self.state.wake_words, self.state.active_wake_words = {}, set()
        await self.press_button()
        self.assertTrue(await until(lambda: self.ha_starts == [None]),
                        "the button started no run with no wake word active")
        self.assertIn(self.state.start_listening_sound, self.state.tts_player.played, "no start-listening sound")
        self.assertTrue(satellite.pipeline.active)
        ha.send_voice_assistant_event(kind.VOICE_ASSISTANT_RUN_START, {})
        ha.send_voice_assistant_event(kind.VOICE_ASSISTANT_RUN_END, {})
        self.assertTrue(await until(lambda: not satellite.pipeline.active), "the run did not end")
        print("  RECORD the button with no wake word active: a run starts, start sound plays (R12, as v1.0.1)",
              flush=True)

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
        """An event type this library does not know (200; aioesphomeapi 46.33.0
        knows 0-13 and 98-100, 13 being WAKE_WORD_REJECTED and 99
        TTS_STREAM_END) is dropped with a debug line. The connection stays open
        and the next event still counts."""
        kind = self.L.esphome.VoiceAssistantEventType
        unknown = 200
        self.assertIsNone(kind.convert(unknown), f"this library knows type {unknown}: use a type it does not know")
        self.assertNotIn(unknown, {int(k) for k in kind}, f"this library knows type {unknown}")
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
        ha.send_voice_assistant_event(unknown, {})
        ha.send_voice_assistant_event(kind.VOICE_ASSISTANT_STT_END, {"text": "after the unknown event"})
        self.assertTrue(await until(lambda: self.state.peripheral_api.named(self.L.event.STT_TEXT)),
                        "the event after the unknown one was not handled")
        self.assertIn(f"Ignoring voice event of unknown type {unknown}", lines)
        self.assertIn(satellite, self.state.connections, "the Echo closed Home Assistant's connection")
        self.assertIs(self.holder(), satellite, "Home Assistant lost the role")
        self.assertEqual((await asyncio.wait_for(ha.device_info(), 5)).name, "biscuit-test")
        self.assertEqual([c.get("message") for c in loop_errors], [])

    async def test_unknown_timer_event_and_media_command_dropped(self):
        """A timer event type or a media player command this library does not
        know (a newer Home Assistant's) is dropped with a debug line, as an
        unknown voice event type is. The connection stays open, and the next
        timer event (into v2.0.0's timer list, state.timers) and media command
        still count."""
        esphome = self.L.esphome
        timer = esphome.VoiceAssistantTimerEventType
        self.assertIsNone(timer.convert(9), "this library knows timer event type 9")
        self.assertIsNone(esphome.MediaPlayerCommand.convert(99), "this library knows media command 99")
        lines = []
        handler = logging.Handler(logging.DEBUG)
        handler.emit = lambda record: lines.append(record.getMessage())
        root = logging.getLogger()      # the media player logs under its own name
        self.addCleanup(root.setLevel, root.level)
        self.addCleanup(root.removeHandler, handler)
        root.setLevel(logging.DEBUG)
        root.addHandler(handler)
        loop_errors = []
        asyncio.get_running_loop().set_exception_handler(lambda loop, context: loop_errors.append(context))
        ha = await self.ha()
        satellite = self.holder()
        entities, _ = await ha.list_entities_services()
        media = next(e for e in entities if e.object_id == "linux_voice_assistant_media_player")
        ha.send_voice_assistant_timer_event(9, "t-unknown", "tea", 60, 60, True)
        ha.media_player_command(media.key, command=99)
        ha.send_voice_assistant_timer_event(timer.VOICE_ASSISTANT_TIMER_STARTED, "t-known", "eggs", 300, 300, True)
        ha.media_player_command(media.key, volume=0.25)
        self.assertTrue(await until(lambda: abs(self.state.media_player_entity.volume - 0.25) < 1e-6),
                        "the media command after the unknown one was not obeyed")
        self.assertIn("t-known", self.state.timers.timers, "the timer event after the unknown one was not handled")
        self.assertNotIn("t-unknown", self.state.timers.timers)
        self.assertIn("Ignoring timer event of unknown type 9", lines)
        self.assertIn("Ignoring media player command of unknown value 99", lines)
        self.assertIn(satellite, self.state.connections, "the Echo closed Home Assistant's connection")
        self.assertIs(self.holder(), satellite, "Home Assistant lost the role")
        self.assertEqual((await asyncio.wait_for(ha.device_info(), 5)).name, "biscuit-test")
        self.assertEqual([c.get("message") for c in loop_errors], [])

    async def test_t417_timer_outlives_home_assistant(self):
        """#417: a timer Home Assistant started rings at its end after Home
        Assistant's connection is gone and again after it reconnects (ruling R4:
        the port's own ring code is gone, upstream's TimerAlarm rings)."""
        timer = self.L.esphome.VoiceAssistantTimerEventType
        clock = FakeClock()
        self.state.timer_alarm = self.L.models.TimerAlarm(self.state, clock=clock)
        self.addCleanup(self.state.timer_alarm.stop_ringing)
        ha = await self.ha()
        ha.send_voice_assistant_timer_event(timer.VOICE_ASSISTANT_TIMER_STARTED, "t1", "tea", 60, 60, True)
        self.assertTrue(await until(lambda: "t1" in self.state.timers.timers))
        await ha.disconnect()
        self.clients.remove(ha)
        self.assertTrue(await until(lambda: not self.state.connections))
        clock.now += 61
        self.state.timer_alarm.tick()
        self.assertTrue(self.state.timer_alarm.ringing, "the timer did not ring without Home Assistant")
        self.state.timer_alarm.stop_ringing()
        ha = await self.ha()
        ha.send_voice_assistant_timer_event(timer.VOICE_ASSISTANT_TIMER_STARTED, "t2", "eggs", 30, 30, True)
        self.assertTrue(await until(lambda: "t2" in self.state.timers.timers))
        clock.now += 31
        self.state.timer_alarm.tick()
        self.assertTrue(self.state.timer_alarm.ringing, "a timer did not ring after Home Assistant reconnected")
        self.assertTrue(self.holder().timer_ringing)
        ringing = self.state.peripheral_api.named(self.L.event.TIMER_RINGING)
        print(f"  ring events: {ringing}", flush=True)
        self.assertEqual([e["id"] for e in ringing], ["t1", "t2"])

    async def test_o1_ringing_timer_shows_again_after_home_assistant_drops(self):
        """O1 (coordinator ruling; v1.0.1 did the same, C4): a timer that rings when
        Home Assistant drops keeps showing on the light ring while it sounds. The ring
        clears on DISCONNECTED, so TIMER_RINGING is emitted again right after it; a
        later stop of the alarm sends IDLE as before. Without a ringing timer a
        disconnect emits nothing more."""
        timer = self.L.esphome.VoiceAssistantTimerEventType
        event = self.L.event
        clock = FakeClock()
        self.state.timer_alarm = self.L.models.TimerAlarm(self.state, clock=clock)
        self.addCleanup(self.state.timer_alarm.stop_ringing)
        api = self.state.peripheral_api
        ha = await self.ha()
        ha.send_voice_assistant_timer_event(timer.VOICE_ASSISTANT_TIMER_STARTED, "t1", "tea", 60, 60, True)
        self.assertTrue(await until(lambda: "t1" in self.state.timers.timers))
        clock.now += 61
        self.state.timer_alarm.tick()
        self.assertTrue(self.state.timer_alarm.ringing)
        api.events.clear()
        await ha.disconnect()
        self.clients.remove(ha)
        self.assertTrue(await until(lambda: not self.state.connections))
        kinds = [e for e, _ in api.events]
        print(f"  events after the drop: {kinds}", flush=True)
        self.assertIn(event.DISCONNECTED, kinds)
        after = [(e, d) for e, d in api.events[kinds.index(event.DISCONNECTED) + 1:]]
        self.assertEqual([e for e, _ in after], [event.TIMER_RINGING], "the ring is dark while the alarm sounds")
        self.assertEqual(after[0][1]["id"], "t1")
        self.assertTrue(self.state.timer_alarm.ringing)
        api.events.clear()
        self.state.timer_alarm.stop_ringing()
        self.assertEqual([e for e, _ in api.events], [event.IDLE], "a stop of the alarm does not clear the ring")
        # No ringing timer: a disconnect shows nothing more.
        ha = await self.ha()
        api.events.clear()
        await ha.disconnect()
        self.clients.remove(ha)
        self.assertTrue(await until(lambda: not self.state.connections))
        self.assertEqual([e for e, _ in api.events], [event.DISCONNECTED])

    async def test_o2_button_with_no_wake_word_and_a_ringing_timer_is_case_a(self):
        """O2 / R12: no wake word active, no run, a timer ringing: the press stops the timer
        without idle and starts a run, exactly as case A with a wake word active."""
        satellite, player = await self.ring_with_wake_word(wake_word=False)
        await self.press_button()
        self.assertTrue(await until(lambda: self.ha_starts == [None]), "the press started no run")
        self.assertFalse(self.state.timer_alarm.ringing, "the button did not stop the ringing timer")
        self.assertEqual(player.calls, [("duck", "conversation"), ("unduck", "timer")])
        self.assertEqual(player.empty_moments, 0, "the owner set was empty between the two")
        self.assertIn(self.state.start_listening_sound, self.state.tts_player.played)
        self.assertTrue(satellite.pipeline.active)
        self.assertNotIn(self.L.event.IDLE, [e for e, _ in self.state.peripheral_api.events])

    async def test_o2_no_wake_word_press_during_a_run_leaves_the_ringing_timer(self):
        """R12, no wake word, a run active, a timer ringing: as case B, the press changes nothing."""
        satellite, player = await self.ring_with_wake_word(wake_word=False)
        satellite.pipeline._pipeline_active = True
        await self.press_button()
        await asyncio.sleep(0.2)
        self.assertTrue(self.state.timer_alarm.ringing, "the press stopped the timer during a run")
        self.assertEqual(self.state.peripheral_api.events, [])
        self.assertEqual(self.ha_starts, [])
        self.assertNotIn(self.state.start_listening_sound, self.state.tts_player.played)
        self.assertEqual(player.calls, [])
        self.assertTrue(satellite.pipeline.active)

    async def test_o2_muted_press_does_nothing_with_no_wake_word(self):
        """R12, muted (no wake word, a timer ringing): the press changes nothing, as case C."""
        satellite, player = await self.ring_with_wake_word(wake_word=False)
        self.state.muted = True
        await self.press_button()
        await asyncio.sleep(0.2)
        self.assertTrue(self.state.timer_alarm.ringing, "a muted press stopped the timer")
        self.assertEqual(self.state.peripheral_api.events, [])
        self.assertEqual(self.ha_starts, [])
        self.assertNotIn(self.state.start_listening_sound, self.state.tts_player.played)
        self.assertEqual(player.calls, [])
        self.assertFalse(satellite.pipeline.active)

    async def ring_with_wake_word(self, wake_word=True):
        """A timer rings, with a wake word active unless wake_word is False; the music player
        records duck/unduck in order."""
        timer = self.L.esphome.VoiceAssistantTimerEventType
        clock = FakeClock()
        player = DuckOrderPlayer()
        self.state.music_player = player
        self.state.timer_alarm = self.L.models.TimerAlarm(self.state, clock=clock)
        self.addCleanup(self.state.timer_alarm.stop_ringing)
        ha = await self.ha()
        satellite = self.holder()
        word = types.SimpleNamespace(wake_word="alexa", id="alexa")
        if wake_word:
            self.state.wake_words, self.state.active_wake_words = {word.id: word}, {word.id}
        else:
            self.state.wake_words, self.state.active_wake_words = {}, set()
        ha.send_voice_assistant_timer_event(timer.VOICE_ASSISTANT_TIMER_STARTED, "t1", "tea", 60, 60, True)
        self.assertTrue(await until(lambda: "t1" in self.state.timers.timers))
        clock.now += 61
        self.state.timer_alarm.tick()
        self.assertTrue(self.state.timer_alarm.ringing)
        self.assertEqual(player.owners, {"timer"})
        self.state.muted = False
        self.state.peripheral_api.events.clear()
        player.calls.clear()
        player.empty_moments = 0
        self.state.tts_player.played.clear()
        return satellite, player

    async def test_o2_b_wake_word_press_during_a_run_leaves_the_ringing_timer(self):
        """O2, wake word active, a run active, a timer ringing: the press changes nothing
        (as at 51d54f9; upstream's rule: the stop comes after the pipeline-active return)."""
        satellite, player = await self.ring_with_wake_word()
        satellite.pipeline._pipeline_active = True
        await self.press_button()
        await asyncio.sleep(0.2)
        self.assertTrue(self.state.timer_alarm.ringing, "the press stopped the timer during a run")
        self.assertEqual(self.state.peripheral_api.events, [])
        self.assertEqual(self.ha_starts, [])
        self.assertNotIn(self.state.start_listening_sound, self.state.tts_player.played)
        self.assertEqual(player.calls, [])
        self.assertTrue(satellite.pipeline.active)

    async def test_o2_a_wake_word_press_ducks_for_the_run_before_the_timer_unducks(self):
        """O2, wake word active, no run, a timer ringing: the press starts a run and
        stops the timer, and duck(conversation) comes before the timer's unduck, so the
        owner set is never empty (the music is not at full volume in between)."""
        satellite, player = await self.ring_with_wake_word()
        await self.press_button()
        self.assertTrue(await until(lambda: self.ha_starts == [None]), "the press started no run")
        self.assertFalse(self.state.timer_alarm.ringing)
        self.assertEqual(player.calls, [("duck", "conversation"), ("unduck", "timer")])
        self.assertEqual(player.empty_moments, 0, "the owner set was empty between the two")
        self.assertEqual(player.owners, {"conversation"})
        self.assertIn(self.state.start_listening_sound, self.state.tts_player.played)
        self.assertNotIn(self.L.event.IDLE, [e for e, _ in self.state.peripheral_api.events])

    async def test_r2_qualification_reads_timer_ringing(self):
        """Ruling R2: the qualification snapshot's timer_ringing is v2.0.0's
        (satellite.timer_ringing, the TimerAlarm), not v1.x's _timer_finished."""
        q = sys.modules["linux_voice_assistant.qualification_v1"]
        timer = self.L.esphome.VoiceAssistantTimerEventType
        clock = FakeClock()
        self.state.timer_alarm = self.L.models.TimerAlarm(self.state, clock=clock)
        self.addCleanup(self.state.timer_alarm.stop_ringing)
        await self.ha()
        self.assertIs(q.snapshot(self.state)["timer_ringing"], False)
        self.state.timer_alarm.handle_event(
            self.L.sat.TimerEvent(timer.VOICE_ASSISTANT_TIMER_STARTED, "t1", "tea", 60, 60, True))
        clock.now += 61
        self.state.timer_alarm.tick()
        self.assertTrue(self.state.timer_alarm.ringing)
        self.assertIs(q.snapshot(self.state)["timer_ringing"], True)
        self.state.timer_alarm.stop_ringing()
        self.assertIs(q.snapshot(self.state)["timer_ringing"], False)

    async def test_r6_data2_is_the_command_audio_and_multichannel_is_advertised(self):
        """Ruling R6: under the processed-mic profile data2 carries the same bytes as
        data (process_audio passes the unprocessed block, which is the processed one
        there), and the satellite advertises MULTI_CHANNEL_AUDIO, which Home
        Assistant 2026.12 reads data2 for."""
        from aioesphomeapi.model import VoiceAssistantFeature
        ha = await self.ha()
        info = await ha.device_info()
        self.assertTrue(info.voice_assistant_feature_flags & VoiceAssistantFeature.MULTI_CHANNEL_AUDIO,
                        "MULTI_CHANNEL_AUDIO is not advertised")
        satellite = self.holder()
        satellite.pipeline.wakeup(types.SimpleNamespace(wake_word="alexa", id="alexa"))
        self.assertTrue(await until(lambda: self.ha_starts == ["alexa"]))
        await asyncio.sleep(0.05)
        block = bytes(range(256)) * 2
        satellite.pipeline.handle_audio(block, block)
        self.assertTrue(await until(lambda: len(self.ha_audio) == 1), "HA got no audio")
        self.assertEqual(self.ha_audio[0], block)
        self.assertEqual(self.ha_audio2[0], block, "data2 is not the command audio")

    async def test_r8_media_announcement_ducks_at_the_users_level(self):
        """Ruling R8: a media-player announcement ducks the music at
        ServerState.duck_factor(), the user's level from the peripheral, as the
        satellite ducks, and not at all when ducking is off."""
        music = RecordingPlayer(playing=True)
        self.state.music_player = music
        self.state.peripheral_number_values["duck_level"] = 20
        ha = await self.ha()
        entities, _ = await ha.list_entities_services()
        media = next(e for e in entities if e.object_id == "linux_voice_assistant_media_player")
        ha.media_player_command(media.key, media_url="http://192.0.2.8/door.flac", announcement=True)
        self.assertTrue(await until(lambda: music.ducks), "the music was not ducked for the announcement")
        self.assertEqual(music.ducks, [{"owner": "media_announcement", "factor": 0.2}])
        self.assertTrue(await until(lambda: music.unducks), "the music was not restored")
        music.ducks.clear()
        self.state.peripheral_switch_values["duck_enabled"] = False
        ha.media_player_command(media.key, media_url="http://192.0.2.8/door2.flac", announcement=True)
        self.assertTrue(await until(lambda: "http://192.0.2.8/door2.flac" in self.state.tts_player.played))
        await asyncio.sleep(0.1)
        self.assertEqual(music.ducks, [], "the music was ducked with ducking off")

    async def test_muted_preference_is_neither_read_nor_written(self):
        """A preferences file with "muted": 1 (v2.0.0 would start muted from it): the
        Echo is unmuted in software, and muting and unmuting from Home Assistant
        leaves the file's value as it was; the hardware mute is the truth."""
        self.state.preferences_path.write_text(json.dumps({"muted": 1, "volume": 0.5}), encoding="utf-8")
        self.state.preferences = self.L.models.Preferences.from_dict(
            json.loads(self.state.preferences_path.read_text(encoding="utf-8")))
        ha = await self.ha()
        self.assertFalse(self.state.muted)
        mute = self.state.mute_switch_entity
        ha.switch_command(mute.key, True)
        self.assertTrue(await until(lambda: self.state.muted))
        ha.switch_command(mute.key, False)
        self.assertTrue(await until(lambda: not self.state.muted), "Home Assistant could not unmute (remote unmute)")
        self.state.save_preferences()
        self.assertEqual(json.loads(self.state.preferences_path.read_text(encoding="utf-8"))["muted"], 1)
        self.assertEqual(self.state.preferences.muted, 1)


class HoldingPlayer(FakePlayer):
    """A reply player that plays until told to finish: is_playing stays True and the
    done callback waits for finish(). Setting is_playing to False by hand is a player
    that stopped without calling back."""

    def __init__(self):
        super().__init__()
        self.callbacks = []

    def play(self, url, done_callback=None, **kwargs):
        self.played.append(url)
        self.is_playing = True
        if done_callback is not None:
            self.callbacks.append(done_callback)

    def finish(self):
        self.is_playing = False
        callbacks, self.callbacks = self.callbacks, []
        for callback in callbacks:
            callback()


class StepWhenAsked(FakePlayer):
    """A reply player that is not playing. The first time it is asked whether it plays, step()
    runs first: a step of the run on another thread, landing while the run watchdog's check
    runs, after it read the deadline."""

    def __init__(self, step):
        self.step = step
        self.asked = 0
        super().__init__()

    @property
    def is_playing(self):
        self.asked += 1
        step, self.step = self.step, None
        if step is not None:
            step()
        return False

    @is_playing.setter
    def is_playing(self, value):
        pass


class RunWatchdog(ServerCase):
    """CS3, the run watchdog: a run that nothing moves on for run_stall_seconds
    (--run-stall-seconds) is ended by a check on the event loop. Home Assistant is
    told to stop the run, the music is unducked, the ring goes idle and the next wake
    word starts a run. A run that moves on, a reply still playing and a ringing timer
    are left alone; 0 turns the check off; the check stops with the connection. Here
    the check runs every 20 ms (RUN_WATCHDOG_INTERVAL_S) on a clock moved by hand."""

    # v2.2.1 (#730): the deadline lives in the pipelines, the loop timer in the satellite.
    _WATCHDOG_SAT = ("_arm_run_watchdog", "_run_watchdog_tick", "_check_run_stall")
    _WATCHDOG_PIPE = ("_run_stall_seconds", "_touch_run", "_end_run_watchdog", "check_run_stall")

    async def asyncSetUp(self):
        await super().asyncSetUp()
        sat = self.L.sat
        standard = sys.modules["linux_voice_assistant.pipeline.standard"]
        self.clock = FakeClock(1000.0)
        for module, name, value in ((sat, "RUN_WATCHDOG_INTERVAL_S", 0.02), (standard, "_run_clock", self.clock)):
            patcher = mock.patch.object(module, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.state.run_stall_seconds = 120.0
        self.word = types.SimpleNamespace(wake_word="alexa", id="alexa")
        self.state.wake_words, self.state.active_wake_words = {self.word.id: self.word}, {self.word.id}
        self.player = DuckOrderPlayer()
        self.state.music_player = self.player
        self.kind = self.L.esphome.VoiceAssistantEventType

    async def start_run(self, ha, count=1):
        """A wake word and Home Assistant's first events of the run; returns the satellite."""
        satellite = self.holder()
        satellite.pipeline.wakeup(self.word)
        self.assertTrue(await until(lambda: len(self.ha_starts) == count), "HA was not asked to start a run")
        ha.send_voice_assistant_event(self.kind.VOICE_ASSISTANT_RUN_START, {})
        ha.send_voice_assistant_event(self.kind.VOICE_ASSISTANT_STT_VAD_START, {})
        await asyncio.wait_for(ha.device_info(), 5)        # the events have been handled
        self.assertTrue(satellite.pipeline.active)
        return satellite

    async def checks(self):
        """Long enough for several checks of the watchdog."""
        await asyncio.sleep(0.15)

    def stop_requests(self, satellite):
        """Records the VoiceAssistantRequest(start=False) the satellite sends."""
        sent = []
        real = satellite.send_messages

        def spy(msgs):
            msgs = list(msgs)
            sent.extend(m for m in msgs if isinstance(m, self.L.pb.VoiceAssistantRequest) and not m.start)
            real(msgs)

        satellite.send_messages = spy
        self.addCleanup(vars(satellite).pop, "send_messages", None)
        return sent

    async def test_cs3_a_stalled_run_is_ended_on_the_loop(self):
        ha = await self.ha()
        satellite = await self.start_run(ha)
        stops = self.stop_requests(satellite)
        # v2.2.1 (#693): the stop word is wanted by whoever requested it (a reply, an announcement, a ringing timer), not
        # by an id in active_wake_words; the run's request (owner "speech") is released when the run is ended.
        self.state.stop_word_requests.request("speech", lambda: None)
        threads = {thread.ident for thread in threading.enumerate()}
        self.clock.now += 119
        await self.checks()
        self.assertTrue(satellite.pipeline.active, "the run was ended before run_stall_seconds")
        self.assertEqual(stops, [])
        self.state.peripheral_api.events.clear()
        with self.assertLogs("linux_voice_assistant.pipeline.standard", logging.WARNING) as logs:
            self.clock.now += 2
            self.assertTrue(await until(lambda: not satellite.pipeline.active), "the stalled run was not ended")
            await self.checks()
        stalled = [r for r in logs.records if "stalled" in r.getMessage()]
        self.assertEqual(len(stalled), 1, "one warning for the stalled run")
        self.assertEqual(len(stops), 1, "Home Assistant was not asked once to stop the run")
        self.assertTrue(await until(lambda: True in self.ha_stops), "Home Assistant's client saw no stop")
        self.assertEqual([e for e, _ in self.state.peripheral_api.events], [self.L.event.IDLE])
        self.assertEqual(self.player.owners, set(), "the music stays ducked")
        self.assertEqual(self.player.calls[-1], ("unduck", "conversation"))
        self.assertFalse(self.state.stop_word_requests.active, "the stalled run kept its stop word request")
        self.assertIsNone(satellite.pipeline._run_deadline)
        self.assertEqual({thread.ident for thread in threading.enumerate()}, threads, "a thread was started")
        await self.start_run(ha, count=2)
        print("  RECORD a run with no step for 121 s of 120 is ended on the loop: one stop request, idle, unducked; "
              "the next wake word starts a run", flush=True)

    async def test_cs3_a_run_that_moves_on_or_ended_is_left_alone(self):
        """A step moves the deadline on; a run that ended leaves no deadline behind; a new run
        started just before the old deadline is its own run."""
        ha = await self.ha()
        satellite = await self.start_run(ha)
        stops = self.stop_requests(satellite)
        self.clock.now += 100
        ha.send_voice_assistant_event(self.kind.VOICE_ASSISTANT_INTENT_START, {})
        await asyncio.wait_for(ha.device_info(), 5)
        self.clock.now += 50          # 150 s after the start, 50 s after the last step
        await self.checks()
        self.assertTrue(satellite.pipeline.active, "a run that moved on was ended")
        self.clock.now += 69          # 1 s before the deadline: the run ends, the next starts at once
        ha.send_voice_assistant_event(self.kind.VOICE_ASSISTANT_RUN_END, {})
        self.assertTrue(await until(lambda: not satellite.pipeline.active), "RUN_END did not end the run")
        self.assertIsNone(satellite.pipeline._run_deadline, "an ended run left its deadline")
        await self.start_run(ha, count=2)
        self.clock.now += 2           # past the first run's deadline
        await self.checks()
        self.assertTrue(satellite.pipeline.active, "the old run's deadline ended the new run")
        # A deadline that outlived its run (no run is active) is dropped; nothing is sent.
        ha.send_voice_assistant_event(self.kind.VOICE_ASSISTANT_RUN_END, {})
        self.assertTrue(await until(lambda: not satellite.pipeline.active))
        satellite.pipeline._run_deadline = self.clock.now - 1
        await self.checks()
        self.assertIsNone(satellite.pipeline._run_deadline)
        self.assertEqual(stops, [], "a stop was sent for a run that was not stalled")
        self.assertNotIn(True, self.ha_stops)

    async def test_cs3_a_reply_still_playing_is_not_a_stall(self):
        """TTS_END comes before the reply plays: while the player plays, the deadline moves on.
        A player that stopped without calling back leaves a run that the watchdog ends."""
        ha = await self.ha()
        satellite = await self.start_run(ha)
        stops = self.stop_requests(satellite)
        reply = HoldingPlayer()
        self.state.tts_player = reply
        tts = "http://192.0.2.8/reply.flac"
        ha.send_voice_assistant_event(self.kind.VOICE_ASSISTANT_TTS_END, {"url": tts})
        ha.send_voice_assistant_event(self.kind.VOICE_ASSISTANT_RUN_END, {})
        self.assertTrue(await until(lambda: tts in reply.played), "the reply was not played")
        for _ in range(3):
            self.clock.now += 121
            await self.checks()
        self.assertTrue(satellite.pipeline.active, "a run was ended while its reply played")
        self.assertEqual(stops, [])
        reply.is_playing = False
        self.clock.now += 121
        self.assertTrue(await until(lambda: not satellite.pipeline.active), "the run of a silent player stayed")
        self.assertEqual(len(stops), 1)
        reply.finish()                # a late callback changes nothing more
        self.assertFalse(satellite.pipeline.active)

    async def test_cs3_a_ringing_timer_is_not_a_stall(self):
        timer = self.L.esphome.VoiceAssistantTimerEventType
        alarm_clock = FakeClock()
        self.state.timer_alarm = self.L.models.TimerAlarm(self.state, clock=alarm_clock)
        self.addCleanup(self.state.timer_alarm.stop_ringing)
        ha = await self.ha()
        ha.send_voice_assistant_timer_event(timer.VOICE_ASSISTANT_TIMER_STARTED, "t1", "tea", 60, 60, True)
        self.assertTrue(await until(lambda: "t1" in self.state.timers.timers))
        satellite = await self.start_run(ha)
        stops = self.stop_requests(satellite)
        alarm_clock.now += 61
        self.state.timer_alarm.tick()
        self.assertTrue(self.state.timer_alarm.ringing)
        self.clock.now += 300
        await self.checks()
        self.assertTrue(satellite.pipeline.active, "a run was ended while a timer rang")
        self.assertTrue(self.state.timer_alarm.ringing)
        self.assertEqual(stops, [])
        self.state.timer_alarm.stop_ringing()
        self.clock.now += 121
        self.assertTrue(await until(lambda: not satellite.pipeline.active), "the run stayed after the ring stopped")
        self.assertEqual(len(stops), 1)

    async def test_cs3_zero_turns_the_watchdog_off(self):
        self.state.run_stall_seconds = 0
        ha = await self.ha()
        satellite = await self.start_run(ha)
        self.assertIsNone(satellite._run_watchdog, "a check was scheduled with the watchdog off")
        self.assertIsNone(satellite.pipeline._run_deadline)
        self.clock.now += 100_000
        await self.checks()
        self.assertTrue(satellite.pipeline.active, "the watchdog ended a run though it is off")
        self.assertNotIn(True, self.ha_stops)

    async def test_cs3_the_check_stops_with_the_connection(self):
        ha = await self.ha()
        satellite = self.holder()
        handle = satellite._run_watchdog
        self.assertIsNotNone(handle, "no check is scheduled for the connection")
        await ha.disconnect()
        self.clients.remove(ha)
        self.assertTrue(await until(lambda: not self.state.connections))
        self.assertIsNone(satellite._run_watchdog)
        await self.checks()
        self.assertIsNone(satellite._run_watchdog, "the check went on after the connection closed")
        self.assertTrue(handle.cancelled() or not handle.when() > asyncio.get_running_loop().time())

    async def test_cs3_a_step_during_the_check_leaves_the_run_alone(self):
        """The deadline is read again just before the run is ended: a step that comes after the
        check read it (here while the check asks whether a reply plays) leaves the run alone."""
        ha = await self.ha()
        satellite = await self.start_run(ha)
        stops = self.stop_requests(satellite)
        player = StepWhenAsked(satellite.pipeline._touch_run)
        self.state.tts_player = player
        self.state.peripheral_api.events.clear()
        self.clock.now += 121
        self.assertTrue(await until(lambda: player.asked), "the check did not run")
        await self.checks()
        self.assertTrue(satellite.pipeline.active, "a run that moved on during the check was ended")
        self.assertEqual(stops, [])
        self.assertEqual(satellite.pipeline._run_deadline, self.clock.now + 120, "the step's deadline was dropped")
        self.assertEqual(self.state.peripheral_api.events, [])
        self.assertNotIn(True, self.ha_stops)

    async def test_cs3_a_wake_word_during_the_end_starts_no_run_that_the_end_stops(self):
        """The audio thread hears a wake word while a stalled run is being ended (here as the
        stop request goes out). _pipeline_active is cleared last, so that wake word starts no
        run that the end would then stop, unduck and show as idle; the next wake word, after
        the end, starts a run that is left alone."""
        ha = await self.ha()
        satellite = await self.start_run(ha)
        stops = []
        real = satellite.send_messages

        def spy(msgs):
            msgs = list(msgs)
            stopping = [m for m in msgs if isinstance(m, self.L.pb.VoiceAssistantRequest) and not m.start]
            real(msgs)
            if stopping:
                stops.extend(stopping)
                satellite.pipeline.wakeup(self.word)

        satellite.send_messages = spy
        self.addCleanup(vars(satellite).pop, "send_messages", None)
        self.state.peripheral_api.events.clear()
        self.clock.now += 121
        self.assertTrue(await until(lambda: stops), "the stalled run was not ended")
        await self.checks()
        self.assertFalse(satellite.pipeline.active)
        self.assertEqual([e for e, _ in self.state.peripheral_api.events], [self.L.event.IDLE],
                         "a run was started during the end")
        self.assertEqual(self.player.owners, set(), "the music stays ducked")
        self.assertEqual(len(self.ha_starts), 1, "the wake word during the end asked Home Assistant for a run")
        await self.start_run(ha, count=2)
        self.clock.now += 60
        await self.checks()
        self.assertTrue(satellite.pipeline.active, "the run after the end was ended")
        self.assertEqual(len(stops), 1)

    async def test_cs3_an_end_step_that_fails_still_clears_the_run_flag(self):
        """unduck() raising while a stalled run is ended (the tick logs it) still clears
        _pipeline_active, so the next wake word starts a run instead of being refused until the
        connection ends."""
        ha = await self.ha()
        satellite = await self.start_run(ha)
        stops = self.stop_requests(satellite)
        failed = []

        def unduck(*args, **kwargs):
            failed.append(True)
            raise RuntimeError("unduck failed")

        satellite.pipeline.unduck = unduck
        self.addCleanup(vars(satellite.pipeline).pop, "unduck", None)
        with self.assertLogs(level="ERROR"):
            self.clock.now += 121
            self.assertTrue(await until(lambda: failed), "the end did not reach unduck")
            await self.checks()
        self.assertEqual(len(stops), 1)
        self.assertFalse(satellite.pipeline.active, "a failed end step left the run flag set")
        vars(satellite.pipeline).pop("unduck", None)
        await self.start_run(ha, count=2)
        self.assertTrue(satellite.pipeline.active, "the next wake word started no run")

    def test_cs3_the_watchdog_runs_on_the_loop_and_every_run_start_moves_the_deadline_first(self):
        """By reading the code: the watchdog uses the loop's call_later and no thread of its own
        (satellite.py), the pipelines' deadline functions use no thread, sleep or executor, and every
        place of both pipeline files that sets _pipeline_active to True (but RUN_START, which
        handle_voice_event touches at its end, on the loop) calls _touch_run() (or the verifying
        pipeline's _start_run_watch(), which does) on the line before, so no check sees a new run
        with an old deadline. The verdict timer is the only thread the verifying pipeline starts."""
        banned = {"threading", "Thread", "Timer", "run_in_executor", "call_soon_threadsafe", "sleep"}
        sat_path = DEV / "lva-src" / "satellite.py"
        for name in self._WATCHDOG_SAT:
            node = function_source(sat_path, name, "VoiceSatelliteProtocol")
            used = {n.id for n in ast.walk(node) if isinstance(n, ast.Name)} | \
                   {n.attr for n in ast.walk(node) if isinstance(n, ast.Attribute)}
            self.assertEqual(used & banned, set(), name)
        self.assertIn("call_later", ast.unparse(function_source(sat_path, "_arm_run_watchdog", "VoiceSatelliteProtocol")))
        for file, cls_name in (("pipeline_standard.py", "StandardPipeline"),
                               ("pipeline_wake_word_verification.py", "WakeWordVerificationPipeline")):
            path = DEV / "lva-src" / file
            for name in self._WATCHDOG_PIPE:
                node = function_source(path, name, cls_name)
                used = {n.id for n in ast.walk(node) if isinstance(n, ast.Name)} | \
                       {n.attr for n in ast.walk(node) if isinstance(n, ast.Attribute)}
                self.assertEqual(used & (banned - {"threading"}), set(), f"{file}: {name}")
            tree = ast.parse(path.read_text(encoding="utf-8"))
            cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == cls_name)
            starts = 0
            for method in cls.body:
                if not isinstance(method, ast.FunctionDef) or method.name in ("handle_voice_event", "_handle_voice_event"):
                    continue
                for node in ast.walk(method):
                    for body in (getattr(node, "body", None), getattr(node, "orelse", None)):
                        if not isinstance(body, list):
                            continue
                        for index, statement in enumerate(body):
                            if (isinstance(statement, ast.Assign)
                                    and ast.unparse(statement) == "self._pipeline_active = True"):
                                starts += 1
                                before = ast.unparse(body[index - 1]) if index else ""
                                self.assertIn(before, ("self._touch_run()", "self._start_run_watch()"),
                                              f"{file} {method.name}: no _touch_run() first")
            self.assertGreaterEqual(starts, 4, file)
        # The satellite no longer holds a run flag of its own (#730): nothing there sets one.
        self.assertNotIn("_pipeline_active = True", sat_path.read_text(encoding="utf-8"))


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


def attempt_address(listen, target):
    """v1.1 (VA_BIND_IFACE=any): a client asks for the other interface's address."""
    server = listening_socket(listen, 0, None)
    port = server.getsockname()[1]
    client = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    client.settimeout(3)
    try:
        client.connect((target, port))
        return "connected"
    except ConnectionRefusedError:
        return "refused"
    except OSError as err:
        return "error " + str(err)
    finally:
        client.close()
        server.close()


print("interface_address", attempt_address("192.0.2.1", "198.51.100.1"))
print("every_address", attempt_address("0.0.0.0", "198.51.100.1"))
'''

_NETNS = ("ip link set lo up && ip link add d0 type dummy && ip addr add 192.0.2.1/24 dev d0 && "
          "ip link set d0 up && ip link add d1 type dummy && ip addr add 198.51.100.1/24 dev d1 && "
          "ip link set d1 up && exec \"$0\" -I -c \"$1\"")


class Rulings(Reported, unittest.TestCase):
    """The coordinator's rulings after step C that a server case cannot show
    without aioesphomeapi: R2 (the qualification snapshot reads v2.0.0's
    timer_ringing), R3 (a wake word without Home Assistant), R6 (data2), R8
    (the announcement duck), CS9 (libmpv) and the muted preference. The
    functions are run from the merged tree or cut out of lva-src with ast;
    standard library only."""

    def setUp(self):
        self.L = lva_light()
        self.tmp = Path(tempfile.mkdtemp(dir=_TMP, prefix="lva-rulings-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    @staticmethod
    def source(name):
        return (DEV / "lva-src" / name).read_text(encoding="utf-8")

    @staticmethod
    def run_function(node, namespace):
        """Defines a function cut out of a source file in namespace and returns it."""
        module = ast.Module(body=[node], type_ignores=[])
        exec(compile(ast.fix_missing_locations(module), "<lva-src>", "exec"), namespace)  # noqa: S102 - the port's own code
        return namespace[node.name]

    # R2 -------------------------------------------------------------------

    def snapshot_with(self, **satellite):
        sat = types.SimpleNamespace(**satellite)
        state = types.SimpleNamespace(connected=True, satellite=sat, connections=[sat],
                                      tts_player=FakePlayer(), music_player=FakePlayer())
        return self.L.q.snapshot(state)

    def test_r2_snapshot_reads_timer_ringing(self):
        """R2: timer_ringing in the qualification snapshot is the satellite's timer_ringing
        (v2.0.0 on; v1.x's _timer_finished is no longer read). Since v2.2.1 (#730) the run flags
        pipeline_active and streaming_audio are the pipelines' (_pipeline_active, _is_streaming_audio
        of the standard, the verifying and the chosen pipeline), read without the satellite's
        pipeline property."""
        self.assertIs(self.snapshot_with(timer_ringing=True)["timer_ringing"], True)
        self.assertIs(self.snapshot_with(timer_ringing=False)["timer_ringing"], False)
        self.assertIsNone(self.snapshot_with(_timer_finished=True)["timer_ringing"],
                          "the snapshot still reads v1.x's _timer_finished")
        text = self.source("qualification_v1.py")
        self.assertIn("result['timer_ringing'] = _any(_boolean(getattr(item, 'timer_ringing', None))", text)
        self.assertNotIn("_timer_finished", text)

    def test_r2_snapshot_reads_the_pipelines_run_flags(self):
        """The run flags come from every pipeline of every connection, by plain reads (a satellite
        whose `pipeline` property raises is still read)."""
        def pipe(active, streaming):
            return types.SimpleNamespace(_pipeline_active=active, _is_streaming_audio=streaming)

        class Satellite:
            timer_ringing = False

            def __init__(self, standard, verification):
                self._standard_pipeline, self._verification_pipeline, self._pipeline = standard, verification, standard

            @property
            def pipeline(self):
                raise AssertionError("the snapshot went through the pipeline property")

        for standard, verification, wanted in (((False, False), (False, False), (False, False)),
                                               ((True, False), (False, False), (True, False)),
                                               ((False, False), (True, True), (True, True))):
            sat = Satellite(pipe(*standard), pipe(*verification))
            state = types.SimpleNamespace(connected=True, satellite=sat, connections=[sat],
                                          tts_player=FakePlayer(), music_player=FakePlayer())
            result = self.L.q.snapshot(state)
            self.assertEqual((result["pipeline_active"], result["streaming_audio"]), wanted)
        self.assertIsNone(self.snapshot_with()["pipeline_active"], "a satellite with no pipeline reads as unknown")

    # HA-4 and v2.2.1: the peripheral's events and the alarm ----------------------

    def test_wc_events_reach_a_v1_client_and_lva_status_does_not(self):
        """wake_word_accepted and wake_word_rejected (contract 2) are sent to a version 1 client with the names
        given as strings; lva_status (upstream's status handshake, #720) and speech_detected are not sent. The two
        new events are transient: they are not the state a client that connects later is told."""
        module = sys.modules["linux_voice_assistant.peripheral_api"]
        event = self.L.event
        self.assertEqual((event.WAKE_WORD_ACCEPTED.value, event.WAKE_WORD_REJECTED.value),
                         ("wake_word_accepted", "wake_word_rejected"))

        class Client:
            def __init__(self):
                self.sent = []

            async def send(self, raw):
                self.sent.append(json.loads(raw))

        async def emit():
            api = module.PeripheralAPIServer()
            client = Client()
            api._clients.add(client)
            for kind in (event.WAKE_WORD_DETECTED, event.WAKE_WORD_ACCEPTED, event.WAKE_WORD_REJECTED, event.IDLE,
                         event.LVA_STATUS, event.SPEECH_DETECTED):
                await api.emit_event(kind, {"status": "x"} if kind == event.LVA_STATUS else None)
            return client.sent, api

        sent, api = asyncio.run(emit())
        self.assertEqual([m["event"] for m in sent],
                         ["wake_word_detected", "wake_word_accepted", "wake_word_rejected", "idle"])
        self.assertEqual(api._current_state, event.IDLE)

        async def transient():
            api = module.PeripheralAPIServer()
            await api.emit_event(event.WAKE_WORD_DETECTED)
            await api.emit_event(event.WAKE_WORD_ACCEPTED)
            await api.emit_event(event.WAKE_WORD_REJECTED)
            return api._current_state

        self.assertEqual(asyncio.run(transient()), event.WAKE_WORD_DETECTED, "a transient event became the state")

    def test_wc_a_ringing_timer_rings_on_the_alarm_player_and_the_stop_word_stops_it(self):
        """v2.2.1 (#693): a timer rings on the alarm player, not the reply player; the stop word, which needs no Home
        Assistant, reaches it through state.stop_word_requests, and a stopped alarm stops the alarm player and
        releases the request."""
        clock = FakeClock()
        state = make_state(self.L, self.tmp / "alarm")
        state.timer_alarm = self.L.alarm.TimerAlarm(state, clock=clock)
        self.addCleanup(state.timer_alarm.stop_ringing)
        stopped = []
        state.alarm_player.stop = lambda: stopped.append(True)
        kind = self.L.timers.VoiceAssistantTimerEventType
        state.timer_alarm.handle_event(self.L.timers.TimerEvent(kind.VOICE_ASSISTANT_TIMER_STARTED, "t1", "tea", 60, 60, True))
        clock.now += 61
        state.timer_alarm.tick()
        self.assertTrue(state.timer_alarm.ringing)
        self.assertEqual(state.alarm_player.played, ["timer.flac"])
        self.assertEqual(state.tts_player.played, [], "the timer rang on the reply player")
        self.assertTrue(state.stop_word_requests.active, "a ringing timer does not ask for the stop word")
        state.stop_word_requests.handle_detection()
        self.assertFalse(state.timer_alarm.ringing, "the stop word did not stop the ringing timer")
        self.assertEqual(stopped, [True])
        self.assertFalse(state.stop_word_requests.active)

    def test_wc_the_alarm_player_stays_at_unity_and_the_volume_is_the_devices(self):
        """By reading __main__: the alarm player is made beside the other two, set to full volume with them, and no
        SystemVolume is made (the port has no --enable-volume-hardware-sync)."""
        main = ast.unparse(function_source(DEV / "lva-src" / "__main__.py", "main"))
        self.assertIn("alarm_player=MpvMediaPlayer(device=args.audio_output_device, name='alarm')", main)
        self.assertIn("state.alarm_player.set_volume(100)", main)
        self.assertIn("state.music_player.set_volume(100)", main)
        self.assertIn("state.tts_player.set_volume(100)", main)
        self.assertNotIn("SystemVolume(", main)
        self.assertNotIn("system_volume", main)

    # R3 -------------------------------------------------------------------

    def test_r3_wake_without_home_assistant(self):
        """R3: a wake word heard while no Home Assistant holds the role starts no
        pipeline; the peripheral gets wake_word_detected with offline set (74842da)."""
        node = function_source(DEV / "lva-src" / "__main__.py", "_wake_without_home_assistant")
        wake = self.run_function(node, {"LVAEvent": self.L.event, "_LOGGER": logging.getLogger("lva-test"),
                                        "ServerState": object})
        api = FakePeripheralAPI()
        word = types.SimpleNamespace(id="alexa", wake_word="Alexa")
        wake(types.SimpleNamespace(peripheral_api=api), word)
        self.assertEqual(api.events, [(self.L.event.WAKE_WORD_DETECTED, {"wake_word": "Alexa", "offline": True})])
        wake(types.SimpleNamespace(peripheral_api=None), word)      # no peripheral agent: nothing, no error
        self.assertNotIn("satellite", ast.unparse(node), "the offline wake touches the satellite")

    def test_r3_detection_loop_runs_without_home_assistant(self):
        """R3: process_audio runs the wake words with no satellite (the gate
        waits only for a running pipeline) and sends a detection to the satellite
        when there is one, else to _wake_without_home_assistant."""
        text = ast.unparse(function_source(DEV / "lva-src" / "__main__.py", "process_audio"))
        self.assertIn("gate_wake_words(wake_words, oww_features, satellite is not None and satellite.pipeline.active, "
                      "wake_word_running)", text)
        loop = next(node for node in ast.walk(function_source(DEV / "lva-src" / "__main__.py", "process_audio"))
                    if isinstance(node, ast.For) and ast.unparse(node.target) == "(wake_word, detection)")
        branch = loop.body[0]
        self.assertIsInstance(branch, ast.If)
        self.assertEqual(ast.unparse(branch.test), "satellite is not None")
        self.assertEqual(ast.unparse(branch.body[0]).strip(), "satellite.pipeline.wakeup(wake_word, detection)")
        self.assertEqual(ast.unparse(branch.orelse[0]).strip(), "_wake_without_home_assistant(state, wake_word)")

    # R6 -------------------------------------------------------------------

    def test_r6_data2_is_sent_and_multichannel_advertised(self):
        """R6: data2 is kept, because Home Assistant 2026.12 reads it once the
        satellite advertises MULTI_CHANNEL_AUDIO: process_audio passes the block
        before LVA's own processing (under the processed-mic profile the same
        bytes), handle_audio sends it as data2 when the library has the field,
        and the voice-assistant features include MULTI_CHANNEL_AUDIO."""
        text = ast.unparse(function_source(DEV / "lva-src" / "__main__.py", "process_audio"))
        self.assertIn("audio_chunk_unprocessed = channel_chunks[0]", text)
        self.assertIn("agc = 0 if state.processed_mic_input else", text)
        self.assertIn("ns = 0 if state.processed_mic_input else", text)
        self.assertIn("audio_chunk_2 = audio_chunk_unprocessed", text)
        self.assertIn("satellite.pipeline.handle_audio(audio_chunk, audio_chunk_2)", text)
        for file, cls in (("pipeline_standard.py", "StandardPipeline"),
                          ("pipeline_wake_word_verification.py", "WakeWordVerificationPipeline")):
            audio = ast.unparse(function_source(DEV / "lva-src" / file, "handle_audio", cls))
            self.assertIn("use_data2 = _HAS_AUDIO_DATA2 and audio_chunk_2 is not None", audio, file)
            self.assertIn("VoiceAssistantAudio(data=audio_chunk, data2=audio_chunk_2)", audio, file)
        self.assertIn("self.supported_features |= VoiceAssistantFeature.MULTI_CHANNEL_AUDIO", self.source("satellite.py"))

    # R8 -------------------------------------------------------------------

    def announcing_entity(self, server):
        import typing
        namespace = {"Callable": typing.Callable, "Optional": typing.Optional, "call_all": lambda *fs: [f() for f in fs if f]}
        entity_class = type("Entity", (), {})
        for name in ("_begin_announcement", "_duck_factor"):
            node = function_source(DEV / "lva-src" / "entity.py", name, "MediaPlayerEntity")
            setattr(entity_class, name, self.run_function(node, namespace))
        entity = entity_class()
        entity.server = server
        entity.music_player = RecordingPlayer(playing=True)
        entity.alarm_player = RecordingPlayer(playing=False)       # v2.2.1 (#693): the timers ring on their own player
        entity.sendspin_player = None
        entity._sendspin_state = None
        entity._log = logging.getLogger("lva-test")
        entity._announcement_finished = lambda: None
        return entity

    def test_r8_announcement_ducks_at_the_users_level(self):
        """R8: a media-player announcement ducks the music at ServerState.duck_factor()
        (the peripheral's duck level), not at a fixed 0.5, and not at all with ducking off."""
        state = make_state(self.L, self.tmp)
        state.peripheral_number_values["duck_level"] = 20
        self.assertAlmostEqual(state.duck_factor(), 0.2)
        entity = self.announcing_entity(types.SimpleNamespace(state=state))
        entity._begin_announcement(None)
        self.assertEqual(entity.music_player.ducks, [{"owner": "media_announcement", "factor": state.duck_factor()}])
        self.assertEqual(entity.alarm_player.ducks, [{"owner": "media_announcement", "factor": state.duck_factor()}],
                         "the alarm player is not ducked at the user's level (upstream's fixed 0.5 is not the port's)")
        state.peripheral_switch_values["duck_enabled"] = False
        self.assertEqual(state.duck_factor(), 1.0)
        entity = self.announcing_entity(types.SimpleNamespace(state=state))
        entity._begin_announcement(None)
        self.assertEqual(entity.music_player.ducks, [], "the music was ducked with ducking off")
        self.assertEqual(entity.alarm_player.ducks, [], "the alarm was ducked with ducking off")
        entity = self.announcing_entity(types.SimpleNamespace())          # no server state: the players' 0.5
        entity._begin_announcement(None)
        self.assertEqual(entity.music_player.ducks, [{"owner": "media_announcement", "factor": 0.5}])
        self.assertEqual(entity.alarm_player.ducks, [{"owner": "media_announcement", "factor": 0.5}])

    # CS9 ------------------------------------------------------------------

    def test_cs9_libmpv_sets_no_audio_stream_silence(self):
        """CS9: the merged libmpv.py sets no audio-stream-silence (v1.1.18's did,
        d6382cb libmpv.py:75); the name may stay in comments only."""
        tree = ast.parse(self.source("libmpv.py"))
        constants = [node.lineno for node in ast.walk(tree)
                     if isinstance(node, ast.Constant) and isinstance(node.value, str) and "audio-stream-silence" in node.value]
        self.assertEqual(constants, [], "libmpv.py still names audio-stream-silence in code")

    # The muted preference -------------------------------------------------

    def test_muted_preference_is_neither_read_nor_written(self):
        """A preferences file with "muted": 1 starts unmuted in software: main()
        gives ServerState no muted value, and nothing in lva-src reads or writes
        preferences.muted (upstream's satellite.py:586 and __main__.py:523 do);
        a save keeps the file's value."""
        main = function_source(DEV / "lva-src" / "__main__.py", "main")
        calls = [node for node in ast.walk(main) if isinstance(node, ast.Call)
                 and isinstance(node.func, ast.Name) and node.func.id == "ServerState"]
        self.assertEqual(len(calls), 1)
        self.assertNotIn("muted", [k.arg for k in calls[0].keywords])
        for path in sorted((DEV / "lva-src").glob("*.py")):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if isinstance(node, ast.Attribute) and node.attr == "muted" and isinstance(node.value, ast.Attribute) \
                        and node.value.attr == "preferences":
                    self.fail(f"{path.name}:{node.lineno}: preferences.muted")
        prefs_path = self.tmp / "prefs.json"
        prefs_path.write_text(json.dumps({"muted": 1, "volume": 0.5}), encoding="utf-8")
        prefs = self.L.models.Preferences.from_dict(json.loads(prefs_path.read_text(encoding="utf-8")))
        state = make_state(self.L, self.tmp, preferences=prefs, preferences_path=prefs_path)
        self.assertFalse(state.muted, "the Echo starts muted from the file")
        state.muted = True
        state.save_preferences()
        state.muted = False
        state.save_preferences()
        self.assertEqual(json.loads(prefs_path.read_text(encoding="utf-8"))["muted"], 1)


class Bind(Reported, unittest.TestCase):
    """The API listens on one interface. A network namespace without
    root (unshare -rn) with dummy interfaces d0 (192.0.2.1/24) and d1
    (198.51.100.1/24); a client bound to 198.51.100.1 reaches 192.0.2.1 over
    lo. Only listening_socket() from __main__.py is run, so nothing but the
    standard library is needed. Also source checks of main() and the init
    script's command line."""

    def test_j_bind_interface(self):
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
        # v1.1: VA_BIND_IFACE=any (--listen-all-addresses) is reached on another address; the interface's
        # address alone, as "any" listened until v1.1, is not.
        self.assertEqual(result.get("interface_address"), "refused", "the interface's address answered for another one")
        self.assertEqual(result.get("every_address"), "connected", "listening on every address missed another one")

    def test_j_main_passes_the_interface(self):
        """main() hands --bind-interface to listening_socket() wherever it opens
        the API socket (at start, and v2.0.0's EsphomeEndpoint when it listens
        again on a new address), and the option exists with no default (the init
        script supplies it)."""
        source = (DEV / "lva-src" / "__main__.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        main = next(node for node in tree.body
                    if isinstance(node, ast.AsyncFunctionDef) and node.name == "main")
        calls = [node for node in ast.walk(main) if isinstance(node, ast.Call)
                 and isinstance(node.func, ast.Name) and node.func.id == "listening_socket"]
        self.assertGreaterEqual(len(calls), 1, "main() does not open the API socket with listening_socket()")
        print(f"  listening_socket() calls in main(): {len(calls)}", flush=True)
        for call in calls:
            args = [ast.unparse(a) for a in call.args] + [f"{k.arg}={ast.unparse(k.value)}" for k in call.keywords]
            self.assertIn("args.bind_interface", " ".join(args),
                          f"line {call.lineno}: listening_socket() is called without the interface: {args}")
        options = [node for node in ast.walk(tree) if isinstance(node, ast.Call)
                   and isinstance(node.func, ast.Attribute) and node.func.attr == "add_argument"
                   and node.args and isinstance(node.args[0], ast.Constant)
                   and node.args[0].value == "--bind-interface"]
        self.assertEqual(len(options), 1, "no --bind-interface option")
        default = {k.arg: k.value for k in options[0].keywords}.get("default")
        self.assertTrue(default is None or (isinstance(default, ast.Constant) and default.value is None))

    def test_j_listen_all_addresses_in_main(self):
        """v1.1 (VA_BIND_IFACE=any): with --listen-all-addresses main() listens on every address at start, with the
        interface option still passed; mDNS announces the interface's address; when that address changes only the
        announcement and the state move (announce_address), the listener is never opened again. Without it the
        listener follows the address as before (endpoint.apply). Source-level."""
        source = (DEV / "lva-src" / "__main__.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        main = next(node for node in tree.body if isinstance(node, ast.AsyncFunctionDef) and node.name == "main")
        options = [node for node in ast.walk(tree) if isinstance(node, ast.Call)
                   and isinstance(node.func, ast.Attribute) and node.func.attr == "add_argument"
                   and node.args and isinstance(node.args[0], ast.Constant)
                   and node.args[0].value == "--listen-all-addresses"]
        self.assertEqual(len(options), 1, "no --listen-all-addresses option")
        self.assertEqual(ast.unparse({k.arg: k.value for k in options[0].keywords}["action"]), "'store_true'")
        assign = [ast.unparse(node) for node in ast.walk(main) if isinstance(node, ast.Assign)
                  and any(isinstance(t, ast.Name) and t.id == "listen_ip_address" for t in node.targets)]
        self.assertEqual(assign, ["listen_ip_address = '0.0.0.0' if args.listen_all_addresses else host_ip_address"])
        started = [ast.unparse(node) for node in ast.walk(main) if isinstance(node, ast.Call)
                   and isinstance(node.func, ast.Name) and node.func.id == "listening_socket"
                   and "listen_ip_address" in ast.unparse(node)]
        self.assertEqual(started, ["listening_socket(listen_ip_address, args.port, args.bind_interface)"])
        discovery = [node for node in ast.walk(main) if isinstance(node, ast.Call)
                     and isinstance(node.func, ast.Name) and node.func.id == "start_discovery"]
        self.assertEqual(len(discovery), 1)
        self.assertEqual(ast.unparse({k.arg: k.value for k in discovery[0].keywords}["host_ip_address"]), "host_ip_address")
        follow = [node for node in ast.walk(main) if isinstance(node, ast.Call)
                  and isinstance(node.func, ast.Name) and node.func.id == "follow_interface_address"]
        self.assertEqual(len(follow), 1)
        self.assertEqual(ast.unparse({k.arg: k.value for k in follow[0].keywords}["apply"]),
                         "announce_address if args.listen_all_addresses else endpoint.apply")
        announce = next(node for node in ast.walk(main) if isinstance(node, ast.AsyncFunctionDef)
                        and node.name == "announce_address")
        body = ast.unparse(announce)
        self.assertIn("state.ip_address = ip_address", body)
        self.assertIn("await discovery.update_address(ip_address)", body)
        for opener in ("listening_socket", "create_server", "apply("):
            self.assertNotIn(opener, body, opener)

    def test_k_no_peripheral_network_socket(self):
        """The peripheral API has one transport, the root-only Unix socket: __main__ has no
        --peripheral-host / --peripheral-port, and neither __main__ nor peripheral_api opens a
        TCP or websockets server of its own. (peripheral_transport.py serves on a Unix socket.)
        Every server __main__ opens is the ESPHome API on listening_socket()."""
        for name in ("__main__.py", "peripheral_api.py", "satellite.py"):
            source = (DEV / "lva-src" / name).read_text(encoding="utf-8")
            tree = ast.parse(source)
            # The headers say in comments that there is none (a comment is not code): no string of the
            # code names the options, so no add_argument can.
            for node in ast.walk(tree):
                if isinstance(node, ast.Constant) and isinstance(node.value, str):
                    self.assertNotIn("peripheral-host", node.value, f"{name}:{node.lineno}")
                    self.assertNotIn("peripheral-port", node.value, f"{name}:{node.lineno}")
            if name == "__main__.py":
                # v1.1: the one place, the ESPHome API's listen address under --listen-all-addresses (VA_BIND_IFACE=any).
                self.assertEqual(source.count("0.0.0.0"), 1, name)
                self.assertIn('listen_ip_address = "0.0.0.0" if args.listen_all_addresses else host_ip_address', source)
            else:
                self.assertNotIn("0.0.0.0", source, name)
            for node in ast.walk(tree):
                if isinstance(node, ast.Attribute) and node.attr in ("serve", "start_server"):
                    self.fail(f"{name}:{node.lineno}: opens a server with .{node.attr}")
        main = ast.parse((DEV / "lva-src" / "__main__.py").read_text(encoding="utf-8"))
        servers = [n for n in ast.walk(main) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                   and n.func.attr == "create_server"]
        self.assertGreaterEqual(len(servers), 1)
        print(f"  create_server() calls in __main__: {len(servers)}", flush=True)
        for call in servers:
            factory = call.args[0]          # lambda: VoiceSatelliteProtocol(state)
            self.assertIsInstance(factory, ast.Lambda, call.lineno)
            self.assertEqual(ast.dump(factory.body), ast.dump(ast.parse("VoiceSatelliteProtocol(state)", mode="eval").body),
                             f"line {call.lineno}: serves something other than VoiceSatelliteProtocol(state)")
            sock = {k.arg: ast.unparse(k.value) for k in call.keywords}.get("sock", "")
            self.assertTrue(sock.startswith("listening_socket("), f"line {call.lineno}: not on listening_socket(): {sock}")
            self.assertEqual(len(call.args), 1, f"line {call.lineno}: a host or port beside the socket")
        transport = (DEV / "lva-src" / "peripheral_transport.py").read_text(encoding="utf-8")
        self.assertIn("unix_serve", transport)
        self.assertNotIn("websockets.serve", transport)
        self.assertNotIn("AF_INET", transport)

    def test_m_pipeline_ended_sound_conditions(self):
        """The device's silence file means no pipeline-ended sound (so the branch in
        _tts_finished is skipped), and a ringing timer is never replaced by it: in both
        pipelines (v2.2.1 #730), in _tts_finished and, as #729 added that path, in
        _finish_stopped_pipeline. Source-level."""
        main = (DEV / "lva-src" / "__main__.py").read_text(encoding="utf-8")
        self.assertIn('_SILENCE_FILE = "/usr/share/biscuit/silence.wav"', main)
        self.assertIn('args.pipeline_ended_sound = ""', main)
        for file in ("pipeline_standard.py", "pipeline_wake_word_verification.py"):
            tree = ast.parse((DEV / "lva-src" / file).read_text(encoding="utf-8"))
            tests = [ast.unparse(n.test) for n in ast.walk(tree) if isinstance(n, ast.If)
                     and "pipeline_ended" in ast.unparse(n.test) and "pipeline_ended_sound" in ast.unparse(n.test)]
            self.assertEqual(len(tests), 2, f"{file}: {tests}")
            self.assertTrue(any("not self.state.timer_alarm.ringing" in t for t in tests), f"{file}: {tests}")
            self.assertTrue(any("self.state.timer_alarm.ringing" in t and "not self.state.pipeline_ended_sound" in t
                                for t in tests), f"{file}: {tests}")

    def test_m_button_lock_key_and_preferences_round_trip(self):
        """The lock entity's key follows the port's stable scheme; the saved preferences file does
        not carry button_controls_locked while it is 0 (an older assistant loads the file), and a
        1 survives a save and load. models.py and its v2.0.0 imports need only the standard library."""
        source = (DEV / "lva-src" / "satellite.py").read_text(encoding="utf-8")
        self.assertRegex(source, r'key=self\._peripheral_key\("disable_button_controls"\)')
        models = lva_light().models
        tmp = Path(tempfile.mkdtemp(dir=_TMP, prefix="lva-prefs-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        state = types.SimpleNamespace(preferences=models.Preferences(), preferences_path=tmp / "p.json")
        save = models.ServerState.save_preferences
        save(state)
        saved = json.loads((tmp / "p.json").read_text(encoding="utf-8"))
        self.assertNotIn("button_controls_locked", saved)
        self.assertEqual(models.Preferences.from_dict(saved).button_controls_locked, 0)
        state.preferences.button_controls_locked = 1
        save(state)
        saved = json.loads((tmp / "p.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["button_controls_locked"], 1)
        self.assertEqual(models.Preferences.from_dict(saved).button_controls_locked, 1)

    def test_j_init_script(self):
        """The init script's VA_BIND_IFACE and VA_EXTRA_ARGS, under busybox ash, and
        the three v2.0.0 options it gives explicitly (3.2 E, R7), once each."""
        busybox = shutil.which("busybox")
        if not busybox:
            self.skipTest("busybox is missing")
        initd = DEV / "biscuit-voice-assistant.initd"
        check = subprocess.run([busybox, "sh", "-n", str(initd)], capture_output=True, text=True)
        self.assertEqual(check.returncode, 0, check.stderr)
        cases = (({}, "--bind-interface wlan0"), ({"VA_IFACE": "eth9"}, "--bind-interface eth9"),
                 ({"VA_BIND_IFACE": "wlan1"}, "--bind-interface wlan1"), ({"VA_BIND_IFACE": "any"}, None))
        # v1.1: "any" listens on every address (--listen-all-addresses); until v1.1 it only left the bind out.
        for env, wanted in cases:
            full = {"PATH": "/nonexistent", **env}
            run = subprocess.run([busybox, "sh", "-c", '. "$1" && printf "%s\\n" "$command_args"', "sh", str(initd)],
                                 capture_output=True, text=True, env=full)
            self.assertEqual(run.returncode, 0, run.stderr)
            args = run.stdout.split()
            if wanted is None:
                self.assertNotIn("--bind-interface", args, f"{env}: {run.stdout}")
                self.assertEqual(args.count("--listen-all-addresses"), 1, f"{env}: {run.stdout}")
            else:
                at = args.index("--bind-interface")
                self.assertEqual(" ".join(args[at:at + 2]), wanted, f"{env}: {run.stdout}")
                self.assertEqual(args.count("--bind-interface"), 1)
                self.assertNotIn("--listen-all-addresses", args, f"{env}: {run.stdout}")
            self.assertNotIn("--debug", args, f"{env}: --debug without VA_EXTRA_ARGS")
            for option, value in (("--enable-sendspin-bridge", "0"), ("--enable-remote-unmute", "1"),
                                  ("--refractory-seconds", "2")):
                self.assertEqual(args.count(option), 1, f"{env}: {option}: {run.stdout}")
                self.assertEqual(args[args.index(option) + 1], value, f"{env}: {option}")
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
