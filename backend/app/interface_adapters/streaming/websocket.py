"""Just enough of RFC 6455 for a local browser to stream market data: handshake, text frames, ping, close."""
from __future__ import annotations

import base64
import hashlib
import struct
import threading

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
MAX_PAYLOAD = 1 << 20
OP_CONT, OP_TEXT, OP_CLOSE, OP_PING, OP_PONG = 0x0, 0x1, 0x8, 0x9, 0xA


def accept_key(client_key: str) -> str:
    return base64.b64encode(hashlib.sha1((client_key + GUID).encode()).digest()).decode()


def encode_frame(payload: bytes, opcode: int = OP_TEXT) -> bytes:
    """A single unmasked server-to-client frame."""
    length = len(payload)
    if length < 126:
        header = struct.pack("!BB", 0x80 | opcode, length)
    elif length < 1 << 16:
        header = struct.pack("!BBH", 0x80 | opcode, 126, length)
    else:
        header = struct.pack("!BBQ", 0x80 | opcode, 127, length)
    return header + payload


def _read_exact(stream, count: int) -> bytes:
    data = b""
    while len(data) < count:
        chunk = stream.read(count - len(data))
        if not chunk:
            raise ConnectionError("connection closed")
        data += chunk
    return data


def read_message(stream):
    """Read one complete client message and return ``(opcode, payload)``. Fragments are joined."""
    message, kind = b"", None
    while True:
        first, second = _read_exact(stream, 2)
        fin, opcode, masked, length = first & 0x80, first & 0x0F, second & 0x80, second & 0x7F
        if length == 126:
            length = struct.unpack("!H", _read_exact(stream, 2))[0]
        elif length == 127:
            length = struct.unpack("!Q", _read_exact(stream, 8))[0]
        if length > MAX_PAYLOAD:
            raise ConnectionError("message too large")
        if not masked:  # browsers always mask; an unmasked client frame is a protocol violation
            raise ConnectionError("unmasked client frame")
        mask = _read_exact(stream, 4)
        payload = bytearray(_read_exact(stream, length))
        for i in range(length):
            payload[i] ^= mask[i % 4]
        if opcode in (OP_CLOSE, OP_PING, OP_PONG):
            return opcode, bytes(payload)
        if opcode != OP_CONT:
            kind = opcode
        message += payload
        if len(message) > MAX_PAYLOAD:
            raise ConnectionError("message too large")
        if fin:
            return kind, bytes(message)


class Connection:
    """One browser socket. Several threads may send, so writes are serialised."""

    def __init__(self, sock):
        self.sock = sock
        self.lock = threading.Lock()
        self.alive = True
        self.subscription = None  # (symbol, interval) once the client has subscribed
        self.last_bar = None
        self.epoch = 0
        self.partial = False  # the history sent so far is shorter than the chart wants, and may still be filling in
        self.revision, self.resent_at = 0, 0.0

    def send_text(self, text: str) -> bool:
        return self._send(encode_frame(text.encode()))

    def send_pong(self, payload: bytes) -> bool:
        return self._send(encode_frame(payload, OP_PONG))

    def _send(self, frame: bytes) -> bool:
        if not self.alive:
            return False
        try:
            with self.lock:
                self.sock.sendall(frame)
            return True
        except OSError:
            self.alive = False
            return False

    def close(self) -> None:
        self.alive = False
        try:
            self.sock.shutdown(2)
        except OSError:
            pass
