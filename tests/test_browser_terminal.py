import json
import unittest
from http.client import HTTPConnection
from threading import Thread

from backend.app.data_access.in_memory_document_store import InMemoryDocumentStore
from backend.server import Terminal, make_server


class TerminalApiTests(unittest.TestCase):
    def setUp(self):
        self.store = InMemoryDocumentStore()
        self.server = make_server(0, Terminal(self.store))
        self.thread = Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.thread.join()
        self.server.server_close()

    def call(self, path, data=None):
        client = HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        try:
            client.request("GET" if data is None else "POST", path,
                           body=json.dumps(data) if data is not None else None,
                           headers={"Content-Type": "application/json"})
            response = client.getresponse()
            return response.status, json.loads(response.read())
        finally:
            client.close()

    def test_order_retry_updates_position_once_and_tick_survives_restart(self):
        request = {"symbol": "AAPL", "quantity": "1", "side": "buy", "request_id": "apple-one"}
        code, response = self.call("/api/orders", request)
        self.assertEqual(code, 200)
        self.assertEqual(response["order"]["status"], "filled")
        self.assertEqual(self.call("/api/orders", request)[1]["order"], response["order"])
        _, before = self.call("/api/workspace?symbol=AAPL&interval=5m")
        self.assertEqual(len(before["orders"]), 1)
        self.assertEqual(before["positions"][0]["quantity"], "1")
        self.assertEqual(self.call("/api/ticks", {})[0], 200)
        restored = Terminal(self.store).snapshot("AAPL", "5m")
        self.assertEqual(restored["cash"], before["cash"])
        self.assertEqual(restored["clock"], before["clock"] + 60)
        quote = next(q for q in restored["watchlist"] if q["symbol"] == "AAPL")
        self.assertEqual(restored["bars"][-1]["close"], quote["price"])
        self.assertEqual(restored["positions"][0]["value"], quote["price"])

    def test_open_limit_can_be_cancelled_and_invalid_input_is_rejected(self):
        request = {"symbol": "NVDA", "quantity": "2", "side": "buy", "type": "limit",
                   "limit_price": "1", "request_id": "bid"}
        code, response = self.call("/api/orders", request)
        self.assertEqual(code, 200)
        order = response["order"]
        self.assertEqual(order["status"], "new")
        self.assertEqual(self.call("/api/orders/" + order["order_id"] + "/cancel", {})[0], 200)
        self.assertEqual(self.call("/api/orders", dict(request, quantity="Infinity"))[0], 400)
        self.assertEqual(self.call("/api/workspace?interval=invalid")[0], 400)
        _, state = self.call("/api/workspace")
        self.assertEqual(state["orders"][0]["status"], "cancelled")
        self.assertEqual(state["cash"], "100000")
