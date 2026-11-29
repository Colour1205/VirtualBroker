import json
import tempfile
import unittest
from http.client import HTTPConnection
from pathlib import Path
from threading import Thread

from backend.app.data_access.in_memory_document_store import InMemoryDocumentStore
from backend.app.sdk.strategy_loader import StrategyRegistry
from backend.server import LiveClock, Terminal, make_server

GOOD = '''from backend.app.sdk.base_strategy import BaseStrategy

class Mine(BaseStrategy):
    name = "Mine"
    def on_bar(self, ctx):
        pass
'''


class ImportTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.registry = StrategyRegistry(self.folder.name)

    def tearDown(self):
        self.folder.cleanup()

    def test_valid_file_is_saved_and_loaded(self):
        result = self.registry.import_source("My Strategy.py", GOOD)
        self.assertEqual(result["imported"], "my_strategy")
        self.assertIn("my_strategy", self.registry.strategies)
        self.assertTrue(Path(self.folder.name, "my_strategy.py").exists())

    def test_bad_files_are_rejected_and_leave_the_folder_unchanged(self):
        for name, source in (("syntax.py", "def broken(:"), ("empty.py", "x = 1"), ("boom.py", "raise RuntimeError('x')"),
                             ("../escape.py", "x = 1"), ("9.py", GOOD)):
            with self.assertRaises(ValueError, msg=name):
                self.registry.import_source(name, source)
        self.assertEqual(list(Path(self.folder.name).glob("*.py")), [])

    def test_existing_file_needs_overwrite_and_failed_replace_restores_it(self):
        self.registry.import_source("mine.py", GOOD)
        with self.assertRaises(ValueError):
            self.registry.import_source("mine.py", GOOD)
        with self.assertRaises(ValueError):
            self.registry.import_source("mine.py", "raise RuntimeError('x')", overwrite=True)
        self.assertEqual(Path(self.folder.name, "mine.py").read_text(), GOOD)
        self.assertIn("mine", self.registry.strategies)

    def test_size_limit(self):
        with self.assertRaises(ValueError):
            self.registry.import_source("big.py", GOOD + "#" * 200_000)


class RiskTests(unittest.TestCase):
    def setUp(self):
        self.store = InMemoryDocumentStore()
        self.terminal = Terminal(self.store)

    def buy(self, quantity, key, symbol="AAPL"):
        return self.terminal.submit({"symbol": symbol, "side": "buy", "quantity": quantity, "request_id": key})

    def test_no_limits_are_applied_until_the_user_sets_them(self):
        self.assertEqual({k: v for k, v in self.terminal.risk.limits.items() if k != "halted"},
                         {"portfolio_share_pct": None, "daily_loss_limit": None})
        self.assertEqual(self.buy("200", "huge", symbol="NVDA")["order"]["status"], "filled")  # about 27,000 dollars
        self.assertEqual(self.buy("300", "bigger", symbol="NVDA")["order"]["status"], "filled")  # position now over 50,000

    def test_blank_clears_a_limit_and_old_default_limits_are_not_resurrected(self):
        self.terminal.risk.update({"portfolio_share_pct": 50})
        self.terminal.risk.update({"portfolio_share_pct": None})
        self.assertIsNone(Terminal(self.store).risk.limits["portfolio_share_pct"])
        old = InMemoryDocumentStore()  # a document written by the first version, which saved its own defaults
        old.compare_and_swap("risk_limits", {"_id": "paper", "version": 1, "max_order_notional": 25000.0,
                                             "max_position_notional": 50000.0, "daily_loss_limit": 5000.0,
                                             "halted": False, "day": 1, "day_start": 100000.0}, 0)
        self.assertNotIn("max_position_notional", Terminal(old).risk.limits)

    def test_portfolio_share_sets_what_a_new_run_can_use(self):
        self.terminal.risk.update({"portfolio_share_pct": 10})
        cash = float(self.terminal.broker.balance.to_decimal())
        run = self.terminal.runner.start({"strategy": "rsi_reversion", "symbol": "NVDA", "interval": "1m"})
        self.assertAlmostEqual(run["allocation"], cash * 0.1, places=1)

    def test_halt_blocks_buys_but_not_sells(self):
        self.buy("1", "first")
        self.terminal.risk.update({"halted": True})
        with self.assertRaisesRegex(ValueError, "halted"):
            self.buy("1", "second")
        sell = self.terminal.submit({"symbol": "AAPL", "side": "sell", "quantity": "1", "request_id": "out"})
        self.assertEqual(sell["order"]["status"], "filled")

    def test_retrying_a_filled_order_is_not_rechecked(self):
        first = self.buy("1", "retry-me")
        self.terminal.risk.update({"halted": True})
        self.assertEqual(self.buy("1", "retry-me")["order"], first["order"])

    def test_daily_loss_limit_pauses_buying(self):
        self.terminal.risk.status(self.terminal.feed.clock)  # fixes the day's starting equity
        self.terminal.risk.update({"daily_loss_limit": 1})
        self.terminal.risk.day_start += 5  # pretend the account is already down 5 dollars today
        with self.assertRaisesRegex(ValueError, "Daily loss limit"):
            self.buy("1", "after-loss")

    def test_limits_persist_and_validate(self):
        self.terminal.risk.update({"portfolio_share_pct": 40})
        self.assertEqual(Terminal(self.store).risk.limits["portfolio_share_pct"], 40)
        for bad in ({"portfolio_share_pct": 150}, {"portfolio_share_pct": -1}, {"daily_loss_limit": "x"}, {"halted": "yes"}):
            with self.assertRaises(ValueError):
                self.terminal.risk.update(bad)

    def test_runner_orders_pass_through_the_same_checks(self):
        self.terminal.risk.update({"halted": True})
        self.terminal.runner.start({"strategy": "rsi_reversion", "symbol": "NVDA", "interval": "1m",
                                    "allocation": 5000, "params": {"oversold": 50}})
        for _ in range(60):
            self.terminal.advance()
        self.assertEqual(self.terminal.broker.get_order_history(), ())
        self.assertTrue(any("not placed" in e["text"] for e in self.terminal.runner.runs[0]["log"]))

    def test_reconcile_stops_runs_that_claim_missing_shares(self):
        run = self.terminal.runner.start({"strategy": "rsi_reversion", "symbol": "NVDA", "interval": "1m", "allocation": 5000})
        self.terminal.runner.runs[0]["position"] = 5.0  # the account holds no NVDA
        self.terminal.runner.reconcile()
        self.assertEqual(self.terminal.runner.runs[0]["status"], "stopped")
        self.assertEqual(run["id"], self.terminal.runner.runs[0]["id"])


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.terminal = Terminal(InMemoryDocumentStore(), strategies_dir=tempfile.mkdtemp())
        self.server = make_server(0, self.terminal)
        Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def call(self, path, data=None):
        client = HTTPConnection("127.0.0.1", self.server.server_port, timeout=10)
        try:
            client.request("GET" if data is None else "POST", path, body=json.dumps(data) if data is not None else None,
                           headers={"Content-Type": "application/json"})
            response = client.getresponse()
            return response.status, json.loads(response.read())
        finally:
            client.close()

    def test_import_endpoint_accepts_files_larger_than_the_default_body_limit(self):
        source = GOOD + "# padding\n" * 1500  # over 8 KB
        code, body = self.call("/api/strategies/import", {"filename": "padded.py", "source": source})
        self.assertEqual(code, 200)
        self.assertEqual(body["imported"], "padded")
        self.assertEqual(self.call("/api/strategies/import", {"filename": "padded.py", "source": source})[0], 400)

    def test_risk_and_clock_endpoints(self):
        code, risk = self.call("/api/risk", {"halted": True, "portfolio_share_pct": 50})
        self.assertEqual((code, risk["halted"], risk["portfolio_share_pct"]), (200, True, 50))
        self.assertEqual(self.call("/api/risk", {"halted": 3})[0], 400)
        code, clock = self.call("/api/clock")
        self.assertEqual(code, 200)
        self.call("/api/ticks", {})
        self.assertEqual(self.call("/api/clock")[1]["clock"], clock["clock"] + 60)

    def test_live_clock_advances_the_market_without_any_request(self):
        before = self.terminal.feed.clock
        thread = LiveClock(self.terminal, 0.05)
        thread.start()
        deadline = 100
        while self.terminal.feed.clock == before and deadline:
            thread.join(0.05)
            deadline -= 1
        thread.stop_event.set()
        self.assertGreater(self.terminal.feed.clock, before)


if __name__ == "__main__":
    unittest.main()
