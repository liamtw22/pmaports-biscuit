# SPDX-License-Identifier: Apache-2.0
#
# MODIFIED FILE. This is a changed copy of
# linux_voice_assistant/api_server.py from OHF-Voice/linux-voice-assistant
# at release v2.2.1 (commit a9363adc83906b06fe9829e9a89f37b4922293fb),
#   https://github.com/OHF-Voice/linux-voice-assistant
# licensed under the Apache License 2.0 (LICENSES/Apache-2.0.txt).
# Changed by liamtw22 and contributors, 2026, for the Amazon Echo Dot
# (2nd gen) postmarketOS port. The upstream copyright is unchanged.
# Changes: bounded frames and varints, closing on bad frames, a connection
#   cap, a first-frame timeout, TCP keepalive with the port's timing (not
#   network.apply_keepalive's); upstream's encryption (Noise) is kept as it is,
#   with the first-frame timer fed and an unknown message type closing there
#   too; a wrong first byte closes the connection (rate-limited log) instead of
#   upstream's error lines and preamble hint; that one log line names a client
#   that opened with the encrypted (Noise) preamble while no key is loaded.
#   N-1: plain and encrypted clients on one port, the first byte of each
#   connection choosing its kind; plain refused when encryption is required;
#   the encrypted path has the port's limits (the first-frame timeout, met by
#   a finished handshake, the connection cap, and at most HANDSHAKES_PER_MINUTE
#   handshakes per source address) and rate-limited log lines; nothing is
#   written to a connection before its kind is known; served() and the
#   _refused() hook let satellite.py keep the voice role from a connection
#   that is refused or still in its handshake. With no key loaded and
#   encryption not required, an encrypted client is told the API is plain, as
#   ESPHome tells it, so Home Assistant offers to stop using its key.
"""Partial ESPHome server implementation."""

import asyncio
import base64
import binascii
import logging
import os
import socket
import stat
import threading
import time
from abc import abstractmethod
from collections.abc import Iterable
from pathlib import Path
from typing import TYPE_CHECKING, Optional

# pylint: disable=no-name-in-module
from aioesphomeapi._frame_helper.noise_encryption import ESPHOME_NOISE_BACKEND
from aioesphomeapi._frame_helper.packets import make_plain_text_packets
from aioesphomeapi.api_pb2 import (  # type: ignore[attr-defined]
    AuthenticationRequest,
    AuthenticationResponse,
    DisconnectRequest,
    DisconnectResponse,
    HelloRequest,
    HelloResponse,
    PingRequest,
    PingResponse,
)
from aioesphomeapi.core import MESSAGE_TYPE_TO_PROTO
from cryptography.exceptions import InvalidTag
from google.protobuf import message
from noise.connection import NoiseConnection  # type: ignore[import-untyped]

PROTO_TO_MESSAGE_TYPE = {v: k for k, v in MESSAGE_TYPE_TO_PROTO.items()}

_LOGGER = logging.getLogger(__name__)

MAX_FRAME = 256 * 1024    # largest message accepted; HA's wake-word list is the largest it sends
MAX_CONNECTIONS = 8       # Home Assistant uses one
FIRST_FRAME_S = 30.0      # a new connection must send a frame within this
_VARINT_MAX = 10          # bytes; no 64-bit value needs more
_WARN = {"start": 0.0, "count": 0}

# BISCUIT (N-1): the kinds of connection, chosen by its first byte (_choose_kind):
# 0x00 plain, 0x01 encrypted (Noise), anything else refused.
_KIND_PLAIN = "plain"
_KIND_NOISE = "noise"
_KIND_REFUSED = "refused"
# At most this many encrypted handshakes per source address in _HANDSHAKE_WINDOW_S
# (a guess, spec 3.3 E); Home Assistant makes one per connection. At most
# _HANDSHAKE_ADDRESSES addresses are remembered (the one heard from longest ago goes).
HANDSHAKES_PER_MINUTE = 5
_HANDSHAKE_WINDOW_S = 60.0
_HANDSHAKE_ADDRESSES = 256
_HANDSHAKES: "dict[str, list[float]]" = {}
_handshake_clock = time.monotonic
# A client refused with a reason (_noise_fail) is closed when it closes, or after this.
_REFUSE_LINGER_S = 2.0


def _handshake_allowed(peer: str) -> bool:
    """BISCUIT (N-1): whether a new encrypted handshake from this address is within the limit; counts it if so."""
    now = _handshake_clock()
    for address in list(_HANDSHAKES):
        recent = [t for t in _HANDSHAKES[address] if now - t < _HANDSHAKE_WINDOW_S]
        if recent:
            _HANDSHAKES[address] = recent
        else:
            del _HANDSHAKES[address]
    recent = _HANDSHAKES.get(peer, [])
    if len(recent) >= HANDSHAKES_PER_MINUTE:
        return False
    if peer not in _HANDSHAKES and len(_HANDSHAKES) >= _HANDSHAKE_ADDRESSES:
        del _HANDSHAKES[min(_HANDSHAKES, key=lambda address: _HANDSHAKES[address][-1])]
    _HANDSHAKES.setdefault(peer, []).append(now)
    return True


def warn_limited(fmt, *args) -> None:
    """At most ten such warnings a minute: a scanner must not fill the log."""
    now = time.monotonic()
    if now - _WARN["start"] > 60.0:
        _WARN["start"], _WARN["count"] = now, 0
    _WARN["count"] += 1
    if _WARN["count"] <= 10:
        _LOGGER.warning(fmt, *args)
    elif _WARN["count"] == 11:
        _LOGGER.warning("More API refusals this minute; not logged")


def _keepalive(sock) -> None:
    """Notice a vanished peer within about a minute (30 s + 3 x 10 s)."""
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPIDLE, 30)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPINTVL, 10)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPCNT, 3)
    except (OSError, AttributeError):
        pass


# ESPHome API encryption, as in ESPHome's own API server (api_frame_helper_noise.cpp).
NOISE_PROTOCOL = b"Noise_NNpsk0_25519_ChaChaPoly_SHA256"
NOISE_PROLOGUE = b"NoiseAPIInit\x00\x00"
# Chosen protocol in the server hello: the only one, NOISE_PROTOCOL.
NOISE_PROTOCOL_ID = 0x01

_NOISE_STATE_HELLO = 1
_NOISE_STATE_HANDSHAKE = 2
_NOISE_STATE_READY = 3
_NOISE_STATE_FAILED = 4


def decode_encryption_key(key: str) -> bytes:
    """Decode an ESPHome API encryption key (32 bytes, base64)."""
    try:
        key_bytes = binascii.a2b_base64(key.strip())
    except (binascii.Error, ValueError) as err:
        raise ValueError("Encryption key is not valid base64") from err
    if len(key_bytes) != 32:
        raise ValueError("Encryption key must be 32 bytes (base64), for example from: openssl rand -base64 32")
    return key_bytes


def create_encryption_key_file(path: Path) -> str:
    """
    Create a file with a new random ESPHome API encryption key, readable only by the current user.
    :param path: File to create, including missing parent directories. It must not exist yet.
    :return: The new key (base64), to show it once so it can be entered in Home Assistant.
    :raises OSError: If the file exists or cannot be written.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    file_descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    key = base64.b64encode(os.urandom(32)).decode()
    with os.fdopen(file_descriptor, "w", encoding="utf-8") as key_file:
        key_file.write(key + "\n")
    return key


def load_encryption_key_file(path: Path) -> bytes:
    """
    Read the ESPHome API encryption key from a file and warn if other users can access it.
    :param path: File holding the key (32 bytes, base64).
    :raises OSError: If the file cannot be read.
    :raises ValueError: If the content is not a valid key.
    """
    if os.name == "posix":
        mode = stat.S_IMODE(path.stat().st_mode)
        if mode & (stat.S_IRWXG | stat.S_IRWXO):
            _LOGGER.warning(
                "Encryption key file %s is accessible by other users (mode %04o), restrict it with: chmod 600 %s",
                path,
                mode,
                path,
            )
    return decode_encryption_key(path.read_text(encoding="utf-8"))


class APIServer(asyncio.Protocol):

    # Every live connection, oldest first.
    _open: list = []

    def __init__(self, name: str, noise_psk: Optional[bytes] = None, mac_address: str = "",
                 require_encryption: bool = False) -> None:
        """Serve the ESPHome API to one client.

        BISCUIT (N-1): the first byte of the connection chooses its kind (_choose_kind). 0x00 is a
        plain client, served as before unless require_encryption is set: then it is refused as
        ESPHome refuses it, and the client reports that the device requires encryption. 0x01 is an
        encrypted (Noise) client: served when noise_psk (32 bytes) is given and the client has the
        same key, as ESPHome devices with api: encryption: key: serve it; without a key it gets
        the plain frame ESPHome devices without encryption send it, then the gentle close, with
        one log line (with require_encryption it is closed without a reason).
        mac_address is sent in the encrypted server hello (ESPHome's format: lowercase, no colons).
        """
        self.name = name
        self._noise_psk = noise_psk
        self._require_encryption = require_encryption
        self._kind: Optional[str] = None
        self._mac_address = mac_address.replace(":", "").lower()
        self._noise_state = _NOISE_STATE_HELLO
        self._noise: Optional[NoiseConnection] = None

        self._buffer: Optional[bytes] = None
        self._buffer_len: int = 0
        self._pos: int = 0
        self._transport = None
        self._writelines = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._loop_thread_id: Optional[int] = None
        self.peer = "?"
        self.last_rx = 0.0
        self._first_timer = None

    @abstractmethod
    def handle_message(self, msg: message.Message) -> Iterable[message.Message]:
        pass

    def holds_role(self) -> bool:
        """True for the connection that holds the voice role (see satellite.py)."""
        return False

    def served(self) -> bool:
        """BISCUIT (N-1): whether the connection is served: a plain one, or an encrypted one whose
        handshake has finished. One still in its handshake, or refused (its reason sent, closing
        after at most _REFUSE_LINGER_S), is not. Before its first byte it counts as served only
        when it can only be plain (no key loaded, encryption not required), as every connection
        was before N-1."""
        if self._kind is None:
            return self._noise_psk is None and not self._require_encryption
        return self._kind == _KIND_PLAIN or (self._kind == _KIND_NOISE and self._noise_state == _NOISE_STATE_READY)

    def _refused(self) -> None:
        """BISCUIT (N-1): called once when the connection's first byte refused it (see satellite.py)."""

    def close(self, why: str) -> None:
        warn_limited("Closing API connection from %s: %s", self.peer, why)
        self._buffer, self._buffer_len = None, 0
        transport, self._transport, self._writelines = self._transport, None, None
        if transport is not None:
            transport.close()

    def process_packet(self, msg_type: int, packet_data: bytes) -> None:
        msg_class = MESSAGE_TYPE_TO_PROTO[msg_type]
        msg_inst = msg_class.FromString(packet_data)

        if isinstance(msg_inst, HelloRequest):
            self.send_messages(
                [
                    HelloResponse(
                        api_version_major=1,
                        api_version_minor=10,
                        name=self.name,
                    )
                ]
            )
            return

        if isinstance(msg_inst, AuthenticationRequest):
            self.send_messages([AuthenticationResponse()])
        elif isinstance(msg_inst, DisconnectRequest):
            self.send_messages([DisconnectResponse()])
            _LOGGER.debug("Disconnect requested")
            if self._transport:
                self._transport.close()
                self._transport = None
                self._writelines = None
        elif isinstance(msg_inst, PingRequest):
            self.send_messages([PingResponse()])
        elif msgs := self.handle_message(msg_inst):
            if isinstance(msgs, message.Message):
                msgs = [msgs]

            self.send_messages(msgs)

    def close_connection(self) -> None:
        """Closes the connection to the client. Home Assistant reconnects at once, as after any unexpected disconnect."""
        self._close()

    def send_messages(self, msgs: Iterable[message.Message]):
        if self._writelines is None or not msgs:
            return

        packets = [(PROTO_TO_MESSAGE_TYPE[msg.__class__], msg.SerializeToString()) for msg in msgs]
        if self._loop is not None and self._loop_thread_id is not None and threading.get_ident() != self._loop_thread_id:
            # Encrypted frames carry a nonce each: they are encrypted where they are written, in order.
            self._loop.call_soon_threadsafe(self._write_packets, packets)
            return

        self._write_packets(packets)

    def _write_packets(self, packets: "list[tuple[int, bytes]]") -> None:
        if self._writelines is None:
            return

        # BISCUIT (N-1): by the connection's kind; nothing before the first byte has chosen it.
        if self._kind == _KIND_PLAIN:
            self._writelines(make_plain_text_packets(packets))
            return

        if self._kind != _KIND_NOISE or self._noise_state != _NOISE_STATE_READY or self._noise is None:
            _LOGGER.debug("Dropping %s message(s) sent before the connection's kind or its encryption handshake", len(packets))
            return

        out = []
        for msg_type, data in packets:
            # BISCUIT (N-1): an encrypted frame's length is two bytes, so a frame cannot exceed 65535
            # bytes: a message longer than that less the 4-byte header and the 16-byte tag cannot be
            # sent encrypted at all (ESPHome's own limit). It is left out, not sent with a wrong length.
            if len(data) > 0xFFFF - 4 - 16:
                warn_limited("Not sending a message of %d bytes to %s: too long for an encrypted frame", len(data), self.peer)
                continue
            # Encrypted: 2-byte type, 2-byte length, data (both big-endian).
            frame = self._noise.encrypt(bytes(((msg_type >> 8) & 0xFF, msg_type & 0xFF, (len(data) >> 8) & 0xFF, len(data) & 0xFF)) + data)
            out.append(bytes((0x01, (len(frame) >> 8) & 0xFF, len(frame) & 0xFF)))
            out.append(frame)
        if out:
            self._writelines(out)

    def connection_made(self, transport) -> None:
        self._transport = transport
        self._writelines = transport.writelines
        try:
            self._loop = asyncio.get_running_loop()
        except RuntimeError:
            self._loop = None
        else:
            self._loop_thread_id = threading.get_ident()
        self.peer = (transport.get_extra_info("peername") or ("?",))[0]
        sock = transport.get_extra_info("socket")
        if sock is not None:
            _keepalive(sock)
        APIServer._open.append(self)
        if len(APIServer._open) > MAX_CONNECTIONS:
            victim = next((c for c in APIServer._open if c is not self and not c.holds_role()), None)
            if victim is not None:
                victim.close("too many connections")
        if self._loop is not None:
            self._first_timer = self._loop.call_later(FIRST_FRAME_S, self._first_frame_due)

    def _first_frame_due(self) -> None:
        """BISCUIT: a connection that has sent no frame within FIRST_FRAME_S is closed. An encrypted
        one must have finished its handshake by then (N-1): its hello and handshake frames do not count."""
        if not self.last_rx:
            self.close("no encryption handshake" if self._kind == _KIND_NOISE else "no first frame")

    def _choose_kind(self) -> bool:
        """BISCUIT (N-1): the connection's first byte chooses, once, the path that serves it.
        Returns False when the connection was refused (and closed)."""
        if TYPE_CHECKING:
            assert self._buffer is not None, "Buffer should be set"
        first = self._buffer[0]
        if first == 0x00 and not self._require_encryption:
            self._kind = _KIND_PLAIN
            return True
        if first == 0x00:
            self._kind = _KIND_REFUSED
            warn_limited("Refusing a plain API client from %s: encryption is required", self.peer)
            # What ESPHome answers a plain client when its API is encrypted: an encrypted frame, from
            # which the client (Home Assistant) reports that the device requires an encryption key.
            self._noise_fail(b"\x01Bad indicator byte")
            return False
        if first == 0x01 and self._noise_psk is not None:
            if not _handshake_allowed(self.peer):
                self._kind = _KIND_REFUSED
                warn_limited("Refusing an encrypted API client from %s: more than %d handshakes in a minute",
                             self.peer, HANDSHAKES_PER_MINUTE)
                # The server hello, then the reason (no key work is done): the client reports a
                # handshake failure, not a wrong key, and tries again later.
                self._write_noise_frame(self._server_hello())
                self._noise_fail(b"\x01Too many handshakes")
                return False
            self._kind = _KIND_NOISE
            return True
        self._kind = _KIND_REFUSED
        # One rate-limited line; for the Noise preamble it says what the client wants.
        if first == 0x01 and not self._require_encryption:
            warn_limited("Closing API connection from %s: %s", self.peer,
                         "an encrypted (Noise) client, and this API is not encrypted")
            # What ESPHome answers an encrypted client when its API is plain: a plain frame, from
            # which the client (Home Assistant) reports that the device uses plain text, and Home
            # Assistant offers to remove the key from its entry (after "Remove key" on the
            # settings page, or a key the Echo never had). Closed gently, so the reason arrives.
            self._refuse_plain(b"\x00Bad indicator byte")
        elif first == 0x01:
            # Encryption is required and no key is loaded: no reason that would invite the client
            # to drop its key.
            self.close("an encrypted (Noise) client, and this API is not encrypted")
        else:
            self.close("not a plain ESPHome frame")
        return False

    def data_received(self, data: bytes) -> None:
        # BISCUIT (N-1): a refused connection's data is dropped until it closes (_noise_fail).
        if self._transport is None or self._kind == _KIND_REFUSED:
            return
        if self._buffer is None:
            self._buffer = data
            self._buffer_len = len(data)
        else:
            self._buffer += data
            self._buffer_len += len(data)

        # BISCUIT (N-1): the first byte chooses the connection's kind (plain or encrypted), once.
        if self._kind is None and not self._choose_kind():
            self._refused()
            return
        if self._kind == _KIND_NOISE:
            self._noise_data_received()
            return
        if self._kind != _KIND_PLAIN:
            return

        while self._buffer_len >= 3:
            self._pos = 0
            preamble = self._read_varuint()
            if preamble != 0x00:
                # BISCUIT: one rate-limited line.
                self.close("not a plain ESPHome frame")
                return
            length = self._read_varuint()
            if length == -1:
                break
            if length < 0 or length > MAX_FRAME:
                self.close("bad frame length")
                return
            msg_type = self._read_varuint()
            if msg_type == -1:
                break
            if msg_type < 0 or msg_type not in MESSAGE_TYPE_TO_PROTO:
                self.close("unknown message type")
                return
            packet_data = b"" if length == 0 else self._read(length)
            if packet_data is None:
                break
            self._remove_from_buffer()
            self.last_rx = time.monotonic()
            self.process_packet(msg_type, packet_data)
            if self._transport is None:
                return
        if self._buffer is not None and self._buffer_len > MAX_FRAME + 3 * _VARINT_MAX:
            self.close("unbounded pending data")

    def _read(self, length: int) -> bytes | None:
        """Read exactly length bytes from the buffer or None if all the bytes are not yet available."""
        new_pos = self._pos + length
        if self._buffer_len < new_pos:
            return None
        original_pos = self._pos
        self._pos = new_pos
        if TYPE_CHECKING:
            assert self._buffer is not None, "Buffer should be set"
        cstr = self._buffer
        # Important: we must keep the bounds check (self._buffer_len < new_pos)
        # above to verify we never try to read past the end of the buffer
        return cstr[original_pos:new_pos]

    def connection_lost(self, exc):
        if self in APIServer._open:
            APIServer._open.remove(self)
        if self._first_timer is not None:
            self._first_timer.cancel()
            self._first_timer = None
        self._transport = None
        self._writelines = None
        self._loop = None
        self._loop_thread_id = None
        self._noise = None

    # ------------------------------------------------------------------
    # Encryption (ESPHome API Noise protocol)
    # ------------------------------------------------------------------

    def _noise_data_received(self) -> None:
        """Handle frames of an encrypted connection: 0x01, 2-byte big-endian length, payload.

        BISCUIT (N-1): the length is two bytes, so no frame exceeds 65535 bytes: the buffer holds at
        most one unfinished frame (3 + 65535 bytes) beyond what one read brought, and MAX_FRAME (the
        plain path's limit) is never reached here. Every line logged here is rate-limited."""
        while self._buffer_len >= 3 and self._noise_state != _NOISE_STATE_FAILED:
            if TYPE_CHECKING:
                assert self._buffer is not None, "Buffer should be set"
            self._pos = 0
            indicator = self._buffer[0]
            if indicator != 0x01:
                # BISCUIT (N-1): the first byte chose this path, so this is a later frame: closed.
                self._noise_state = _NOISE_STATE_FAILED
                self.close("not an encrypted ESPHome frame")
                return

            frame_len = (self._buffer[1] << 8) | self._buffer[2]
            self._pos = 3
            if (frame := self._read(frame_len)) is None:
                return

            self._remove_from_buffer()
            if self._noise_state == _NOISE_STATE_READY:
                self.last_rx = time.monotonic()  # BISCUIT: the first-frame timer reads it
                self._noise_handle_frame(frame)
            elif self._noise_state == _NOISE_STATE_HELLO:
                self._noise_handle_hello()
            elif self._noise_state == _NOISE_STATE_HANDSHAKE:
                self._noise_handle_handshake(frame)

    def _server_hello(self) -> bytes:
        """The server hello: the chosen protocol, then the name and the MAC address, each ending in a zero byte."""
        return bytes((NOISE_PROTOCOL_ID,)) + self.name.encode() + b"\x00" + self._mac_address.encode() + b"\x00"

    def _noise_handle_hello(self) -> None:
        """Answer the client hello (an empty frame) with the server hello."""
        self._write_noise_frame(self._server_hello())
        noise = NoiseConnection.from_name(NOISE_PROTOCOL, backend=ESPHOME_NOISE_BACKEND)
        noise.set_as_responder()
        if TYPE_CHECKING:
            assert self._noise_psk is not None
        noise.set_psks(self._noise_psk)
        noise.set_prologue(NOISE_PROLOGUE)
        noise.start_handshake()
        self._noise = noise
        self._noise_state = _NOISE_STATE_HANDSHAKE

    def _noise_handle_handshake(self, frame: bytes) -> None:
        """Complete the handshake: the client's message (after a 0x00 byte), then ours."""
        if TYPE_CHECKING:
            assert self._noise is not None
        if not frame or frame[0] != 0x00:
            warn_limited("Malformed encryption handshake from %s", self.peer)
            self._noise_fail(b"\x01Bad handshake packet len" if not frame else b"\x01Bad handshake error byte")
            return
        try:
            self._noise.read_message(frame[1:])
        except InvalidTag:
            # A different key (or Home Assistant probing whether encryption is on).
            warn_limited("Client %s used a different encryption key", self.peer)
            self._noise_fail(b"\x01Handshake MAC failure")
            return
        except Exception as err:  # pylint: disable=broad-exception-caught
            warn_limited("Encryption handshake with %s failed: %s", self.peer, type(err).__name__)
            self._noise_fail(b"\x01Handshake error")
            return

        self._write_noise_frame(b"\x00" + self._noise.write_message())
        self._noise_state = _NOISE_STATE_READY
        # BISCUIT (N-1): a finished handshake is the encrypted connection's first frame.
        self.last_rx = time.monotonic()
        _LOGGER.debug("Encrypted connection established")

    def _noise_handle_frame(self, frame: bytes) -> None:
        """Decrypt a message: 2-byte type, 2-byte length, data (both big-endian)."""
        if TYPE_CHECKING:
            assert self._noise is not None
        try:
            msg = self._noise.decrypt(frame)
        except InvalidTag:
            self._noise_state = _NOISE_STATE_FAILED
            self.close("an encrypted message could not be decrypted")
            return
        # BISCUIT (N-1): the message's own length must be what follows it, as ESPHome checks.
        if len(msg) < 4 or ((msg[2] << 8) | msg[3]) != len(msg) - 4:
            self._noise_state = _NOISE_STATE_FAILED
            self.close("bad encrypted message length")
            return
        msg_type = (msg[0] << 8) | msg[1]
        if msg_type not in MESSAGE_TYPE_TO_PROTO:  # BISCUIT: as on the plain path
            self._noise_state = _NOISE_STATE_FAILED
            self.close("unknown message type")
            return
        self.process_packet(msg_type, msg[4:])

    def _write_noise_frame(self, payload: bytes) -> None:
        if self._writelines is None:
            return
        self._writelines([bytes((0x01, (len(payload) >> 8) & 0xFF, len(payload) & 0xFF)), payload])

    def _noise_fail(self, payload: bytes) -> None:
        """Tell the client why in an encrypted frame (as ESPHome does), then close gently (_refuse_gently)."""
        self._noise_state = _NOISE_STATE_FAILED
        self._kind = _KIND_REFUSED
        self._write_noise_frame(payload)
        self._refuse_gently()

    def _refuse_plain(self, data: bytes) -> None:
        """BISCUIT (N-1): write data as it is (a plain frame), then close gently (_refuse_gently)."""
        self._kind = _KIND_REFUSED
        if self._writelines is not None:
            self._writelines([data])
        self._refuse_gently()

    def _refuse_gently(self) -> None:
        """BISCUIT (N-1): close a refused connection after its reason was written.

        The reason is followed by the end of this side (FIN), what the client still sends is
        dropped unread (data_received), and the connection is closed when the client closes it or
        after _REFUSE_LINGER_S. A close with the client's bytes still unread sends a reset, and a
        client may then lose the reason (Windows' does): Home Assistant would see a dropped
        connection instead of "requires encryption", "invalid key" or "uses plain text"."""
        self._buffer, self._buffer_len = None, 0
        transport = self._transport
        if transport is None or self._loop is None:
            self._close()
            return
        try:
            if transport.can_write_eof():
                transport.write_eof()
        except (OSError, RuntimeError):
            self._close()
            return
        self._loop.call_later(_REFUSE_LINGER_S, self._close)

    def _close(self) -> None:
        self._buffer = None
        self._buffer_len = 0
        if self._transport is not None:
            self._transport.close()

    def _read_varuint(self) -> int:
        """A varuint from the buffer: -1 if more bytes are needed, -2 if it is
        longer than any 64-bit value."""
        if not self._buffer:
            return -1
        result = 0
        bitpos = 0
        start = self._pos
        cstr = self._buffer
        while self._buffer_len > self._pos:
            if self._pos - start >= _VARINT_MAX:
                return -2
            val = cstr[self._pos]
            self._pos += 1
            result |= (val & 0x7F) << bitpos
            if (val & 0x80) == 0:
                return result
            bitpos += 7
        return -1

    def _remove_from_buffer(self) -> None:
        """Remove data from the buffer."""
        end_of_frame_pos = self._pos
        self._buffer_len -= end_of_frame_pos
        if self._buffer_len == 0:
            # This is the best case scenario, we can just set the buffer to None
            # and don't have to copy the data. This is the most common case as well.
            self._buffer = None
            return
        if TYPE_CHECKING:
            assert self._buffer is not None, "Buffer should be set"
        # This is the worst case scenario, we have to copy the data
        # and can't just use the buffer directly. This should only happen
        # when we read multiple frames at once because the event loop
        # is blocked and we cannot pull the data out of the buffer fast enough.
        cstr = self._buffer
        # Important: we must use the explicit length for the slice
        # since Cython will stop at any '\0' character if we don't
        self._buffer = cstr[end_of_frame_pos : self._buffer_len + end_of_frame_pos]
