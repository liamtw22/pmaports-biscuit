#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
#
# MODIFIED FILE. This is a changed copy of
# linux_voice_assistant/__main__.py from OHF-Voice/linux-voice-assistant
# at release v2.2.1 (commit a9363adc83906b06fe9829e9a89f37b4922293fb),
#   https://github.com/OHF-Voice/linux-voice-assistant
# licensed under the Apache License 2.0 (LICENSES/Apache-2.0.txt).
# Changed by liamtw22 and contributors, 2026, for the Amazon Echo Dot
# (2nd gen) postmarketOS port. The upstream copyright is unchanged.
# Changes: device start-up and options: the wake-input AGC, command-based
#   microphone capture and the processed microphone profile; the peripheral API
#   moved from a TCP listener to a root-only Unix socket; device build
#   reporting (the release as the settings page names it, else the build);
#   qualification instrumentation; the ESPHome API answering on one
#   interface only (--bind-interface), also when the listener follows a new
#   address; the API is served once the peripheral has registered, also when
#   the interface address is followed; the reconnecting-microphone wrapper
#   (v2.0.0's ReconnectingRecorder) hands the device's command capture
#   through whole (record_bytes) and does not reopen it; the device's silence
#   file as --pipeline-ended-sound means no sound; the mute is not restored
#   from the preferences; the wake words also run without Home Assistant, and
#   such a wake starts no pipeline but tells the peripheral it was heard offline;
#   the encrypted connection (N-1): --enable-encryption serves encrypted
#   clients beside plain ones with the key the settings page made, only read
#   (read_encryption_key; upstream's read_or_create_encryption_key is not
#   called), --require-encryption, and the key file never stops the start;
#   the stored downloaded wake words are checked before they are listed
#   (load_checked_wake_words in wake_word/download.py); --run-stall-seconds
#   (the run watchdog in satellite.py); a wake word switched off in Home
#   Assistant (both slots stored empty) stays off across restarts
#   (load_startup_wake_models).
#   The default wake word of v1.1 (Okay Nabu) replaces a stored Alexa once
#   (apply_wake_default_v11).
#   v2.2.1: the wake words feed the satellite's voice pipeline
#   (satellite.pipeline), and the stop word goes to the stop word requests, also
#   without Home Assistant; --voice-pipeline and the timer's alarm player are
#   taken; --peripheral-startup-wait keeps the port's meaning (upstream removed
#   it), and there are no options for a network peripheral socket (host and
#   port), no lva_status and
#   no --enable-volume-hardware-sync (the mpv players, the alarm player
#   included, stay at unity: the volume is the device's master).
#   v1.1: --listen-all-addresses (the init script's VA_BIND_IFACE=any) listens
#   on every IPv4 address; the announcement still follows the interface's.
from . import qualification_v1 as _qualification_v1
import argparse
import base64
import binascii
import asyncio
import dataclasses
import errno
import json
import logging
import os
import re
import math
import socket
import stat
import sys
import subprocess
import threading
import time
from pathlib import Path
from typing import List, NoReturn, Optional

import numpy as np
import soundcard as sc
from aioesphomeapi.api_pb2 import NumberStateResponse  # type: ignore  # pylint: disable=no-name-in-module
from pymicro_wakeword import MicroWakeWordFeatures
from pyopen_wakeword import OpenWakeWord, OpenWakeWordFeatures

from .encryption import encryption_key_path
from .microphone import (
    MicrophoneActivity,
    ReconnectingRecorder,
    find_input_device,
    input_device_lines,
    select_default_microphone,
    split_input_devices,
    watch_microphone,
)
from .migrations import migrate_preferences
from .models import Preferences, ServerState, WakeWordSelection, initial_stop_word_threshold
from .mpv_player import MpvMediaPlayer
from .network import EsphomeEndpoint, follow_interface_address
from .peripheral_api import LVAEvent, PeripheralAPIServer
from .pipeline.choice import stored_pipeline_choice
from .player.output_devices import list_output_devices, output_device_exists
from .satellite import VoiceSatelliteProtocol
from .sendspin.bridge import create_sendspin_player, start_sendspin_bridge
from .startup_paths import check_paths, log_path_errors, required_paths
from .stop_word import process_stop_word
from .timers import TimerList
from .util import (
    get_default_interface,
    get_default_ipv4,
    get_esphome_version,
    get_version,
    resolve_mac_address,
    warn_about_removed_options,
)
from .wake_word.detection import ActiveWakeWord, apply_sensitivities, gate_wake_words, process_wake_words, select_active_wake_words, stored_slot_sensitivities, wake_words_need_refresh
from .wake_word.download import load_checked_wake_words
from .wake_word.names import replace_hidden_wake_words
from .wake_word.wake_word import find_matching_wake_word_id, load_stop_model, load_wake_models, wake_word_ids_for_selections, wake_word_selections_for_ids
from .webrtc import WebRTCProcessor
from .zeroconf import start_discovery

_LOGGER = logging.getLogger(__name__)

_LOG_FORMAT = "%(asctime)s.%(msecs)03d %(levelname)s:%(name)s:%(message)s"
_LOG_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"
_MODULE_DIR = Path(__file__).parent
_REPO_DIR = _MODULE_DIR.parent
_WAKEWORDS_DIR = _REPO_DIR / "wakewords"
_SOUNDS_DIR = _REPO_DIR / "sounds"
# BISCUIT: the device's sound table (biscuit-earcon-map.py) hands "silent" to the
# assistant as a FILE of silence, because a missing flag means the assistant's
# own sound. For the pipeline-ended sound upstream plays whatever file it gets,
# which would hold the pipeline, the ducking and the ring for a second after
# every run without a reply (and can replace a ringing timer). So for this one
# flag the silence file means "no sound".
_SILENCE_FILE = "/usr/share/biscuit/silence.wav"

# BISCUIT: the default wake word of v1.1 is Okay Nabu (WAKE_MODEL in the init
# script, --wake-model). An Echo updated from an earlier version has the old
# default, Alexa, stored in its preferences, and a stored word is loaded before
# the default. Once, at the first start of v1.1, a stored list that is the old
# default by WAKE_DEFAULT_RULE is emptied, so that --wake-model is loaded and
# saved in its place (apply_wake_default_v11). The marker WAKE_DEFAULT_MARKER_NAME
# next to the preferences file (/opt/persist/voice-wake-default-v11 on the
# Echo) is written in every case, so the step runs once. The rules:
#   narrow  the stored list is exactly one entry, the bundled Alexa;
#   broad   also a two-slot list whose only word is the bundled Alexa.
# Never touched: a list that is off (all slots empty), any other word, an Alexa
# that was downloaded or is custom, and every list when --wake-model is the
# bundled Alexa itself (WAKE_MODEL=alexa in conf.d, the off switch).
WAKE_DEFAULT_MARKER_NAME = "voice-wake-default-v11"
WAKE_DEFAULT_RULES = ("narrow", "broad")
WAKE_DEFAULT_RULE = "narrow"
_BUNDLED_ALEXA = WakeWordSelection("internal", "mww", "alexa")


def wake_default_matches(stored, rule=WAKE_DEFAULT_RULE) -> bool:
    """
    BISCUIT: whether a stored wake word list is v1.0's default, Alexa, by a rule of WAKE_DEFAULT_RULES.
    :param stored: preferences.active_wake_words after migrate_preferences, in slot order.
    :param rule: "narrow" or "broad".
    """
    if rule not in WAKE_DEFAULT_RULES:
        raise ValueError(f"unknown wake word default rule: {rule!r}")
    stored = list(stored)
    if stored == [_BUNDLED_ALEXA]:
        return True
    if rule == "broad" and len(stored) == 2:
        words = [word for word in stored if word is not None]
        return bool(words) and all(word == _BUNDLED_ALEXA for word in words)
    return False


def apply_wake_default_v11(preferences, preferences_path, available_wake_words, default_wake_word_id, rule=WAKE_DEFAULT_RULE):
    """
    BISCUIT: v1.1's one-time move from the stored old default (Alexa) to the default wake word.
    :param preferences: The preferences after migrate_preferences.
    :param preferences_path: The preferences file; the marker is written next to it.
    :param available_wake_words: Dictionary with all available wake words.
    :param default_wake_word_id: --wake-model.
    :param rule: "narrow" or "broad" (WAKE_DEFAULT_RULE).
    :return: The preferences to go on with: the same object, or a copy with no wake word and no wake word
        sensitivity stored (saved before the marker is written), so that --wake-model is loaded with its own cutoff.
    """
    marker = Path(preferences_path).parent / WAKE_DEFAULT_MARKER_NAME
    if os.path.lexists(marker):
        return preferences

    default_id = find_matching_wake_word_id(available_wake_words, default_wake_word_id)
    default_is_alexa = default_id is not None and available_wake_words[default_id].selection == _BUNDLED_ALEXA
    changed = wake_default_matches(preferences.active_wake_words, rule) and not default_is_alexa
    if changed:
        _LOGGER.info("The stored wake word is the earlier default, Alexa: loading the default wake word (%s) instead, once", default_wake_word_id)
        preferences = dataclasses.replace(preferences, active_wake_words=[], wake_word_1_sensitivity=None, wake_word_2_sensitivity=None)
        try:
            preferences.save(Path(preferences_path))
        except OSError as err:
            # No marker: the step is tried again at the next start.
            _LOGGER.warning("Could not save the preferences for the new default wake word: %s", err)
            return preferences

    try:
        fd = os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o644)
        with os.fdopen(fd, "w", encoding="ascii") as marker_file:
            marker_file.write(f"{rule} {'changed' if changed else 'unchanged'}\n")
    except OSError as err:
        _LOGGER.warning("Could not write %s: %s", marker, err)
    return preferences

# BISCUIT: the device build Home Assistant shows as the firmware version.
_APK_DB = Path("/lib/apk/db/installed")
_DEVICE_PACKAGE = "device-amazon-biscuit"
# The public release this build is, written by the device package
# ("release=v1.1", "build=6-r353"), read with biscuit_system.release()'s
# checks: a release name and a build both well formed, or no release. It
# names the installed build only when its build is that build, as
# biscuit_system.release_name() has it.
_RELEASE_FILE = Path("/usr/share/biscuit/release")
_RELEASE_NAME = re.compile(r"v[0-9]+\.[0-9]+(\.[0-9]+)?(-[a-z]+)?")   # biscuit_system.RELEASE_NAME
_RELEASE_BUILD = re.compile(r"[0-9][0-9.]*-r[0-9]+")


def device_build(db: Path = _APK_DB, package: str = _DEVICE_PACKAGE,
                 release_file: Path = _RELEASE_FILE) -> Optional[str]:
    """The version Home Assistant shows as the firmware, named as the settings
    page names the installed build (biscuit_system.display_version): its
    public release ("v1.1"; a fork's suffix such as "-jr" left out, as
    biscuit_system.short_release leaves it out), else the installed device
    package's release ("r293"), else None. The update entity's installed
    version is named the same, and so is the Bluetooth proxy's device's for a
    release without a suffix.

    From the apk database rather than `apk info`: this runs once at start and a
    fork of apk costs more than reading the file. The release is what every
    note, changelog and settings page on this device calls a build; the pkgver
    in front of it has not moved in months.
    """
    fields = {}
    try:
        text = release_file.read_text(encoding="utf-8", errors="replace")
    except OSError:
        text = ""
    for line in text.splitlines():
        key, _, value = line.partition("=")
        fields[key.strip()] = value.strip()
    name, build = fields.get("release", ""), fields.get("build", "")
    if not (_RELEASE_NAME.fullmatch(name) and _RELEASE_BUILD.fullmatch(build)):
        name = ""
    try:
        with open(db, "r", encoding="utf-8", errors="replace") as handle:
            ours = False
            for line in handle:
                if line.startswith("P:"):
                    ours = line[2:].strip() == package
                elif ours and line.startswith("V:"):
                    version = line[2:].strip()
                    if name and build == version:
                        return re.sub(r"-[a-z]+$", "", name)
                    release = version.rpartition("-r")[2]
                    return "r" + release if release.isdigit() else version
    except OSError:
        pass
    return None


def listening_socket(host: str, port: int, bind_interface: Optional[str] = None) -> socket.socket:
    """Bind and listen now; asyncio starts accepting later.

    A connection that arrives before serving starts completes its TCP handshake
    into the kernel backlog and waits there - Home Assistant's Hello simply sits
    unanswered - instead of being refused and backing off for up to a minute.
    create_server(start_serving=False) alone would not do this: it binds, but
    calls listen() only when serving starts.
    """
    family, kind, proto, _name, address = socket.getaddrinfo(
        host, port, type=socket.SOCK_STREAM, flags=socket.AI_PASSIVE)[0]
    sock = socket.socket(family, kind, proto)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if bind_interface:
            # Only packets that arrive on this interface reach the API, whatever
            # local address they are sent to: not the setup network, not the
            # USB link.
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE,
                            bind_interface.encode() + b"\0")
        sock.bind(address)
        sock.listen(16)
        sock.setblocking(False)
    except BaseException:
        sock.close()
        raise
    return sock


def read_encryption_key(path: Path) -> Optional[bytes]:
    """
    BISCUIT (N-1): the API encryption key in the settings page's key file, or None. Only read:
    nothing is created, changed or moved (upstream's read_or_create_encryption_key makes a key
    when there is none, and the port never calls it).
    :param path: The key file (/opt/persist/encryption.key on the Echo).
    :return: The key (32 bytes) when the file is a regular file holding exactly what the page
        writes, the base64 text of 32 bytes and one line end (45 bytes); otherwise None, with one
        log line that never holds the file's content (no file, an empty or other file, a link,
        not a regular file, or one of the two keys anyone knows). A key other users may read is
        loaded, with one warning.
    """
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    try:
        descriptor = os.open(path, flags)
    except FileNotFoundError:
        _LOGGER.warning("No API encryption key: %s does not exist", path)
        return None
    except OSError as err:
        _LOGGER.warning("No API encryption key: %s cannot be opened (%s)", path, err.strerror or type(err).__name__)
        return None
    data = b""
    try:
        info = os.fstat(descriptor)
        if stat.S_ISREG(info.st_mode):
            # One byte more than a key file holds, so a longer file is seen as one.
            while len(data) < 46:
                chunk = os.read(descriptor, 46 - len(data))
                if not chunk:
                    break
                data += chunk
    except OSError as err:
        _LOGGER.warning("No API encryption key: %s cannot be read (%s)", path, err.strerror or type(err).__name__)
        return None
    finally:
        os.close(descriptor)
    if not stat.S_ISREG(info.st_mode):
        _LOGGER.warning("No API encryption key: %s is not a regular file", path)
        return None
    key = None
    if len(data) == 45 and data.endswith(b"\n"):
        try:
            key = base64.b64decode(data[:44], validate=True)
        except (binascii.Error, ValueError):
            key = None
        # Exactly the page's text: 32 bytes, written back to the same 44 characters.
        if key is not None and (len(key) != 32 or base64.b64encode(key) != data[:44]):
            key = None
        # Keys anyone knows, which the page never makes: 32 zero bytes (aioesphomeapi's
        # ZERO_NOISE_PSK, with which Home Assistant offers a device a key) and 32 '0' characters
        # (Home Assistant's PROBE_NOISE_PSK, with which it probes for encryption).
        if key in (bytes(32), b"0" * 32):
            key = None
    if key is None:
        _LOGGER.warning("No API encryption key: %s does not hold one as the settings page writes it "
                        "(the base64 text of 32 bytes and one line end)", path)
        return None
    if os.name == "posix" and stat.S_IMODE(info.st_mode) & 0o077:
        _LOGGER.warning("The API encryption key file %s may be read by other users (mode %04o); the settings page makes it 0600",
                        path, stat.S_IMODE(info.st_mode))
    return key


def load_api_encryption(enable_encryption: bool, require_encryption: bool, key_path: Path) -> Optional[bytes]:
    """
    BISCUIT (N-1): the key encrypted (Noise) clients are served with, or None.
    :param enable_encryption: --enable-encryption: read the key with read_encryption_key (it is never made here).
    :param require_encryption: --require-encryption: plain clients are refused. Without a key every client is then
        refused: a missing or broken key never turns the API back to plain while encryption is required. The
        init script passes it only beside a key file that is not empty: the Require flag means nothing without a key.
    :param key_path: --encryption-key-file, or encryption.key next to the preferences file.
    :return: The key, or None (plain clients only, unless required). The start never stops here.
    """
    noise_psk = read_encryption_key(key_path) if enable_encryption else None
    if noise_psk is not None and require_encryption:
        _LOGGER.info("API encryption: required (key file %s); plain clients are refused", key_path)
    elif noise_psk is not None:
        _LOGGER.info("API encryption: enabled (key file %s); plain clients are served too", key_path)
    elif require_encryption:
        _LOGGER.error("API encryption is required (--require-encryption) but no key was loaded: every client is refused")
    else:
        _LOGGER.info("API encryption: disabled (plaintext)")
    return noise_psk


# -----------------------------------------------------------------------------
class CommandRecorder:
    """Read exact PCM16 blocks from a device-owned capture command."""

    def __init__(self, command: Path, samplerate: int, channels: int):
        if samplerate != 16000:
            raise ValueError("command microphone requires 16000 Hz")
        if channels != 1:
            raise ValueError("command microphone currently supports mono only")
        self.command = command
        self.channels = channels
        self.process: Optional[subprocess.Popen[bytes]] = None

    def __enter__(self):
        self.process = subprocess.Popen(
            [str(self.command)],
            stdout=subprocess.PIPE,
        )
        if self.process.stdout is None:
            raise RuntimeError("capture command has no stdout")
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        if self.process is None:
            return
        self.process.terminate()
        try:
            self.process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()

    def record_bytes(self, frames: int) -> bytes:
        """Return exactly one mono S16LE block without float conversion."""
        if self.process is None or self.process.stdout is None:
            raise RuntimeError("capture command is not running")
        needed = frames * self.channels * 2
        chunks: list[bytes] = []
        received = 0
        while received < needed:
            chunk = self.process.stdout.read(needed - received)
            if not chunk:
                returncode = self.process.poll()
                raise RuntimeError(
                    f"capture command ended after {received}/{needed} bytes "
                    f"(status={returncode})"
                )
            chunks.append(chunk)
            received += len(chunk)
        return b"".join(chunks)


class CommandMicrophone:
    """Minimal soundcard-compatible microphone backed by an executable."""

    def __init__(self, command: Path):
        self.command = command
        self.name = f"command/{command}"

    def recorder(self, *, samplerate: int, channels: int, blocksize: int):
        del blocksize
        return CommandRecorder(self.command, samplerate, channels)


def load_startup_wake_models(stored, active_wake_word_ids, available_wake_words, first_default_wake_word_id, second_default_wake_word_id=""):
    """
    BISCUIT: the wake word models to load at start-up, as upstream's load_wake_models, except that a wake word switched off in
    Home Assistant stays off.
    :param stored: The wake words stored in the preferences (preferences.active_wake_words), in slot order.
    :param active_wake_word_ids: Their ids while LVA runs (None for an empty slot), as upstream passes them.
    :param available_wake_words: Dictionary with all available wake words.
    :param first_default_wake_word_id: --wake-model.
    :param second_default_wake_word_id: --wake-model-2.
    :return: Tuple with (loaded models, active wake word ids in slot order, whether the default wake words were loaded).

    Choosing "No wake word" in Home Assistant stores every slot as empty ([None, None]). Upstream's load_wake_models falls back
    to --wake-model whenever it loads nothing, and that fallback is saved, so every restart or update turned the wake word on
    again. Stored slots that are all empty therefore load nothing; an empty list (new preferences, or one that asks for the
    default) still gets the default, as does a stored word that is no longer there.
    """
    if stored and all(word is None for word in stored):
        _LOGGER.info("No wake word is chosen in the preferences: listening for none")
        return {}, [], False
    return load_wake_models(
        available_wake_words,
        [word for word in active_wake_word_ids if word is not None],
        first_default_wake_word_id=first_default_wake_word_id,
        second_default_wake_word_id=second_default_wake_word_id,
    )


# -----------------------------------------------------------------------------


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--name",
        help="Real name for the device",
    )
    parser.add_argument(
        "--audio-input-device",
        help="Name (or a part of it) of the audio input device, see --list-input-devices. Microphones are searched first, then monitor sources. "
        "Without it, the default input of the audio server is used, or the first microphone if the default input is a monitor source",
    )
    parser.add_argument(
        "--audio-input-command",
        type=Path,
        help=(
            "Executable that emits mono 16 kHz S16LE microphone PCM on stdout"
        ),
    )
    parser.add_argument(
        "--list-input-devices",
        action="store_true",
        help="List audio input devices (microphones and monitor sources separately) and exit",
    )
    parser.add_argument(
        "--audio-input-block-size",
        type=int,
        default=1024,
    )
    parser.add_argument(
        "--audio-output-device",
        default="pulse",
        help="Name for the audio output device, use a pulse/... name (see --list-output-devices)",
    )
    parser.add_argument(
        "--music-output-device",
        help="mpv name for the music/media output device (defaults to --audio-output-device)",
    )
    # BISCUIT: no --enable-volume-hardware-sync (v2.2.1, #726): the volume is the device's master (biscuit-audio), the
    # sink is the device's shared output, and the mpv players stay at unity (entity.py _set_output_volume).
    parser.add_argument(
        "--mpv-player-duck-mode",
        default="duck",
        choices=("duck", "pause"),
        help="What the music player does while the assistant talks, an announcement plays or a timer rings: "
        "duck lowers the volume to 50 %%, pause pauses the music and resumes it afterwards (default: %(default)s)",
    )
    parser.add_argument(
        "--enable-sendspin-bridge",
        type=int,
        default=1,
        choices=(0, 1),
        help="1 controls a Sendspin player (sendspin-cli, e.g. the Music Assistant Local Audio add-on) through its control socket: "
        "ducking, media player state, play/pause/stop, volume and mute. 0 turns it off (default: %(default)s)",
    )
    parser.add_argument(
        "--sendspin-control-dir",
        default="/run/sendspin-cli/socket",
        help="Directory that holds control.sock, the control socket of the Sendspin player. Nothing is controlled through the socket while it does not exist " "(default: %(default)s)",
    )
    parser.add_argument(
        "--sendspin-player-duck-mode",
        default="pulse",
        choices=("pulse", "stop", "duck"),
        help="What happens to the Sendspin player while the assistant talks, an announcement plays or a timer rings: pulse lowers its sound stream "
        "in PulseAudio/PipeWire to 50 %% (the Local Audio add-on passes this on to its Sendspin group), stop stops it and starts it again afterwards, duck lowers the volume of the whole "
        "Sendspin group to 50 %% (default: %(default)s)",
    )
    parser.add_argument(
        "--list-output-devices",
        action="store_true",
        help="List audio output devices and exit",
    )
    parser.add_argument(
        "--mic-volume",
        type=int,
        default=None,
        choices=list(range(101)),
        help="Microphone volume level (0 to 100), overrides the stored value on every start. If not given, the stored value is used, or 100 if none is stored",
    )
    parser.add_argument("--mic-auto-gain", type=int, default=0, choices=list(range(32)))
    parser.add_argument("--mic-noise-suppression", type=int, default=0, choices=(0, 1, 2, 3, 4))
    parser.add_argument(
        "--processed-mic-profile",
        help=(
            "Name of the hardware/DSP microphone profile feeding LVA. When set, "
            "LVA keeps the input byte-transparent (100%% volume, no WebRTC AGC or "
            "noise suppression) and hides those obsolete post-DSP controls."
        ),
    )
    parser.add_argument(
        "--wake-input-gain-db",
        type=float,
        default=0.0,
        help=(
            "Fixed gain applied only to wake/stop-model feature extraction. "
            "Command audio sent to Home Assistant remains byte-transparent."
        ),
    )
    parser.add_argument(
        "--wake-input-agc",
        action="store_true",
        help=(
            "Normalise the wake/stop-model input level instead of applying a "
            "fixed gain. Slow by design (see WakeInputAgc). Command audio sent "
            "to Home Assistant remains byte-transparent either way."
        ),
    )
    parser.add_argument(
        "--wake-agc-target-dbfs",
        type=float,
        default=-12.0,
        help="Peak level the wake-input AGC aims for (default: -12 dBFS).",
    )
    parser.add_argument(
        "--wake-agc-max-gain-db",
        type=float,
        default=36.0,
        help="Upper bound on wake-input AGC gain (default: 36 dB).",
    )
    parser.add_argument(
        "--wake-agc-noise-ceiling-dbfs",
        type=float,
        default=-38.0,
        help=(
            "Do not amplify a room past this noise-floor level, so a quiet "
            "room is not lifted until its own floor reaches the model."
        ),
    )
    parser.add_argument(
        "--audio-input-channels",
        type=int,
        default=1,
        choices=(1, 2),
        help="Number of mic channels to capture (1=mono, 2=mic + AEC reference channel); what is streamed to Home Assistant does not depend on it",
    )
    parser.add_argument(
        "--wake-word-root-dir",
        default=_WAKEWORDS_DIR,
        help="Root directory of the wake word layout: <origin>/<engine> with origin internal, downloaded or custom and engine microwakeword or openwakeword",
    )
    parser.add_argument(
        "--wake-word-dir",
        default=None,
        help="Removed and ignored, use --wake-word-root-dir",
    )
    parser.add_argument(
        "--download-dir",
        default=None,
        help="Removed and ignored, downloaded wake words are stored in <--wake-word-root-dir>/downloaded",
    )
    parser.add_argument(
        "--wake-model",
        default="okay_nabu",
        help="File name of the first active wake model",
    )
    parser.add_argument(
        "--wake-model-2",
        default="",
        help="File name of the second active wake model, used only when no wake words are stored yet (empty = no second wake word)",
    )
    parser.add_argument(
        "--stop-model",
        default="stop",
        help="File name of the stop model",
    )
    parser.add_argument(
        "--refractory-seconds",
        default=0.0,
        type=float,
        help="Seconds after an accepted wake word during which further detections are blocked (0 = off)",
    )
    parser.add_argument(
        "--continue-conversation-delay",
        type=float,
        default=0.5,
        help="Seconds to wait after TTS finishes before opening the mic for continued conversation (default: 0.5)",
    )
    parser.add_argument(
        "--wakeup-sound",
        default=str(_SOUNDS_DIR / "wake_word_triggered.flac"),
        help="Directory and file name for wake sound (when you say the wake word)",
    )
    parser.add_argument(
        "--start-listening-sound",
        default=str(_SOUNDS_DIR / "start_listening_button.flac"),
        help="Directory and file name and sound for start listening button (when you press button to talk)",
    )
    parser.add_argument(
        "--timer-finished-sound",
        default=str(_SOUNDS_DIR / "timer_finished.flac"),
        help="Directory and file name for timer finished sound",
    )
    parser.add_argument(
        "--processing-sound",
        default=str(_SOUNDS_DIR / "processing.wav"),
        help="Short sound to play while assistant is processing (thinking)",
    )
    parser.add_argument(
        "--mute-sound",
        default=str(_SOUNDS_DIR / "mute_switch_on.flac"),
        help="Sound to play when muting the assistant",
    )
    parser.add_argument(
        "--unmute-sound",
        default=str(_SOUNDS_DIR / "mute_switch_off.flac"),
        help="Sound to play when unmuting the assistant",
    )
    parser.add_argument(
        "--pipeline-ended-sound",
        default=str(_SOUNDS_DIR / "pipeline_ended_low.flac"),
        help="Sound to play when the voice pipeline ends without a response (e.g. no speech detected)",
    )
    parser.add_argument(
        "--continue-conversation-sound",
        default=str(_SOUNDS_DIR / "wake_word_triggered.flac"),
        help="Sound to play when the microphone re-opens for a follow-up question, if enabled with --enable-continue-conversation-sound 1",
    )
    parser.add_argument(
        "--button-double-press-sound",
        default=str(_SOUNDS_DIR / "button_double_press.flac"),
        help="Sound to play for button double press",
    )
    parser.add_argument(
        "--button-triple-press-sound",
        default=str(_SOUNDS_DIR / "button_triple_press.flac"),
        help="Sound to play for button triple press",
    )
    parser.add_argument(
        "--button-long-press-sound",
        default=str(_SOUNDS_DIR / "button_long_press.flac"),
        help="Sound to play for button long press",
    )
    parser.add_argument(
        "--preferences-file",
        default=_REPO_DIR / "preferences.json",
        help="Directory and file name for the preferences JSON file",
    )
    parser.add_argument(
        "--host",
        help="Optional host IP address to bind to (default: auto-detected by network interface)",
    )
    parser.add_argument(
        "--network-interface",
        help="Network interface the application listens on (default: auto-detected by gateway)",
    )
    parser.add_argument(
        "--bind-interface",
        default=None,
        help="Answer API connections only when they arrive on this interface (default: any interface)",
    )
    # BISCUIT (v1.1): what the init script's VA_BIND_IFACE=any means.
    parser.add_argument(
        "--listen-all-addresses",
        action="store_true",
        help="Listen on every IPv4 address of the device, not only the network interface's; "
        "mDNS still announces the interface's address",
    )
    parser.add_argument(
        "--mac-address",
        help="MAC address the device is known by in Home Assistant, e.g. 02:00:00:00:00:01 "
        "(default: the network interface's). Set it to keep one identity across interfaces, "
        "or to run several instances on one machine",
    )
    # Note that default port is also set in docker-entrypoint.sh
    parser.add_argument(
        "--port",
        type=int,
        default=6053,
        help="Port the application is listening on (default: 6053)",
    )
    # BISCUIT (N-1): encrypted clients beside plain ones; the key is only read (load_api_encryption).
    parser.add_argument(
        "--enable-encryption",
        action="store_true",
        help="Also serve encrypted (Noise) clients, with the key from --encryption-key-file; plain clients are still served unless --require-encryption is given",
    )
    parser.add_argument(
        "--encryption-key-file",
        help="File holding the encryption key: the base64 text of 32 bytes and one line end, as the settings page writes it. Default: encryption.key next to the preferences file. Only read, never created: without a usable key no encrypted client is served",
    )
    parser.add_argument(
        "--require-encryption",
        action="store_true",
        help="Refuse plain (unencrypted) clients; without a usable key every client is then refused",
    )
    parser.add_argument(
        "--enable-thinking-sound",
        action="store_true",
        help="Enable thinking sound on startup",
    )
    parser.add_argument(
        "--enable-continue-conversation-sound",
        type=int,
        default=0,
        choices=(0, 1),
        help="1 plays --continue-conversation-sound when the microphone re-opens for a follow-up question, 0 does not (default: %(default)s)",
    )
    parser.add_argument(
        "--voice-pipeline",
        default=None,
        choices=("standard", "second_verification", "incubator"),
        help=(
            "Sets the select 'Voice pipeline' at startup and stores it. second_verification only runs while Home Assistant asks "
            "for wake word audio, incubator is a placeholder; otherwise the standard pipeline runs. "
            "Not set: the stored value is kept (standard until changed)"
        ),
    )
    # ------------------------------------------------------------------
    # Peripheral API (LEDs, buttons, HAT boards)
    # ------------------------------------------------------------------
    parser.add_argument(
        "--peripheral-volume-step",
        type=float,
        default=PeripheralAPIServer.DEFAULT_VOLUME_STEP,
        metavar="STEP",
        help="Volume change per button press, 0.0–1.0 (default: %(default)s)",
    )
    parser.add_argument(
        "--enable-remote-unmute",
        type=int,
        choices=(0, 1),
        default=1,
        help="1: Home Assistant can mute and unmute, like a peripheral (default: %(default)s). 0: only a peripheral can unmute; Home Assistant only shows the mute state.",
    )
    parser.add_argument(
        "--disable-peripheral-api",
        action="store_true",
        help="Disable the root-only Unix peripheral API (/run/biscuit-peripheral/control.sock)",
    )
    parser.add_argument(
        "--enable-zeroconf",
        type=int,
        choices=(0, 1),
        default=1,
        help="Announce LVA via mDNS (default: %(default)s). Set 0 to not announce it: Home Assistant then no longer discovers it automatically, add it manually with the host IP address and --port.",
    )
    parser.add_argument(
        "--peripheral-startup-wait",
        type=float,
        default=20.0,
        metavar="SECONDS",
        help="Longest wait for a peripheral to send registrations_done before the ESPHome API is served (default: %(default)s; set 0 to skip). Connections made meanwhile wait in the kernel's backlog.",
    )
    # ------------------------------------------------------------------
    parser.add_argument(
        "--timer-max-ring-seconds",
        type=float,
        default=900.0,  # 15 minutes
        help="Seconds before a ringing timer auto-stops, 0 = ring until stopped (default: 900)",
    )
    # BISCUIT: the run watchdog (satellite.py, DEFAULT_RUN_STALL_S).
    parser.add_argument(
        "--run-stall-seconds",
        type=float,
        default=120.0,
        help="End a voice run that has had no step (an event from Home Assistant, the reply playing) for this many seconds, "
        "so the wake word works again; a ringing timer or a reply still playing is never ended (default: %(default)s; 0 = off)",
    )
    parser.add_argument(
        "--listen-during-wake-sound",
        action="store_true",
        help="Start listening immediately after wake word detection, without waiting for the wake sound to finish",
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="Add this to enable debug logging",
    )
    parser.add_argument(
        "--colored-debug",
        action="store_true",
        help="Add this to enable colored debug logging",
    )
    parser.add_argument(
        "--output-only",
        action="store_true",
        help="Enable output only mode. The microphone is optional: without one, LVA runs without recording (no wake word, no stop word)",
    )
    args = parser.parse_args()
    if args.pipeline_ended_sound and os.path.realpath(args.pipeline_ended_sound) == os.path.realpath(_SILENCE_FILE):
        args.pipeline_ended_sound = ""

    if not -24.0 <= args.wake_input_gain_db <= 24.0:
        parser.error("--wake-input-gain-db must be between -24 and +24 dB")

    if not -40.0 <= args.wake_agc_target_dbfs <= 0.0:
        parser.error("--wake-agc-target-dbfs must be between -40 and 0 dBFS")
    if not 0.0 <= args.wake_agc_max_gain_db <= 60.0:
        parser.error("--wake-agc-max-gain-db must be between 0 and 60 dB")
    if not -80.0 <= args.wake_agc_noise_ceiling_dbfs <= 0.0:
        parser.error("--wake-agc-noise-ceiling-dbfs must be between -80 and 0 dBFS")
    if args.wake_input_agc and args.wake_input_gain_db:
        parser.error(
            "--wake-input-agc replaces --wake-input-gain-db; pass only one"
        )
    if not (math.isfinite(args.run_stall_seconds) and args.run_stall_seconds >= 0.0):
        parser.error("--run-stall-seconds must be 0 (off) or a number of seconds")

    if args.colored_debug:
        args.debug = True
        _setup_logging(args)
    elif args.debug:
        logging.basicConfig(level=logging.DEBUG, format=_LOG_FORMAT, datefmt=_LOG_DATE_FORMAT)
    else:
        logging.basicConfig(level=logging.INFO, format=_LOG_FORMAT, datefmt=_LOG_DATE_FORMAT)

    _LOGGER.debug(args)
    if args.list_input_devices:
        print("Audio Input devices:")
        print("=" * 13)
        for line in input_device_lines(split_input_devices(sc.all_microphones(include_loopback=True))):
            print(line)
        return

    if args.list_output_devices:
        from mpv import MPV

        output_devices = list_output_devices(MPV).devices
        if output_devices is None:
            sys.exit(1)
        print("Audio output devices:")
        print("=" * 14)

        for speaker in output_devices:
            print(speaker["name"] + ":", speaker["description"])
        return

    # Resolve network interface for mac-address detection
    if not args.network_interface:
        _LOGGER.info("No network interface specified, try to detect default interface")
        network_interface = get_default_interface()
        _LOGGER.info("Default interface detected: %s", network_interface)
    else:
        _LOGGER.info("Network interface specified")
        network_interface = args.network_interface
        _LOGGER.info("Using network interface: %s", network_interface)

    # Resolve ip_address where the application will be listening
    if not args.host:
        _LOGGER.info("No host (ip-address) specified, try to detect IP-Address")
        host_ip_address = get_default_ipv4(network_interface)
        _LOGGER.info("IP-Address detected: %s", host_ip_address)
    else:
        _LOGGER.info("Custom Host specified")
        _LOGGER.info("Using host: %s", args.host)
        host_ip_address = args.host

    # Resolve mac
    try:
        mac_address = resolve_mac_address(args.mac_address, network_interface)
    except ValueError as err:
        _LOGGER.error("%s, app stopped.", err)
        sys.exit(1)
    if args.mac_address:
        _LOGGER.info("Using custom MAC address: %s", mac_address)
    mac_address_clean = mac_address.replace(":", "").lower()

    # Resolve name
    if not args.name:
        _LOGGER.info("No friendly name specified, try to autogenerate name")
        friendly_name = f"LVA - {mac_address_clean}"
        _LOGGER.info("Friendly name autogenerated: %s", friendly_name)
    else:
        _LOGGER.info("Friendly name specified")
        _LOGGER.info("Using custom friendly name: %s", args.name)
        friendly_name = args.name

    device_name = f"lva-{mac_address_clean}"

    # Resolve and check the preferences and encryption key paths
    preferences_path = Path(args.preferences_file)
    key_path = encryption_key_path(args.encryption_key_file, preferences_path)

    path_errors = check_paths(
        required_paths(
            preferences_path=preferences_path,
            # BISCUIT (N-1): the key file is not checked here (upstream's check would stop the
            # start over it, or make its directory); read_encryption_key checks it and never stops.
            encryption_enabled=False,
            encryption_key_path=key_path,
        )
    )
    if path_errors:
        log_path_errors(path_errors)
        _LOGGER.error("Cannot use the preferences or encryption key file, app stopped.")
        sys.exit(1)

    # Resolve encryption key
    # BISCUIT (N-1): only read, never made; plain clients beside encrypted ones unless required.
    noise_psk = load_api_encryption(args.enable_encryption, args.require_encryption, key_path)

    _LOGGER.info("Device name: %s", device_name)

    # Resolve version
    version = get_version()
    _LOGGER.info("Version: %s", version)
    # BISCUIT: --peripheral-startup-wait is the port's wait for registrations_done, not a removed option.
    warn_about_removed_options(args.wake_word_dir, args.download_dir)

    # Resolve esphome version
    esphome_version = get_esphome_version()
    _LOGGER.info("ESPHome api version: %s", esphome_version)

    build = device_build()
    print(f"Device build: {build}")

    # Resolve microphone
    if args.audio_input_command is not None:
        if args.audio_input_device is not None:
            parser.error("use only one of --audio-input-command/--audio-input-device")
        mic = CommandMicrophone(args.audio_input_command)
    elif args.audio_input_device is not None:
        try:
            args.audio_input_device = int(args.audio_input_device)
        except ValueError:
            pass

        mic = find_input_device(args.audio_input_device, sc.get_microphone, required=not args.output_only)
    else:
        mic = select_default_microphone(_default_input(), split_input_devices(sc.all_microphones(include_loopback=True)), required=not args.output_only)
    if mic is None and not args.output_only:
        _exit_with_input_devices()

    # Validate output devices, mpv silently accepts unknown names
    _check_output_devices([device for device in (args.audio_output_device, args.music_output_device) if device])

    # Load available wake words
    # BISCUIT: every stored downloaded wake word passes the download's own check first (load_checked_wake_words); a refused one is
    # skipped with a warning, as v1.0's start-up did, instead of being loaded unchecked or stopping the start.
    wake_word_root = Path(args.wake_word_root_dir)
    loaded_wake_words = load_checked_wake_words(wake_word_root, args.stop_model)
    if loaded_wake_words is None:
        _LOGGER.error("Cannot use the wake word directories below %s, app stopped.", wake_word_root)
        sys.exit(1)

    available_wake_words = loaded_wake_words.available

    # Load preferences
    if preferences_path.exists():
        _LOGGER.debug("Loading preferences: %s", preferences_path)
        with open(preferences_path, "r", encoding="utf-8") as preferences_file:
            preferences_dict = json.load(preferences_file)
            preferences = Preferences.from_dict(preferences_dict)
    else:
        _LOGGER.info("No preferences file found, creating it with the defaults: %s", preferences_path)
        preferences = Preferences()
        preferences.save(preferences_path)

    migrated_preferences = migrate_preferences(preferences, available_wake_words)
    if migrated_preferences != preferences:
        preferences = migrated_preferences
        preferences.save(preferences_path)

    # BISCUIT: v1.1's one-time move from a stored Alexa to the default wake word (apply_wake_default_v11).
    preferences = apply_wake_default_v11(preferences, preferences_path, available_wake_words, args.wake_model)

    # Load volume from preferences on startup, and ensure it's between 0.0 and 1.0
    initial_volume = preferences.volume if preferences.volume is not None else 1.0
    initial_volume = max(0.0, min(1.0, float(initial_volume)))
    preferences.volume = initial_volume

    # Load button-lock state from preferences on startup. This must happen
    # before ServerState is constructed (and therefore before the peripheral
    # WebSocket server can accept any connection), because the very first
    # snapshot sent to a (re)connecting peripheral must already reflect the
    # persisted value — peripherals only learn the lock state from that
    # snapshot or a later button_lock_changed event, and nothing re-sends
    # a corrected snapshot after the fact.
    initial_button_controls_locked = bool(preferences.button_controls_locked)

    if args.enable_thinking_sound:
        preferences.thinking_sound = 1

    preferences.voice_pipeline = stored_pipeline_choice(preferences.voice_pipeline, args.voice_pipeline).value

    preferences_changed = False
    if args.processed_mic_profile:
        # Biscuit's microphone source is already the complete device AFE: codec
        # PGA, factory calibration, high-pass/filterbank, AEC, fixed/adaptive
        # beams, selection, and stock's +7.2 dB output stage. Applying LVA's
        # legacy WebRTC gain/noise layer after that is both non-stock and harmful
        # to the model's calibrated input distribution. Profile the boundary so
        # future device-chain revisions can migrate old preferences explicitly.
        processed_defaults = (0, 0, 100)
        current_processed = (
            preferences.mic_auto_gain,
            preferences.mic_noise_suppression,
            preferences.mic_volume,
        )
        if current_processed != processed_defaults:
            _LOGGER.warning(
                "Resetting legacy LVA microphone processing for profile %s: %s -> %s",
                args.processed_mic_profile,
                current_processed,
                processed_defaults,
            )
            preferences.mic_auto_gain = 0
            preferences.mic_noise_suppression = 0
            preferences.mic_volume = 100
            preferences_changed = True
        if preferences.mic_input_profile != args.processed_mic_profile:
            preferences.mic_input_profile = args.processed_mic_profile
            preferences_changed = True

    if preferences.mic_auto_gain or preferences.mic_noise_suppression:
        try:
            import webrtc_noise_gain  # type: ignore[import-untyped] # noqa: F401
        except ImportError:
            _LOGGER.exception("Extras for webrtc are not installed")
            sys.exit(1)

    if (not args.processed_mic_profile) and (args.mic_volume is not None):
        preferences.mic_volume = args.mic_volume
    if (not args.processed_mic_profile) and (args.mic_auto_gain > 0):
        preferences.mic_auto_gain = args.mic_auto_gain

    if (not args.processed_mic_profile) and (args.mic_noise_suppression > 0):
        preferences.mic_noise_suppression = args.mic_noise_suppression

    stored_wake_word_ids = wake_word_ids_for_selections(preferences.active_wake_words, available_wake_words)
    active_wake_word_ids = replace_hidden_wake_words(stored_wake_word_ids, available_wake_words)
    if active_wake_word_ids != stored_wake_word_ids:
        preferences.active_wake_words = wake_word_selections_for_ids(active_wake_word_ids, available_wake_words)
        preferences.save(preferences_path)

    # Load wake/stop models
    # BISCUIT: a wake word switched off in Home Assistant stays off (load_startup_wake_models).
    wake_models, wake_word_slots, default_wake_words_loaded = load_startup_wake_models(
        preferences.active_wake_words,
        active_wake_word_ids,
        available_wake_words,
        first_default_wake_word_id=args.wake_model,
        second_default_wake_word_id=args.wake_model_2,
    )

    if default_wake_words_loaded:
        preferences.default_wake_words_pending = True

    # TODO: allow openWakeWord for "stop"
    stop_model = load_stop_model(list(reversed(loaded_wake_words.dirs)), args.stop_model)
    assert stop_model is not None

    # Sensitivities come from the preferences; missing ones are taken from the model files and stored
    initial_threshold = initial_stop_word_threshold(preferences.stop_word_sensitivity, stop_model.probability_cutoff)
    wake_word_layout: List[Optional[str]] = list(wake_word_slots) if default_wake_words_loaded else active_wake_word_ids
    first_sensitivity, second_sensitivity = stored_slot_sensitivities(
        active_wake_word_ids,
        wake_word_layout,
        available_wake_words,
        first_sensitivity=preferences.wake_word_1_sensitivity,
        second_sensitivity=preferences.wake_word_2_sensitivity,
    )
    sensitivities = (initial_threshold, first_sensitivity, second_sensitivity)
    if sensitivities != (preferences.stop_word_sensitivity, preferences.wake_word_1_sensitivity, preferences.wake_word_2_sensitivity):
        preferences.stop_word_sensitivity, preferences.wake_word_1_sensitivity, preferences.wake_word_2_sensitivity = sensitivities
        preferences.save(preferences_path)

    sendspin_player, sendspin_stream_ducker = create_sendspin_player(args.enable_sendspin_bridge == 1, args.sendspin_control_dir, args.sendspin_player_duck_mode, preferences)

    state = ServerState(
        name=device_name,
        friendly_name=friendly_name,
        network_interface=network_interface,
        mac_address=mac_address,
        ip_address=host_ip_address,
        version=version,
        esphome_version=esphome_version,
        entities=[],
        available_wake_words=available_wake_words,
        wake_words=wake_models,
        active_wake_words=set(wake_word_slots),
        stop_word=stop_model,
        music_player=MpvMediaPlayer(device=args.music_output_device or args.audio_output_device, name="music", duck_mode=args.mpv_player_duck_mode),
        tts_player=MpvMediaPlayer(device=args.audio_output_device, name="tts"),
        alarm_player=MpvMediaPlayer(device=args.audio_output_device, name="alarm"),
        sendspin_player=sendspin_player,
        # BISCUIT: no system_volume (#726 not taken): the volume is the device's master, see entity.py _set_output_volume.
        wakeup_sound=args.wakeup_sound,
        start_listening_sound=args.start_listening_sound,
        timer_finished_sound=args.timer_finished_sound,
        processing_sound=args.processing_sound,
        mute_sound=args.mute_sound,
        noise_psk=noise_psk,
        unmute_sound=args.unmute_sound,
        pipeline_ended_sound=args.pipeline_ended_sound,
        button_double_press_sound=args.button_double_press_sound,
        button_triple_press_sound=args.button_triple_press_sound,
        button_long_press_sound=args.button_long_press_sound,
        continue_conversation_sound=args.continue_conversation_sound,
        continue_conversation_sound_enabled=args.enable_continue_conversation_sound == 1,
        preferences=preferences,
        preferences_path=preferences_path,
        timers=TimerList.from_dicts(preferences.timers),
        refractory_seconds=args.refractory_seconds,
        continue_conversation_delay=args.continue_conversation_delay,
        output_only=args.output_only,
        wake_word_root=wake_word_root,
        volume=initial_volume,
        stop_word_threshold=initial_threshold,
        button_controls_locked=initial_button_controls_locked,
        voice_pipeline=preferences.voice_pipeline,
        remote_unmute_enabled=args.enable_remote_unmute == 1,
        mic_volume=preferences.mic_volume,
        mic_auto_gain=preferences.mic_auto_gain,
        mic_noise_suppression=preferences.mic_noise_suppression,
        audio_input_channels=args.audio_input_channels,
        timer_max_ring_seconds=args.timer_max_ring_seconds,
        listen_during_wake_sound=args.listen_during_wake_sound,
        processed_mic_input=bool(args.processed_mic_profile),
        mic_input_profile=args.processed_mic_profile,
        wake_input_gain=10.0 ** (args.wake_input_gain_db / 20.0),
        wake_input_agc=(
            {
                "target_dbfs": args.wake_agc_target_dbfs,
                "max_gain_db": args.wake_agc_max_gain_db,
                "noise_ceiling_dbfs": args.wake_agc_noise_ceiling_dbfs,
            }
            if args.wake_input_agc
            else None
        ),
    )

    # Not a ServerState field: models.py comes from the venv tarball.
    state.device_build = build
    # BISCUIT: the run watchdog's limit, read by satellite.py (0 = off).
    state.run_stall_seconds = args.run_stall_seconds
    if not args.run_stall_seconds:
        _LOGGER.info("Run watchdog: off (--run-stall-seconds 0)")
    # BISCUIT (N-1): read by satellite.py for the API server: plain clients refused.
    state.require_encryption = args.require_encryption

    if args.wake_input_agc:
        _LOGGER.info(
            "Wake/stop-model input AGC: target %.1f dBFS, max %+.1f dB, "
            "noise ceiling %.1f dBFS (command audio unchanged)",
            args.wake_agc_target_dbfs,
            args.wake_agc_max_gain_db,
            args.wake_agc_noise_ceiling_dbfs,
        )
    elif args.wake_input_gain_db:
        _LOGGER.info(
            "Wake/stop-model input gain: %+.2f dB (command audio unchanged)",
            args.wake_input_gain_db,
        )

    if default_wake_words_loaded:
        # Fallback to the default model was used, save as active wake words
        _LOGGER.debug("Default wake words loaded, saving them in the preferences")
        state.preferences.active_wake_words = wake_word_selections_for_ids(list(wake_word_slots), available_wake_words)
        state.active_wake_words = set(wake_word_slots)
        state.wake_words = wake_models
        state.preferences.save(state.preferences_path)
        state.wake_words_changed = True

    if preferences_changed or args.enable_thinking_sound or args.voice_pipeline is not None or args.mic_volume is not None or args.mic_auto_gain or args.mic_noise_suppression:
        state.save_preferences()

    # biscuit-audio owns the device master volume.  LVA keeps the same value
    # for its ESPHome media-player state, but its mpv outputs (the timer's
    # alarm player too) remain at unity; otherwise a persisted 50% master
    # attenuates twice on restart. Upstream calls apply_startup_volume here.
    state.music_player.set_volume(100)
    state.tts_player.set_volume(100)
    state.alarm_player.set_volume(100)

    # ------------------------------------------------------------------
    # Peripheral API (optional – LEDs, buttons, HAT boards)
    # ------------------------------------------------------------------
    peripheral_api: Optional[PeripheralAPIServer] = None
    if not args.disable_peripheral_api:
        peripheral_api = PeripheralAPIServer(
            volume_step=args.peripheral_volume_step,
        )
        peripheral_api.set_state(state)
        state.peripheral_api = peripheral_api

    # ------------------------------------------------------------------
    # ESPHome TCP server (with retry on EADDRINUSE)
    # ------------------------------------------------------------------
    loop = asyncio.get_running_loop()
    max_attempts = 15
    attempt = 1
    server = None

    # Validate VoiceSatelliteProtocol initialization BEFORE starting server
    # This catches errors like missing imports or broken initialization immediately
    # instead of failing silently only when first client connects
    _LOGGER.debug("Validating VoiceSatelliteProtocol initialization...")
    try:
        # Create test instance to run complete __init__ code path
        test_protocol = VoiceSatelliteProtocol(state)
        # Cleanup state reference
        test_protocol.state.satellite = None
        del test_protocol
        _LOGGER.debug("✅ VoiceSatelliteProtocol validation successful")
    except Exception:
        _LOGGER.critical("❌ FATAL ERROR in VoiceSatelliteProtocol initialization!", exc_info=True)
        _LOGGER.critical("Program will exit immediately - fix the error above first!")
        sys.exit(1)

    # BISCUIT (v1.1): with --listen-all-addresses the listener is on every address and stays there; only the
    # announcement follows the interface's address (announce_address below).
    listen_ip_address = "0.0.0.0" if args.listen_all_addresses else host_ip_address
    while attempt <= max_attempts:
        try:
            # Not serving yet: see the peripheral wait below.
            server = await loop.create_server(
                lambda: VoiceSatelliteProtocol(state),
                sock=listening_socket(listen_ip_address, args.port, args.bind_interface),
                start_serving=False,
            )
            break  # connection successful, exit the loop
        except OSError as err:
            message = err.strerror or str(err)
            if err.errno == errno.EADDRINUSE:
                message = "address already in use"
            if attempt < max_attempts:
                _LOGGER.warning(
                    "Attempt %d/%d failed to bind on address (%s, %s): %s. Retrying in 1 second...",
                    attempt,
                    max_attempts,
                    listen_ip_address,
                    args.port,
                    message,
                )
                await asyncio.sleep(1)
                attempt += 1
            else:
                _LOGGER.exception(
                    "All %d attempts failed to bind on address (%s, %s): %s",
                    max_attempts,
                    listen_ip_address,
                    args.port,
                    message,
                )
                sys.exit(1)

    # ------------------------------------------------------------------
    # Audio processing thread
    # ------------------------------------------------------------------
    process_audio_thread: Optional[threading.Thread] = None
    microphone_watchdog: Optional[asyncio.Task] = None
    if mic is not None:
        microphone_activity = MicrophoneActivity()
        process_audio_thread = threading.Thread(
            target=process_audio,
            args=(state, mic, args.audio_input_block_size, microphone_activity),
            daemon=True,
        )
        process_audio_thread.start()
        microphone_watchdog = loop.create_task(watch_microphone(microphone_activity, mic.name, _exit_without_microphone))

    # Auto discovery (zeroconf, mDNS)
    discovery = await start_discovery(
        enabled=args.enable_zeroconf == 1,
        port=args.port,
        name=state.name,
        mac_address=state.mac_address,
        host_ip_address=host_ip_address,
        encrypted=noise_psk is not None,
    )

    # ------------------------------------------------------------------
    # Start peripheral API and signal "getting started" to peripherals
    # ------------------------------------------------------------------
    if peripheral_api is not None:
        await peripheral_api.start()
        await peripheral_api.emit_event(LVAEvent.ZEROCONF, {"status": "getting_started"})

        # BISCUIT: HA must not enumerate before the peripheral has
        # registered. An entity missing from HA's enumeration is not merely
        # absent - HA DELETES it from its entity registry, and every
        # automation, dashboard card and Assist exposure on it goes with it.
        # That happened at every boot: the old fixed 2 s sleep was shorter
        # than the agent took to connect, and the comment here claimed the
        # server was not yet serving when create_server had already started
        # it. Now it genuinely is not: the socket listens, so HA's connection
        # waits in the kernel backlog, and accepting starts once the agent
        # says registrations_done - or, with no agent (not installed,
        # crashed), after a bounded wait. A late agent's entities then reach
        # HA through one forced reconnect.
        if args.peripheral_startup_wait > 0:
            _LOGGER.info(
                "Holding the ESPHome API until the peripheral has registered (at most %.0fs)",
                args.peripheral_startup_wait,
            )
            started = time.monotonic()
            if await peripheral_api.wait_for_registrations(args.peripheral_startup_wait):
                _LOGGER.info("Peripheral registered in %.1fs", time.monotonic() - started)
            else:
                _LOGGER.warning(
                    "No peripheral registered within %.0fs; serving without its entities",
                    args.peripheral_startup_wait,
                )

    countdown = loop.create_task(state.timer_alarm.run_countdown())
    sendspin_stream_ducking = start_sendspin_bridge(state, sendspin_stream_ducker)

    async def announce_address(ip_address: str) -> None:
        """BISCUIT (v1.1): with --listen-all-addresses, a new interface address moves the announcement only."""
        state.ip_address = ip_address
        if discovery is not None:
            await discovery.update_address(ip_address)
        _LOGGER.info("Announcing %s; the ESPHome server listens on every address", ip_address)

    endpoint = EsphomeEndpoint(
        state=state,
        bound_ip=host_ip_address,
        server=server,  # type: ignore[arg-type]
        discovery=discovery,
        # BISCUIT: the same listening socket as at start, so --bind-interface still holds.
        listen=lambda ip_address: loop.create_server(lambda: VoiceSatelliteProtocol(state), sock=listening_socket(ip_address, args.port, args.bind_interface)),
    )

    try:
        # BISCUIT: created with start_serving=False; follow_interface_address() does not start it.
        await server.start_serving()  # type: ignore[union-attr]
        _LOGGER.info("Server started (host=%s, port=%s)", listen_ip_address, args.port)
        if network_interface and not args.host:
            await follow_interface_address(
                interface=network_interface,
                bound_ip=host_ip_address,
                client_disconnected=state.client_disconnected,
                apply=announce_address if args.listen_all_addresses else endpoint.apply,
            )
        else:
            await server.serve_forever()  # type: ignore[union-attr]
    except KeyboardInterrupt:
        pass
    finally:
        if microphone_watchdog is not None:
            microphone_watchdog.cancel()
        countdown.cancel()
        if sendspin_stream_ducking is not None:
            sendspin_stream_ducking.cancel()
        await endpoint.close()
        if process_audio_thread is not None:
            process_audio_thread.join()
        if peripheral_api is not None:
            await peripheral_api.stop()

    _LOGGER.debug("Server stopped")


# -----------------------------------------------------------------------------
def _check_output_devices(devices: List[str]) -> None:
    """
    Exit with status 1 if mpv does not know one of the output devices. Skips the check with a warning if mpv does not report its devices.
    :param devices: Device names of --audio-output-device and --music-output-device that are set.
    """
    if not devices:
        return
    from mpv import MPV

    output_devices = list_output_devices(MPV).devices
    if output_devices is None:
        _LOGGER.warning("Cannot check the audio output devices %s, starting without the check", devices)
        return
    for device in devices:
        if not output_device_exists(device, output_devices):
            _LOGGER.error("Audio output device %r not found.", device)
            _LOGGER.error("Available output devices:")
            for idx, speaker in enumerate(output_devices):
                _LOGGER.error("  [%d] %s: %s", idx, speaker["name"], speaker["description"])
            sys.exit(1)


def _setup_logging(args: argparse.Namespace) -> None:
    COLORS = {
        logging.DEBUG: "\033[36m",
        logging.INFO: "\033[32m",
        logging.WARNING: "\033[33m",
        logging.ERROR: "\033[31m",
        logging.CRITICAL: "\033[35m",
    }
    RESET = "\033[0m"

    original_format = logging.Formatter.format

    def colored_format(self, record: logging.LogRecord) -> str:
        color = COLORS.get(record.levelno, RESET)
        return f"{color}{original_format(self, record)}{RESET}"

    logging.Formatter.format = colored_format  # type: ignore

    handler = logging.StreamHandler()
    handler.setFormatter(
        logging.Formatter(
            fmt="%(asctime)s.%(msecs)03d %(levelname)s %(name)s: %(message)s",
            datefmt="%H:%M:%S",
        )
    )
    logging.basicConfig(
        level=logging.DEBUG if args.debug else logging.INFO,
        handlers=[handler],
    )


# -----------------------------------------------------------------------------


class WakeInputAgc:
    """Slow level normaliser for the wake/stop model input only.

    The deployed microWakeWord model is strongly level dependent: on the
    retained paired captures the same audio scores 2-3 of 6 at the level the
    AFE actually delivers and 5-6 of 6 once its peak reaches roughly -20 to
    -12 dBFS, with background false accepts unchanged at zero. A single fixed
    gain cannot cover that, because the delivered level moves by 20 dB or more
    between a near talker and a far one in a noisy room.

    It must be slow. A fast AGC measurably makes things worse -- it moves
    within a single "Alexa" and distorts the envelope the model keys on, which
    scored 1 of 6 against 3 of 6 for a plain fixed gain. The defaults here move
    at 1 dB/s upward and 3 dB/s downward, so the gain is effectively constant
    across any one utterance and only tracks the room.

    A noise-floor ceiling stops a quiet room from being amplified until its own
    noise reaches the model. Command audio sent to Home Assistant never passes
    through this; only the feature extractors see it.
    """

    def __init__(
        self,
        target_dbfs: float = -12.0,
        max_gain_db: float = 36.0,
        min_gain_db: float = 0.0,
        noise_ceiling_dbfs: float = -38.0,
        env_release_s: float = 20.0,
        rise_db_s: float = 1.0,
        fall_db_s: float = 3.0,
        rate: int = 16000,
    ) -> None:
        self.target = (10.0 ** (target_dbfs / 20.0)) * 32768.0
        self.ceiling = (10.0 ** (noise_ceiling_dbfs / 20.0)) * 32768.0
        self.max_gain_db = max_gain_db
        self.min_gain_db = min_gain_db
        self.env_release_s = env_release_s
        self.rise_db_s = rise_db_s
        self.fall_db_s = fall_db_s
        self.rate = rate
        self.env = 0.0
        self.noise = 1e-6
        self.gain_db = min_gain_db
        # Slewing up from 0 dB at 1 dB/s would leave the wake model starved
        # for half a minute after every restart, so the first chunk seeds the
        # gain outright and the slew limits only apply from then on.
        self.primed = False

    def process(self, chunk: bytes) -> bytes:
        samples = np.frombuffer(chunk, dtype="<i2")
        if samples.size == 0:
            return chunk
        dt = samples.size / float(self.rate)
        peak = float(np.max(np.abs(samples.astype(np.int32))))
        rms = float(np.sqrt(np.mean(samples.astype(np.float64) ** 2))) + 1e-9

        self.env = max(peak, self.env * math.exp(-dt / self.env_release_s))
        # Slow-rising, fast-falling floor: it must follow a room getting
        # quieter at once, but never chase speech upward.
        if rms < self.noise:
            self.noise = rms
        else:
            self.noise = min(rms, self.noise * math.exp(dt / self.env_release_s))

        want = 20.0 * math.log10(self.target / max(self.env, 1e-6))
        cap = 20.0 * math.log10(max(self.ceiling / max(self.noise, 1e-6), 1e-6))
        want = min(want, cap, self.max_gain_db)
        want = max(want, self.min_gain_db)

        if self.primed:
            step = (self.rise_db_s if want > self.gain_db else self.fall_db_s) * dt
            self.gain_db += max(-step, min(step, want - self.gain_db))
        else:
            self.gain_db = want
            self.primed = True

        if abs(self.gain_db) < 0.05:
            return chunk
        scaled = np.clip(
            np.rint(samples.astype(np.float32) * (10.0 ** (self.gain_db / 20.0))),
            -32768.0,
            32767.0,
        ).astype("<i2")
        return scaled.tobytes()


def process_audio(state: ServerState, mic, block_size: int, microphone_activity: MicrophoneActivity):
    """
    Process audio chunks from the microphone.
    :param state: Shared server state.
    :param mic: soundcard microphone to record from.
    :param block_size: Frames per recorded block.
    :param microphone_activity: Receives every wait for the microphone, for the microphone watchdog.
    """
    _qualification_v1.claim_realtime()
    n_channels = state.audio_input_channels

    wake_words: List[ActiveWakeWord] = []
    wake_words_refreshed = False
    micro_features: Optional[MicroWakeWordFeatures] = None
    micro_inputs: List[np.ndarray] = []

    oww_features: Optional[OpenWakeWordFeatures] = None
    oww_inputs: List[np.ndarray] = []
    has_oww = False

    last_active: Optional[float] = None
    webrtc: Optional[WebRTCProcessor] = None
    wake_agc: Optional[WakeInputAgc] = None
    if state.wake_input_agc is not None:
        wake_agc = WakeInputAgc(**state.wake_input_agc)
    stop_word_running = False
    wake_word_running = False

    try:
        _LOGGER.debug("Opening audio input device: %s", mic.name)
        with _ReconnectingRecorder(mic, n_channels, block_size, microphone_activity) as mic_in:
            while True:
                if mic_in.supports_record_bytes:
                    # Biscuit's direct device path is already mono S16LE. Keep
                    # its beamformer output byte-exact for both the wake model
                    # and command stream; float round-tripping is unnecessary.
                    channel_chunks = [mic_in.record_bytes(block_size)]
                else:
                    # Shape: (block_size, n_channels) for stereo, (block_size, 1) for mono.
                    raw = mic_in.record(block_size)  # float32, range [-1, 1]
                    mic_vol_scalar = 1.0 if state.processed_mic_input else max(
                        0.1, min(1.0, state.mic_volume / 100.0)
                    )
                    # Build per-channel byte arrays. Channel 0 is the primary
                    # microphone; channel 1 (when present) is the reference.
                    channel_chunks = []
                    for ch in range(n_channels):
                        col = raw[:, ch] if n_channels > 1 else raw.reshape(-1)
                        channel_chunks.append(_float_to_pcm16(col, mic_vol_scalar))

                # The gate opens once a COMPLETE block exists, which is here and
                # not above the read: record_bytes() blocks until the next block
                # arrives, so a stamp taken before it measures the wait for the
                # producer rather than the consumer's response. Measured with it
                # in the wrong place, mean latency came out at 63.96 ms against a
                # 64.0 ms block period - the cadence, exactly, which is what gave
                # the mistake away.
                _gate = _qualification_v1.block_received(block_size / 16.0)

                # Primary channel drives WebRTC and is the byte-transparent
                # command stream sent to Home Assistant.
                audio_chunk = channel_chunks[0]
                # Save raw before any processing
                audio_chunk_unprocessed = channel_chunks[0]
                agc = 0 if state.processed_mic_input else (state.preferences.mic_auto_gain or 0)
                ns = 0 if state.processed_mic_input else (state.preferences.mic_noise_suppression or 0)

                if agc > 0 or ns > 0:
                    if webrtc is None:
                        webrtc = WebRTCProcessor(agc_level=agc, ns_level=ns)
                    else:
                        webrtc.update_settings(agc, ns)
                    audio_chunk = webrtc.process(audio_chunk)
                    if not audio_chunk:
                        _qualification_v1.mic_progress(state, False)
                        _qualification_v1.block_done(_gate)
                        continue

                # The deployed wake model needs a different presentation level
                # from stock's proprietary classifier. Keep that calibration at
                # the model boundary: never raise the AFE/command stream or feed
                # the scaled samples back into AEC. This is a fixed model input
                # mapping, not AGC, and the explicit clip makes overflow safe.
                wake_audio_chunk = audio_chunk
                if wake_agc is not None:
                    wake_audio_chunk = wake_agc.process(audio_chunk)
                elif state.wake_input_gain != 1.0:
                    wake_samples = np.frombuffer(audio_chunk, dtype="<i2").astype(
                        np.float32
                    )
                    wake_samples = np.clip(
                        np.rint(wake_samples * state.wake_input_gain),
                        -32768.0,
                        32767.0,
                    ).astype("<i2")
                    wake_audio_chunk = wake_samples.tobytes()

                # A satellite still in its __init__ has no pipeline yet and is skipped
                satellite = state.satellite if hasattr(state.satellite, "pipeline") else None
                # BISCUIT: the wake words run without Home Assistant too, as on v1.0 (v2.0.0 skips the
                # block here unless a timer rings). A wake then starts no pipeline: the peripheral is
                # told it was heard offline (_wake_without_home_assistant), so the ring can show it.

                # WAKE WORD
                if wake_words_need_refresh(state, wake_words_refreshed):
                    # Update list of wake word models to process
                    state.wake_words_changed = False
                    wake_words = select_active_wake_words(state)
                    wake_words_refreshed = True

                    apply_sensitivities(state, wake_words)
                    has_oww = any(isinstance(word.model, OpenWakeWord) for word in wake_words)

                    # Sync entity states after threshold values were updated
                    if state.satellite is not None:
                        _LOGGER.debug("Updating WebUI entities with new threshold values")

                        # Wake Word 1
                        if state.satellite.state.sensitivity_1_number_entity is not None:
                            _LOGGER.debug("  → Syncing Wake Word 1 entity to value %.3f", state.wake_word_1_threshold)
                            state.satellite.state.sensitivity_1_number_entity.sync_with_state()
                            _LOGGER.debug("  ✅ Wake Word 1 entity now has value %.3f", state.satellite.state.sensitivity_1_number_entity.value)

                        # Wake Word 2
                        if state.satellite.state.sensitivity_2_number_entity is not None:
                            _LOGGER.debug("  → Syncing Wake Word 2 entity to value %.3f", state.wake_word_2_threshold)
                            state.satellite.state.sensitivity_2_number_entity.sync_with_state()
                            _LOGGER.debug("  ✅ Wake Word 2 entity now has value %.3f", state.satellite.state.sensitivity_2_number_entity.value)

                        # Stop Word
                        if state.satellite.state.stop_sensitivity_number_entity is not None:
                            _LOGGER.debug("  → Syncing Stop Word entity to value %.3f", state.stop_word_threshold)
                            state.satellite.state.stop_sensitivity_number_entity.sync_with_state()
                            _LOGGER.debug("  ✅ Stop Word entity now has value %.3f", state.satellite.state.stop_sensitivity_number_entity.value)

                        _LOGGER.debug("All sensitivity entities synced successfully")

                        # Force push new state to connected Home Assistant instance
                        if state.satellite is not None:
                            try:
                                _LOGGER.debug("Pushing updated state values to Home Assistant")
                                for entity in [
                                    state.satellite.state.sensitivity_1_number_entity,
                                    state.satellite.state.sensitivity_2_number_entity,
                                    state.satellite.state.stop_sensitivity_number_entity,
                                ]:
                                    if entity is not None:
                                        state.broadcast([NumberStateResponse(key=entity.key, state=entity.value)])  # type: ignore[attr-defined]
                                        _LOGGER.debug("  → Pushed value %.3f for entity %d", entity.value, entity.key)
                            except Exception as e:
                                _LOGGER.debug("Could not push state (no client connected yet): %s", e)

                    # TODO: Save settings: At this moment settings are only saved when changed in the UI. Means that the default value can change while updating since its not saved in preferences.

                    if micro_features is None:
                        micro_features = MicroWakeWordFeatures()

                    if has_oww and (oww_features is None):
                        oww_features = OpenWakeWordFeatures.from_builtin()

                try:
                    # data=ch0 (after WebRTC gain/noise suppression), data2=ch0 before any WebRTC processing
                    # BISCUIT: under the processed profile both are the same bytes, and data2 is still sent: the
                    # satellite advertises MULTI_CHANNEL_AUDIO, and Home Assistant 2026.12's ESPHome satellite then
                    # streams data2 to a speech-to-text engine that prefers unprocessed audio (an empty data2 would
                    # reach it as b"", not None, and that engine would hear nothing).
                    audio_chunk_2 = audio_chunk_unprocessed
                    if satellite is not None:
                        satellite.pipeline.handle_audio(audio_chunk, audio_chunk_2)

                    assert micro_features is not None
                    micro_inputs.clear()
                    micro_inputs.extend(
                        micro_features.process_streaming(wake_audio_chunk)
                    )

                    detections = []
                    wake_word_running = gate_wake_words(wake_words, oww_features, satellite is not None and satellite.pipeline.active, wake_word_running)
                    if wake_word_running:
                        if has_oww:
                            assert oww_features is not None
                            oww_inputs.clear()
                            oww_inputs.extend(oww_features.process_streaming(wake_audio_chunk))

                        now = time.monotonic()
                        detections, last_active = process_wake_words(state, wake_words, micro_inputs, oww_inputs, last_active, now)
                        for wake_word, detection in detections:
                            if satellite is not None:
                                satellite.pipeline.wakeup(wake_word, detection)
                            else:
                                _wake_without_home_assistant(state, wake_word)

                    stopped, stop_word_running = process_stop_word(state, micro_inputs, stop_word_running)

                    if stopped and state.stop_word_requests.active and not state.muted:
                        _LOGGER.debug("Stop word detected")
                        state.stop_word_requests.handle_detection()
                    _qualification_v1.mic_progress(state, bool(wake_words) and micro_features is not None and (not has_oww or oww_features is not None))
                    # Everything for this block is done: features, every wake
                    # word, the stop word, and any wakeup()/stop() dispatched
                    # above. `dispatched` separates a turn from an idle block.
                    _qualification_v1.block_done(_gate, dispatched=(bool(detections) or stopped))
                except Exception:  # pylint: disable=broad-except
                    _qualification_v1.mic_progress(state, False)
                    _qualification_v1.block_done(_gate)
                    _LOGGER.exception("Unexpected error handling audio")
    except Exception:  # pylint: disable=broad-except
        _LOGGER.exception("Unexpected error processing audio, stopping because no audio can be recorded anymore")
        _exit_without_microphone()


# -----------------------------------------------------------------------------


def _wake_without_home_assistant(state: ServerState, wake_word) -> None:
    """
    BISCUIT: a wake word heard while no Home Assistant holds the voice role (kept from v1.0, 74842da).
    No pipeline starts; the peripheral gets ``wake_word_detected`` with ``offline`` set, so the ring can
    show that the word was heard and that nothing will answer.
    :param state: Server state holding the peripheral API.
    :param wake_word: The detected wake word model.
    """
    wake_word_phrase = wake_word.wake_word  # type: ignore[union-attr]
    _LOGGER.info("Wake word detected while Home Assistant is disconnected: %s", wake_word_phrase)
    peripheral_api = state.peripheral_api
    if peripheral_api is not None:
        peripheral_api.emit_event_sync(LVAEvent.WAKE_WORD_DETECTED, {"wake_word": wake_word_phrase, "offline": True})


def _float_to_pcm16(samples: np.ndarray, scalar: float) -> bytes:
    """
    Scale float samples in [-1, 1] and convert them to little-endian 16-bit PCM bytes.
    :param samples: Float32 samples of a single channel.
    :param scalar: Gain applied before clipping.
    """
    scaled = samples * scalar
    np.clip(scaled, -1.0, 1.0, out=scaled)
    scaled *= 32767.0
    return scaled.astype("<i2").tobytes()


class _ReconnectingRecorder(ReconnectingRecorder):
    """
    BISCUIT: v2.0.0's ReconnectingRecorder (microphone.py), which also hands the device's command capture through whole.
    """

    @property
    def supports_record_bytes(self) -> bool:
        """True when the underlying recorder hands out whole PCM16 blocks (the device's command capture)."""
        return hasattr(self._recorder, "record_bytes")

    def record_bytes(self, frames: int) -> bytes:
        """
        Return one mono S16LE block from a command recorder.
        Deliberately NOT reconnected here, unlike record(): when the capture command ends the
        RuntimeError reaches process_audio(), which takes the whole process down so that
        supervise-daemon restarts the service with a fresh capture chain (the behaviour
        validated on units). Reopening the command in-process would only hide that.
        The wait is reported to the microphone watchdog like every other read.
        :param frames: Number of frames to read.
        """
        self._activity.start_read()
        try:
            return self._recorder.record_bytes(frames)  # type: ignore[no-any-return]
        finally:
            self._activity.finish_read()


def _default_input():
    """Default input of the audio server, or None if it reports none (no input devices, or the default is gone)."""
    try:
        return sc.default_microphone()
    except Exception as err:  # pylint: disable=broad-except
        _LOGGER.debug("The audio server reports no usable default input: %r", err)
        return None


def _exit_with_input_devices() -> NoReturn:
    """Log the available input devices and exit, so that Docker or systemd tries again."""
    _LOGGER.error("Available input devices:")
    for line in input_device_lines(split_input_devices(sc.all_microphones(include_loopback=True))):
        _LOGGER.error("%s", line)
    sys.exit(1)


def _exit_without_microphone() -> None:
    """Exit the whole process at once, so that Docker or systemd restarts it with a working microphone."""
    logging.shutdown()
    os._exit(1)  # pylint: disable=protected-access


def run():
    asyncio.run(main())


if __name__ == "__main__":
    run()
