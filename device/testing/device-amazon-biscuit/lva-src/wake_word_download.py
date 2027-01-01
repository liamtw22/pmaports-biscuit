# SPDX-License-Identifier: Apache-2.0
#
# MODIFIED FILE. This is a changed copy of
# linux_voice_assistant/wake_word/download.py (wake_word_download.py before
# upstream #689) from OHF-Voice/linux-voice-assistant
# at release v2.2.1 (commit a9363adc83906b06fe9829e9a89f37b4922293fb),
#   https://github.com/OHF-Voice/linux-voice-assistant
# licensed under the Apache License 2.0 (LICENSES/Apache-2.0.txt).
# Changed by liamtw22 and contributors, 2026, for the Amazon Echo Dot
# (2nd gen) postmarketOS port. The upstream copyright is unchanged.
# Changes: the port's download hardening, moved here from its satellite.py
#   (v1.1.18): an offered wake word's id must be a plain file name
#   (has_valid_id), its files stay in the one download directory, each
#   download is http(s) only, bounded in size and in total time (_fetch,
#   replacing upstream's _download), the downloaded config must name this
#   wake word's own model (external_wake_word_ok), and a refused wake word
#   leaves no file behind for the next start to list. At start-up every stored
#   downloaded wake word passes external_wake_word_ok before it is listed
#   (load_checked_wake_words, in place of upstream's load_available_wake_words);
#   a refused one is skipped with a warning, as the port's v1.0 start-up did.
#   The file stays flat in lva-src as wake_word_download.py and is installed
#   as wake_word/download.py (v2.2.1's place, #689), hence the ".." imports.
"""
Wake words that Home Assistant offers for download.

Home Assistant offers the microWakeWord models a user put into its `custom_wake_words` folder with every `VoiceAssistantConfigurationRequest`.
LVA lists them and downloads one when it is chosen. The download is blocking I/O, so the caller runs it in a worker thread and keeps
the asyncio event loop free. The other functions only decide and describe, they do no I/O.
"""

import hashlib
import http.client
import json
import logging
import os
import posixpath
import re
import socket
import threading
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional
from urllib.error import URLError
from urllib.parse import urlparse, urlunparse
from urllib.request import HTTPHandler, HTTPRedirectHandler, HTTPSHandler, build_opener

from aioesphomeapi.api_pb2 import VoiceAssistantExternalWakeWord  # type: ignore[attr-defined]  # pylint: disable=no-name-in-module

from ..models import AvailableWakeWord, WakeWordType
from ..startup_paths import RequiredPath, check_paths, log_path_errors
from .wake_word import LoadedWakeWords, find_available_wake_words, find_matching_wake_word_id, wake_word_display_name

_LOGGER = logging.getLogger(__name__)

SUPPORTED_MODEL_TYPE = "micro"

# BISCUIT: the limits of a download.
_EWW_ID = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,63}")
_EWW_MAX_BYTES = 4 * 1024 * 1024      # a micro wake word model is about 60 KB
_EWW_OP_TIMEOUT_S = 10                # per socket operation
_EWW_TOTAL_S = 40                     # both files of one wake word together


def external_wake_word_id(external_wake_word: VoiceAssistantExternalWakeWord) -> str:
    """Id under which LVA lists a wake word that Home Assistant offers for download."""
    return wake_word_display_name("downloaded", WakeWordType.MICRO_WAKE_WORD, external_wake_word.wake_word)


def describe_external_wake_word(external_wake_word: VoiceAssistantExternalWakeWord) -> str:
    """Text with every field of an offered wake word, for the log."""
    return (
        f"id={external_wake_word.id}, wake_word='{external_wake_word.wake_word}', type={external_wake_word.model_type}, "
        f"languages={list(external_wake_word.trained_languages)}, size={external_wake_word.model_size}, "
        f"sha256={external_wake_word.model_hash}, url={external_wake_word.url}"
    )


def is_supported(external_wake_word: VoiceAssistantExternalWakeWord) -> bool:
    """Whether LVA can use an offered wake word. Only microWakeWord models are supported."""
    return bool(external_wake_word.model_type == SUPPORTED_MODEL_TYPE)


def has_valid_id(external_wake_word: VoiceAssistantExternalWakeWord) -> bool:
    """BISCUIT: whether an offered wake word's id is a plain file name. Its files are named after it."""
    return bool(_EWW_ID.fullmatch(external_wake_word.id or ""))


def external_wake_word_ok(config: Any, eww_id: str) -> bool:
    """BISCUIT: a downloaded wake word's config: a micro model with a name, whose model
    is the ID.tflite beside it (the file the download fetches)."""
    if not isinstance(config, dict) or not _EWW_ID.fullmatch(eww_id or ""):
        return False
    return (config.get("type") == WakeWordType.MICRO_WAKE_WORD.value
            and isinstance(config.get("wake_word"), str)
            and config.get("model") == eww_id + ".tflite")


def find_downloaded_wake_words(directory: Path, stop_model_id: str) -> Dict[str, AvailableWakeWord]:
    """
    BISCUIT: the downloaded wake words stored in a directory (`downloaded/microwakeword`), for the start-up list. Listed as
    upstream's find_available_wake_words() lists a microWakeWord config, but only when the config passes external_wake_word_ok()
    (the port's find_external_wake_words of v1.0): a micro model with a name, whose model is the ID.tflite beside it.
    :param directory: Directory the downloads are stored in.
    :param stop_model_id: ID of the stop model, which is not listed as available wake word.
    :return: Dictionary with the id of the wake word (its display name) as key. A file that is not a usable config is skipped
        with a warning and left where it is; it never stops the start.
    """
    found: Dict[str, AvailableWakeWord] = {}
    for config_path in list(directory.glob("*.json")):
        file_id = config_path.stem
        if file_id == stop_model_id:
            _LOGGER.debug("Skipping stop model: %s", file_id)
            continue
        try:
            config = json.loads(config_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            config = None
        if not external_wake_word_ok(config, file_id):
            _LOGGER.warning("Skipping the external wake word file %s: not a usable config", config_path.name)
            continue
        type_config = config.get(WakeWordType.MICRO_WAKE_WORD.value)
        cutoff = type_config.get("probability_cutoff", 0.7) if isinstance(type_config, dict) else 0.7
        wake_word_id = wake_word_display_name("downloaded", WakeWordType.MICRO_WAKE_WORD, config["wake_word"])
        if wake_word_id in found:
            _LOGGER.warning("Wake word '%s' from %s replaces the one from %s, they have the same name", wake_word_id, config_path, found[wake_word_id].wake_word_path)
        found[wake_word_id] = AvailableWakeWord(
            id=wake_word_id,
            type=WakeWordType.MICRO_WAKE_WORD,
            wake_word=config["wake_word"],
            trained_languages=config.get("trained_languages", []),
            wake_word_path=config_path,
            probability_cutoff=cutoff,
            origin="downloaded",
            file_id=file_id,
        )
    return found


def load_checked_wake_words(wake_word_root: Path, stop_model_id: str) -> Optional[LoadedWakeWords]:
    """
    BISCUIT: upstream's load_available_wake_words() (wake_word/wake_word.py), with the downloaded wake words checked first.
    Creates and checks the wake word directories below the root as upstream does, then lists them in upstream's order (a wake word
    id found in a later directory replaces the same id found earlier); `downloaded/microwakeword`, where the wake words offered by
    Home Assistant are stored, is listed by find_downloaded_wake_words(), every other directory by upstream's find_available_wake_words().
    :param wake_word_root: Root directory of the wake word layout (`--wake-word-root-dir`).
    :param stop_model_id: ID of the stop model, which is not listed as available wake word.
    :return: The directories (lowest priority first) and the wake words, or None if a directory cannot be used (logged).
    """
    wake_word_dirs = [wake_word_root / origin / engine for origin in ("internal", "downloaded", "custom") for engine in ("microwakeword", "openwakeword")]
    download_dir = wake_word_root / "downloaded" / "microwakeword"
    path_errors = check_paths([RequiredPath(path=path, is_directory=True, writable=path == download_dir) for path in wake_word_dirs])
    if path_errors:
        log_path_errors(path_errors)
        return None

    available: Dict[str, AvailableWakeWord] = {}
    for wake_word_dir in wake_word_dirs:
        if wake_word_dir == download_dir:
            found = find_downloaded_wake_words(wake_word_dir, stop_model_id)
        else:
            found = find_available_wake_words([wake_word_dir], stop_model_id)
        for wake_word_id, wake_word in found.items():
            if wake_word_id in available:
                _LOGGER.warning("Wake word '%s' from %s replaces the one from %s, they have the same name", wake_word_id, wake_word.wake_word_path, available[wake_word_id].wake_word_path)
            available[wake_word_id] = wake_word

    return LoadedWakeWords(dirs=wake_word_dirs, available=available)


def wake_words_to_download(
    requested_ids: Iterable[str],
    available_wake_words: Dict[str, AvailableWakeWord],
    external_wake_words: Dict[str, VoiceAssistantExternalWakeWord],
) -> List[VoiceAssistantExternalWakeWord]:
    """
    Offered wake words that a wake word selection of Home Assistant needs and that are not available yet.
    :param requested_ids: Wake word ids from `VoiceAssistantSetConfiguration.active_wake_words`.
    :param available_wake_words: Wake words LVA has on disk, by id.
    :param external_wake_words: Wake words Home Assistant offers for download, by the id LVA listed them with.
    :return: The offered wake words to download, each once, in the order of the selection.
    """
    downloads: List[VoiceAssistantExternalWakeWord] = []
    for requested_id in requested_ids:
        wake_word_id = find_matching_wake_word_id(available_wake_words, requested_id) or requested_id
        if wake_word_id in available_wake_words:
            continue

        external_wake_word = external_wake_words.get(wake_word_id)
        if external_wake_word is not None and external_wake_word not in downloads:
            downloads.append(external_wake_word)

    return downloads


def download_external_wake_word(external_wake_word: VoiceAssistantExternalWakeWord, directory: Path) -> Optional[AvailableWakeWord]:
    """
    Downloads the config and model file of an offered wake word into a directory. Blocking: call it from a worker thread.
    :param external_wake_word: The wake word Home Assistant offers.
    :param directory: Directory for the files (`downloaded/microwakeword`), created if missing.
    :return: The downloaded wake word, or None if a download failed or was refused (logged as a warning).

    A config file that exists is kept. A model file whose size and SHA-256 match the offer is not downloaded again.
    BISCUIT: both files of a refused or failed wake word are removed.
    """
    if not has_valid_id(external_wake_word):
        _LOGGER.warning("Ignoring a wake word with an invalid id")
        return None
    directory = directory.resolve()
    directory.mkdir(parents=True, exist_ok=True)
    config_path = directory / f"{external_wake_word.id}.json"
    model_path = directory / f"{external_wake_word.id}.tflite"
    if config_path.parent != directory or model_path.parent != directory:
        return None  # cannot happen with the id rule; kept as the invariant
    model_url = _model_url(external_wake_word.url, model_path.name)
    deadline = time.monotonic() + _EWW_TOTAL_S

    should_download_model = _model_differs(model_path, external_wake_word)
    if (not config_path.exists()) or should_download_model:
        if not _fetch(external_wake_word.url, config_path, deadline):
            return _discard(config_path, model_path)
    else:
        _LOGGER.debug("Wake word config %s exists, not downloaded again", config_path)

    # BISCUIT: the config must name this wake word's own model file, nothing else.
    try:
        config = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        config = None
    if not external_wake_word_ok(config, external_wake_word.id):
        _LOGGER.warning("Wake word config %s is not a usable config", external_wake_word.id)
        return _discard(config_path, model_path)

    if should_download_model and not _fetch(model_url, model_path, deadline):
        return _discard(config_path, model_path)

    return AvailableWakeWord(
        id=external_wake_word_id(external_wake_word),
        type=WakeWordType.MICRO_WAKE_WORD,
        wake_word=external_wake_word.wake_word,
        trained_languages=list(external_wake_word.trained_languages),
        wake_word_path=config_path,
        origin="downloaded",
        file_id=external_wake_word.id,
    )


def _discard(config_path: Path, model_path: Path) -> None:
    """BISCUIT: a refused wake word leaves nothing behind for the next start to list."""
    for path in (config_path, model_path):
        try:
            path.unlink(missing_ok=True)
        except OSError as err:
            _LOGGER.warning("Could not remove %s: %s", path.name, err)
    return None


def _model_differs(model_path: Path, external_wake_word: VoiceAssistantExternalWakeWord) -> bool:
    """Whether the model file is missing or differs from the offer in size or SHA-256 (logged)."""
    if not model_path.exists():
        _LOGGER.debug("Wake word model %s not on disk yet", model_path)
        return True

    model_size = model_path.stat().st_size
    if model_size != external_wake_word.model_size:
        _LOGGER.debug("Wake word model %s has size %d, Home Assistant offers size %d", model_path, model_size, external_wake_word.model_size)
        return True

    with open(model_path, "rb") as model_file:
        model_hash = hashlib.file_digest(model_file, "sha256").hexdigest()

    if model_hash != external_wake_word.model_hash:
        _LOGGER.debug("Wake word model %s has sha256 %s, Home Assistant offers %s", model_path, model_hash, external_wake_word.model_hash)
        return True

    _LOGGER.debug("Wake word model %s matches size %d and sha256 %s, not downloaded again", model_path, model_size, model_hash)
    return False


def _model_url(config_url: str, model_file_name: str) -> str:
    """URL of the model file, next to the config file on the server."""
    parsed_url = urlparse(config_url)
    return urlunparse(parsed_url._replace(path=posixpath.join(posixpath.dirname(parsed_url.path), model_file_name)))


# ------------------------------------------------------------------
# BISCUIT: a download bounded in size and in total time
# ------------------------------------------------------------------


class _HttpOnlyRedirects(HTTPRedirectHandler):
    max_redirections = 4

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urlparse(newurl).scheme not in ("http", "https"):
            raise URLError("redirect to a non-http URL refused")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class _Deadline:
    """One download's end. When it is reached every socket the download has
    opened is shut down, so a read of headers, a chunk line, a body or a TLS
    handshake that is still waiting ends at once; a connection opened after it
    is refused."""

    def __init__(self, deadline: float) -> None:
        self.deadline = deadline
        self.expired = False
        self._socks: List[socket.socket] = []
        self._lock = threading.Lock()
        self._timer = threading.Timer(max(0.0, deadline - time.monotonic()), self.expire)
        self._timer.daemon = True
        self._timer.start()

    def remaining(self) -> float:
        return self.deadline - time.monotonic()

    def add(self, sock: socket.socket) -> None:
        # A duplicate of the descriptor: shutdown() acts on the connection, and
        # the duplicate stays valid when TLS takes the original over.
        dup = sock.dup()
        with self._lock:
            if not self.expired:
                self._socks.append(dup)
                return
        self._shut(dup)

    def expire(self) -> None:
        with self._lock:
            self.expired = True
            socks, self._socks = self._socks, []
        for sock in socks:
            self._shut(sock)

    def close(self) -> None:
        self._timer.cancel()
        with self._lock:
            socks, self._socks = self._socks, []
        for sock in socks:
            sock.close()

    @staticmethod
    def _shut(sock: socket.socket) -> None:
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        sock.close()


_DOWNLOAD = threading.local()       # .deadline: the _Deadline of the download running here


def _deadline_connection(address, timeout=socket._GLOBAL_DEFAULT_TIMEOUT, source_address=None):
    deadline = getattr(_DOWNLOAD, "deadline", None)
    if deadline is None:
        return socket.create_connection(address, timeout, source_address)
    remaining = deadline.remaining()
    if deadline.expired or remaining <= 0:
        raise TimeoutError("wake word download took too long")
    if timeout is socket._GLOBAL_DEFAULT_TIMEOUT or timeout is None or timeout > remaining:
        timeout = remaining
    sock = socket.create_connection(address, timeout, source_address)
    deadline.add(sock)
    return sock


class _DeadlineHTTPConnection(http.client.HTTPConnection):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._create_connection = _deadline_connection


class _DeadlineHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._create_connection = _deadline_connection


class _DeadlineHTTPHandler(HTTPHandler):
    def http_open(self, req):
        return self.do_open(_DeadlineHTTPConnection, req)


class _DeadlineHTTPSHandler(HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_DeadlineHTTPSConnection, req, context=self._context)


_OPENER = build_opener(_HttpOnlyRedirects, _DeadlineHTTPHandler, _DeadlineHTTPSHandler)


def _fetch(url: str, dest: Path, deadline: float) -> bool:
    """url -> dest: http(s) only, bounded in size and in total time, atomic. Failures are logged as a warning."""
    parsed = urlparse(url or "")
    if parsed.scheme not in ("http", "https") or not parsed.netloc or len(url) > 2048:
        _LOGGER.warning("Refusing a wake word URL with scheme %r", parsed.scheme)
        return False
    part = dest.with_name(dest.name + ".part")
    guard = _Deadline(deadline)
    _DOWNLOAD.deadline = guard
    try:
        chunks, total = [], 0
        with _OPENER.open(url, timeout=_EWW_OP_TIMEOUT_S) as response:
            if response.status != 200:
                _LOGGER.warning("Failed to download: %s, status=%s", url, response.status)
                return False
            while True:
                if time.monotonic() > deadline:
                    _LOGGER.warning("Wake word download too slow: %s", url)
                    return False
                # read1: at most one socket read, so the deadline is checked
                # however slowly the server sends.
                chunk = response.read1(16384)
                if not chunk:
                    break
                total += len(chunk)
                if total > _EWW_MAX_BYTES:
                    _LOGGER.warning("Refusing %s: larger than %d bytes", url, _EWW_MAX_BYTES)
                    return False
                chunks.append(chunk)
            if guard.expired:
                # The end of the body was the deadline shutting the socket.
                _LOGGER.warning("Wake word download too slow: %s", url)
                return False
            if getattr(response, "length", None):
                # The server closed before the length it declared.
                _LOGGER.warning("Wake word download incomplete: %s", url)
                return False
        part.write_bytes(b"".join(chunks))
        os.replace(part, dest)
        _LOGGER.debug("Downloaded %s to %s (%d bytes)", url, dest, total)
        return True
    except Exception as err:  # noqa: BLE001 - any failure is a refused download, never a dropped HA connection
        _LOGGER.warning("Failed to download %s: %s", url, err)
        return False
    finally:
        _DOWNLOAD.deadline = None
        guard.close()
        part.unlink(missing_ok=True)
