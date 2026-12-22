# SPDX-License-Identifier: Apache-2.0
#
# MODIFIED FILE. This is a changed copy of
# linux_voice_assistant/api_server.py from OHF-Voice/linux-voice-assistant
# at commit b0c53c41c11e,
#   https://github.com/OHF-Voice/linux-voice-assistant
# licensed under the Apache License 2.0 (LICENSES/Apache-2.0.txt).
# Changed by liamtw22 and contributors, 2026, for the Amazon Echo Dot
# (2nd gen) postmarketOS port. The upstream copyright is unchanged.
# Changes: bounded frames and varints, closing on bad frames, a connection
#   cap, a first-frame timeout, TCP keepalive.
"""Partial ESPHome server implementation."""

import asyncio
import logging
import socket
import threading
import time
from abc import abstractmethod
from collections.abc import Iterable
from typing import TYPE_CHECKING, Optional

# pylint: disable=no-name-in-module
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
from google.protobuf import message

PROTO_TO_MESSAGE_TYPE = {v: k for k, v in MESSAGE_TYPE_TO_PROTO.items()}

_LOGGER = logging.getLogger(__name__)

MAX_FRAME = 256 * 1024    # largest message accepted; HA's wake-word list is the largest it sends
MAX_CONNECTIONS = 8       # Home Assistant uses one
FIRST_FRAME_S = 30.0      # a new connection must send a frame within this
_VARINT_MAX = 10          # bytes; no 64-bit value needs more
_WARN = {"start": 0.0, "count": 0}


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


class APIServer(asyncio.Protocol):

    # Every live connection, oldest first.
    _open: list = []

    def __init__(self, name: str) -> None:
        self.name = name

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

    def send_messages(self, msgs: Iterable[message.Message]):
        if self._writelines is None or not msgs:
            return

        packets = [(PROTO_TO_MESSAGE_TYPE[msg.__class__], msg.SerializeToString()) for msg in msgs]
        packet_bytes = make_plain_text_packets(packets)
        if self._loop is not None and self._loop_thread_id is not None and threading.get_ident() != self._loop_thread_id:
            self._loop.call_soon_threadsafe(self._writelines, packet_bytes)
            return

        self._writelines(packet_bytes)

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
            self._first_timer = self._loop.call_later(
                FIRST_FRAME_S, lambda: self.last_rx or self.close("no first frame"))

    def data_received(self, data: bytes) -> None:
        if self._transport is None:
            return
        if self._buffer is None:
            self._buffer = data
            self._buffer_len = len(data)
        else:
            self._buffer += data
            self._buffer_len += len(data)
        while self._buffer_len >= 3:
            self._pos = 0
            if self._read_varuint() != 0x00:
                self.close("not a plain ESPHome frame")      # also an encrypted client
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
