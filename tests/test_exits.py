import json
import unittest
from http.client import HTTPConnection
from threading import Thread

from backend.app.data_access.in_memory_document_store import InMemoryDocumentStore
from backend.server import Terminal, make_server


class ExitTests(unittest.TestCase):
    def setUp(self):
        self.store = InMemoryDocumentStore()
        self.terminal = Terminal(self.store)
        self.terminal.submit({"symbol": "AAPL", "side": "buy", "quantity": "3", "request_id": "open-apple"})
        self.last = float(self.terminal.feed.get_live_quote("AAPL").last.amount())

    def held(self):
        return self.terminal.held("AAPL")

    def test_close_position_sells_everything_and_clears_levels(self):
        self.terminal.set_exits("AAPL", {"tp": self.last + 5, "sl": self.last - 5})
        self.assertEqual(self.terminal.close_position("AAPL")["order"]["status"], "filled")
        self.assertEqual(self.held(), 0)
        self.assertEqual(self.terminal.exits.exits, {})
        with self.assertRaises(ValueError):
            self.terminal.close_position("AAPL")

    def test_levels_must_be_on_the_correct_side_of_the_price(self):
        for bad in ({"tp": self.last - 1}, {"sl": self.last + 1}, {"tp": -3}, {"tp": "high"}, {"sl": True}):
            with self.assertRaises(ValueError, msg=bad):
                self.terminal.set_exits("AAPL", bad)
        with self.assertRaises(ValueError):
            self.terminal.set_exits("MSFT", {"tp": 999})  # nothing held
        self.assertEqual(self.terminal.set_exits("AAPL", {"tp": self.last + 2, "sl": self.last - 2})["exits"],
                         {"tp": round(self.last + 2, 2), "sl": round(self.last - 2, 2)})
        self.assertEqual(self.terminal.set_exits("AAPL", {})["exits"], {})  # clears both

    def test_stop_loss_or_take_profit_closes_the_position_when_reached(self):
        self.terminal.set_exits("AAPL", {"tp": self.last + 0.5, "sl": self.last - 0.5})
        for _ in range(600):
            self.terminal.advance()
            if self.held() == 0:
                break
        self.assertEqual(self.held(), 0)
        self.assertEqual(self.terminal.exits.exits, {})
        sells = [o for o in self.terminal.broker.get_order_history() if o.order_side.value == "sell"]
        self.assertEqual(len(sells), 1)

    def test_levels_survive_restart_and_are_dropped_if_the_position_is_gone(self):
        self.terminal.set_exits("AAPL", {"tp": self.last + 50})
        self.assertIn("AAPL", Terminal(self.store).exits.exits)
        self.terminal.submit({"symbol": "AAPL", "side": "sell", "quantity": "3", "request_id": "manual-out"})
        self.terminal.advance()
        self.assertEqual(self.terminal.exits.exits, {})

    def test_snapshot_reports_levels(self):
        self.terminal.set_exits("AAPL", {"sl": self.last - 3})
        self.assertIn("AAPL", self.terminal.snapshot("AAPL", "1m")["exits"])


class ExitApiTests(unittest.TestCase):
    def setUp(self):
        self.terminal = Terminal(InMemoryDocumentStore())
        self.server = make_server(0, self.terminal)
        Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def call(self, path, data):
        client = HTTPConnection("127.0.0.1", self.server.server_port, timeout=10)
        try:
            client.request("POST", path, body=json.dumps(data), headers={"Content-Type": "application/json"})
            response = client.getresponse()
            return response.status, json.loads(response.read())
        finally:
            client.close()

    def test_endpoints(self):
        self.assertEqual(self.call("/api/positions/AAPL/close", {})[0], 400)  # nothing held
        self.call("/api/orders", {"symbol": "AAPL", "side": "buy", "quantity": "1", "request_id": "one"})
        last = float(self.terminal.feed.get_live_quote("AAPL").last.amount())
        self.assertEqual(self.call("/api/positions/AAPL/exits", {"tp": last + 3, "sl": last - 3})[0], 200)
        self.assertEqual(self.call("/api/positions/AAPL/exits", {"tp": last - 3})[0], 400)
        code, body = self.call("/api/positions/AAPL/close", {})
        self.assertEqual((code, body["order"]["status"]), (200, "filled"))
        self.assertEqual(self.call("/api/positions/bad!/close", {})[0], 404)


if __name__ == "__main__":
    unittest.main()
