import base64
import io
import json
import os
import socket
import struct
import tempfile
import time
import unittest
from http.client import HTTPConnection
from threading import Thread

from backend.app.data_access.in_memory_document_store import InMemoryDocumentStore
from backend.app.interface_adapters.market_data_providers.live_simulation import LiveSimulation, TickEngine
from backend.app.session_builders import build_hub
from backend.app.interface_adapters.streaming.websocket import OP_CLOSE, OP_TEXT, accept_key, encode_frame, read_message
from backend.server import Terminal, make_server


def masked(payload: bytes, opcode: int = OP_TEXT) -> bytes:
    """A frame the way a browser sends it: always masked."""
    key = b"\x01\x02\x03\x04"
    body = bytes(b ^ key[i % 4] for i, b in enumerate(payload))
    n = len(payload)
    head = struct.pack("!BB", 0x80 | opcode, 0x80 | n) if n < 126 else struct.pack("!BBH", 0x80 | opcode, 0x80 | 126, n)
    return head + key + body


class FrameTests(unittest.TestCase):
    def test_handshake_key_matches_the_rfc_example(self):
        self.assertEqual(accept_key("dGhlIHNhbXBsZSBub25jZQ=="), "s3pPLMBiTxaQ9kYGzzhZRbK+xOo=")

    def test_masked_client_frames_decode_including_long_and_fragmented_ones(self):
        self.assertEqual(read_message(io.BytesIO(masked(b'{"type":"subscribe"}'))), (OP_TEXT, b'{"type":"subscribe"}'))
        long = b"x" * 300
        self.assertEqual(read_message(io.BytesIO(masked(long)))[1], long)
        first = bytearray(masked(b"hel")); first[0] &= 0x7F  # FIN cleared: a fragment
        second = masked(b"lo", 0x0)
        self.assertEqual(read_message(io.BytesIO(bytes(first) + second)), (OP_TEXT, b"hello"))

    def test_protocol_violations_are_rejected(self):
        with self.assertRaises(ConnectionError):
            read_message(io.BytesIO(encode_frame(b"unmasked")))  # clients must mask
        with self.assertRaises(ConnectionError):
            read_message(io.BytesIO(b"\x81"))  # connection cut mid-frame

    def test_server_frames_have_the_right_header(self):
        self.assertEqual(encode_frame(b"hi")[:2], b"\x81\x02")
        self.assertEqual(encode_frame(b"y" * 200)[:4], b"\x81\x7e\x00\xc8")


class SocketClient:
    """A minimal browser stand-in: handshake, then masked text frames out and server frames in."""

    def __init__(self, port):
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=5)
        key = base64.b64encode(os.urandom(16)).decode()
        self.sock.sendall((f"GET /ws HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                           f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
        self.file = self.sock.makefile("rb")
        self.status = self.file.readline().decode()
        headers = {}
        while (line := self.file.readline().decode().strip()):
            name, _, value = line.partition(":")
            headers[name.lower()] = value.strip()
        self.accept = headers.get("sec-websocket-accept")
        self.key = key

    def send(self, message: dict):
        self.sock.sendall(masked(json.dumps(message).encode()))

    def receive(self) -> dict:
        first, second = self.file.read(2)
        length = second & 0x7F
        if length == 126:
            length = struct.unpack("!H", self.file.read(2))[0]
        elif length == 127:
            length = struct.unpack("!Q", self.file.read(8))[0]
        return json.loads(self.file.read(length))

    def until(self, kind: str, limit: int = 200) -> dict:
        for _ in range(limit):
            message = self.receive()
            if message["type"] == kind:
                return message
        raise AssertionError(f"no {kind} message arrived")

    def close(self):
        self.sock.close()


class StreamTests(unittest.TestCase):
    def setUp(self):
        self.feed = LiveSimulation()
        self.engine = TickEngine(self.feed)
        self.engine.start()
        self.terminal = Terminal(InMemoryDocumentStore(), feed=self.feed)
        self.server = make_server(0, self.terminal)
        Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.engine.stop_event.set()
        self.server.shutdown()
        self.server.server_close()

    def test_a_browser_gets_history_then_a_stream_of_candles_and_quotes(self):
        client = SocketClient(self.server.server_port)
        self.addCleanup(client.close)
        self.assertIn("101", client.status)
        self.assertEqual(client.accept, accept_key(client.key))
        client.send({"type": "subscribe", "symbol": "NVDA", "interval": "5m"})
        snapshot = client.until("snapshot")
        self.assertEqual((snapshot["symbol"], snapshot["interval"]), ("NVDA", "5m"))
        self.assertEqual(len(snapshot["bars"]), 300)
        candles = [client.until("candle") for _ in range(6)]
        self.assertTrue(all(c["bar"]["time"] == snapshot["bars"][-1]["time"] or c["bar"]["time"] > snapshot["bars"][-1]["time"] for c in candles))
        self.assertGreater(len({c["bar"]["close"] for c in candles}) + len({c["bar"]["high"] for c in candles}), 1)
        quotes = client.until("quotes")
        self.assertIn("NVDA", quotes["quotes"])
        self.assertEqual(set(quotes["quotes"]["NVDA"]), {"price", "bid", "ask"})

    def test_a_bad_subscription_gets_an_error_and_the_socket_stays_open(self):
        client = SocketClient(self.server.server_port)
        self.addCleanup(client.close)
        client.send({"type": "subscribe", "symbol": "NOPE", "interval": "5m"})
        self.assertEqual(client.until("error")["type"], "error")
        client.send({"type": "subscribe", "symbol": "AAPL", "interval": "1m"})
        self.assertEqual(client.until("snapshot")["symbol"], "AAPL")

    def test_websocket_from_another_origin_is_refused(self):
        conn = HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        conn.request("GET", "/ws", headers={"Upgrade": "websocket", "Connection": "Upgrade", "Origin": "http://evil.example",
                                            "Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ==", "Sec-WebSocket-Version": "13"})
        self.assertEqual(conn.getresponse().status, 403)
        conn.close()


class RealtimeTerminalTests(unittest.TestCase):
    def setUp(self):
        self.terminal = Terminal(InMemoryDocumentStore(), feed=LiveSimulation())

    def test_it_cannot_be_stepped_by_hand_but_pulses_fine(self):
        self.assertTrue(self.terminal.live)
        with self.assertRaises(ValueError):
            self.terminal.advance()
        self.terminal.pulse()

    def test_orders_fill_at_the_live_price_and_the_snapshot_is_complete(self):
        order = self.terminal.submit({"symbol": "NVDA", "side": "buy", "quantity": "3", "request_id": "live-sim-one"})["order"]
        self.assertEqual(order["status"], "filled")
        state = self.terminal.snapshot("NVDA", "5m", with_bars=False)
        self.assertEqual((state["mode"], state["bars"]), ("debug", []))
        self.assertEqual(len(state["watchlist"]), 12)
        self.assertEqual(state["positions"][0]["quantity"], "3")
        self.assertEqual(len(self.terminal.snapshot("NVDA", "5m")["bars"]), 300)

    def test_a_strategy_run_only_sees_finished_candles(self):
        seen = []
        feed = self.terminal.feed
        original = feed.closed_history

        def spy(symbol, interval, count):
            bars = original(symbol, interval, count)
            seen.append((bars[-1]["time"], interval))
            return bars
        feed.closed_history = spy
        run = self.terminal.runner.start({"strategy": "rsi_reversion", "symbol": "NVDA", "interval": "1m", "allocation": 5000})
        self.terminal.runner.runs[0]["last_eval"] = None
        self.terminal.runner.on_tick()
        self.assertTrue(seen)
        self.assertLess(seen[-1][0] + 60, feed.clock + 1)  # the newest bar it saw ended before now
        self.assertEqual(run["id"], self.terminal.runner.runs[0]["id"])


class StubGateway:
    connected, account_id, readonly = True, "DU123", False

    def call(self, fn, timeout=15):
        return []  # no positions at the broker

    def stop(self):
        self.connected = False


class HubTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.gateways = []

        def factory(mode):
            if getattr(self, "offline", False):
                raise ConnectionError("TWS is not running")
            gateway = StubGateway()
            self.gateways.append((mode, gateway))
            return gateway
        self.hub = build_hub(self.folder.name, pulse_seconds=0.05, gateway_factory=factory, strategies_dir=self.folder.name + "/strategies")
        self.hub.start()
        self.addCleanup(self.hub.close)

    def test_starts_in_debug_with_a_live_simulation(self):
        self.assertEqual(self.hub.terminal.mode, "debug")
        self.assertTrue(self.hub.terminal.live)
        self.assertEqual(self.hub.status()["modes"], ["debug", "paper", "live"])

    def test_switching_modes_swaps_the_session_and_stops_the_old_one(self):
        debug = self.hub.terminal
        status = self.hub.switch("paper")
        self.assertEqual((status["mode"], status["account"]), ("paper", "DU123"))
        self.assertEqual(self.hub.epoch, 1)
        self.assertFalse(any(t.is_alive() for t in debug.threads))
        self.hub.switch("live")
        self.assertEqual(self.hub.terminal.mode, "live")
        self.assertFalse(self.gateways[0][1].connected)  # the paper connection was closed
        self.assertEqual(self.hub.switch("live")["mode"], "live")  # switching to the current mode changes nothing
        self.assertEqual(self.hub.epoch, 2)

    def test_each_mode_keeps_its_own_account_data(self):
        self.hub.terminal.submit({"symbol": "NVDA", "side": "buy", "quantity": "2", "request_id": "debug-order"})
        self.hub.switch("paper")
        self.assertEqual(self.hub.terminal.broker.get_order_history(), ())
        self.hub.switch("debug")
        self.assertEqual(len(self.hub.terminal.broker.get_order_history()), 1)

    def test_a_failed_connection_leaves_the_current_mode_alone(self):
        self.offline = True
        with self.assertRaisesRegex(ConnectionError, "TWS is not running"):
            self.hub.switch("live")
        self.assertEqual(self.hub.terminal.mode, "debug")
        self.assertEqual(self.hub.epoch, 0)
        with self.assertRaises(ValueError):
            self.hub.switch("bogus")

    def test_restart_remembers_paper_but_never_reopens_live_on_its_own(self):
        self.hub.switch("paper")
        self.hub.close()
        again = build_hub(self.folder.name, gateway_factory=lambda mode: StubGateway(), strategies_dir=self.folder.name + "/strategies")
        again.start()
        self.addCleanup(again.close)
        self.assertEqual(again.terminal.mode, "paper")
        again.switch("live")
        again.close()
        third = build_hub(self.folder.name, gateway_factory=lambda mode: StubGateway(), strategies_dir=self.folder.name + "/strategies")
        third.start()
        self.addCleanup(third.close)
        self.assertEqual(third.terminal.mode, "paper")

    def test_mode_endpoints(self):
        server = make_server(0, self.hub)
        Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (server.shutdown(), server.server_close()))

        def call(path, data=None):
            conn = HTTPConnection("127.0.0.1", server.server_port, timeout=10)
            conn.request("GET" if data is None else "POST", path, body=json.dumps(data) if data is not None else None,
                         headers={"Content-Type": "application/json"})
            response = conn.getresponse()
            return response.status, json.loads(response.read())
        self.assertEqual(call("/api/mode")[1]["mode"], "debug")
        self.assertEqual(call("/api/ticks", {})[0], 400)  # a real-time market cannot be stepped
        self.assertEqual(call("/api/mode", {"mode": "paper"})[1]["mode"], "paper")
        code, clock = call("/api/clock")
        self.assertEqual((code, clock["mode"], clock["epoch"]), (200, "paper", 1))
        self.offline = True
        self.assertEqual(call("/api/mode", {"mode": "live"})[0], 503)
        self.assertEqual(call("/api/mode", {"mode": "nope"})[0], 400)


if __name__ == "__main__":
    unittest.main()
