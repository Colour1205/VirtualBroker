import json
import tempfile
import unittest
from http.client import HTTPConnection
from pathlib import Path
from threading import Thread

from backend.app.backtesting.engine import run_backtest
from backend.app.data_access.in_memory_document_store import InMemoryDocumentStore
from backend.app.sdk import indicators
from backend.app.sdk.base_strategy import BaseStrategy, Param
from backend.app.sdk.strategy_loader import StrategyRegistry
from backend.server import Terminal, make_server


def bars_from(closes):
    return [{"time": 1_000_000 + 60 * i, "open": c, "high": c + 1, "low": c - 1, "close": c, "volume": 100}
            for i, c in enumerate(closes)]


class BuyThenSell(BaseStrategy):
    """Buys on bar 1 and sells on bar 3, so fills land on the opens of bars 2 and 4."""
    def on_bar(self, ctx):
        if ctx.index == 1:
            ctx.buy()
        elif ctx.index == 3:
            ctx.close()


class IndicatorTests(unittest.TestCase):
    def test_sma_and_ema_warm_up_with_none(self):
        self.assertEqual(indicators.sma([1, 2, 3, 4], 2), [None, 1.5, 2.5, 3.5])
        self.assertEqual(indicators.ema([1, 2, 3, 4], 2), [None, 1.5, 2.5, 3.5])

    def test_rsi_is_100_for_a_rising_series_and_bounded(self):
        rising = indicators.rsi(list(range(1, 40)), 14)
        self.assertEqual(rising[14], 100.0)
        mixed = [v for v in indicators.rsi([5, 6, 5, 7, 6, 8, 7, 9, 5, 4, 6, 5, 7, 6, 8, 3, 9], 5) if v is not None]
        self.assertTrue(all(0 <= v <= 100 for v in mixed))

    def test_bollinger_bands_surround_the_average(self):
        mid, upper, lower = indicators.bollinger([1, 2, 3, 4, 5, 6], 3, 2)
        self.assertEqual(mid[2], 2)
        self.assertAlmostEqual(upper[2] - mid[2], mid[2] - lower[2])
        self.assertIsNone(upper[1])


class EngineTests(unittest.TestCase):
    def test_orders_fill_at_the_next_open_with_costs(self):
        bars = bars_from([100, 100, 110, 120, 130, 130])
        result = run_backtest(BuyThenSell(), bars, capital=1000, commission_bps=0, slippage_bps=0)
        self.assertEqual([(m["side"], m["price"]) for m in result["markers"]], [("buy", 110), ("sell", 130)])
        self.assertEqual(len(result["trades"]), 1)
        self.assertAlmostEqual(result["metrics"]["final_equity"], 1000 / 110 * 130)
        costly = run_backtest(BuyThenSell(), bars, capital=1000, commission_bps=10, slippage_bps=10)
        self.assertLess(costly["metrics"]["final_equity"], result["metrics"]["final_equity"])

    def test_open_position_is_marked_to_the_last_close(self):
        class BuyOnly(BaseStrategy):
            def on_bar(self, ctx):
                if ctx.index == 0:
                    ctx.buy()
        result = run_backtest(BuyOnly(), bars_from([100, 100, 200]), capital=1000, commission_bps=0, slippage_bps=0)
        trade = result["trades"][0]
        self.assertTrue(trade["open"])
        self.assertAlmostEqual(trade["pnl"], 1000.0)
        json.dumps(result, allow_nan=False)

    def test_invalid_input_is_rejected(self):
        with self.assertRaises(ValueError):
            run_backtest(BuyThenSell(), bars_from([1]))
        with self.assertRaises(ValueError):
            BuyThenSell(unknown=1)

    def test_param_ranges_are_enforced(self):
        class Tuned(BaseStrategy):
            params = {"n": Param(5, 2, 10, 1)}
        self.assertEqual(Tuned(n="7").p["n"], 7)
        with self.assertRaises(ValueError):
            Tuned(n=99)


class RegistryTests(unittest.TestCase):
    def test_bundled_strategies_load_and_broken_files_are_reported(self):
        self.assertGreaterEqual(len(StrategyRegistry().strategies), 4)
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "broken.py").write_text("raise RuntimeError('boom')")
            Path(folder, "empty.py").write_text("x = 1")
            registry = StrategyRegistry(folder)
            self.assertEqual(registry.strategies, {})
            self.assertIn("RuntimeError", registry.errors["broken"])
            self.assertIn("BaseStrategy", registry.errors["empty"])


class BacktestApiTests(unittest.TestCase):
    def setUp(self):
        self.server = make_server(0, Terminal(InMemoryDocumentStore()))
        self.thread = Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.thread.join()
        self.server.server_close()

    def call(self, path, data=None):
        client = HTTPConnection("127.0.0.1", self.server.server_port, timeout=20)
        try:
            client.request("GET" if data is None else "POST", path, body=json.dumps(data) if data is not None else None,
                           headers={"Content-Type": "application/json"})
            response = client.getresponse()
            return response.status, json.loads(response.read())
        finally:
            client.close()

    def test_strategies_are_listed_with_source(self):
        code, body = self.call("/api/strategies")
        self.assertEqual(code, 200)
        ids = {s["id"] for s in body["strategies"]}
        self.assertIn("sma_crossover", ids)
        code, source = self.call("/api/strategies/sma_crossover/source")
        self.assertEqual(code, 200)
        self.assertIn("class SmaCrossover", source["source"])
        self.assertEqual(self.call("/api/strategies/nope/source")[0], 404)
        self.assertEqual(self.call("/api/strategies/..%2Fserver/source")[0], 404)

    def test_backtest_returns_bars_trades_and_metrics_without_touching_the_account(self):
        request = {"strategy": "rsi_reversion", "symbol": "NVDA", "interval": "5m", "bars": 600}
        code, result = self.call("/api/backtests", request)
        self.assertEqual(code, 200)
        self.assertEqual(len(result["bars"]), 600)
        self.assertEqual(len(result["equity"]), 600)
        self.assertIn("total_return", result["metrics"])
        _, state = self.call("/api/workspace")
        self.assertEqual(state["orders"], [])
        self.assertEqual(state["cash"], "100000")

    def test_backtest_validation(self):
        base = {"strategy": "sma_crossover", "symbol": "NVDA", "interval": "5m"}
        for bad in (dict(base, strategy="missing"), dict(base, symbol="ZZZZ"), dict(base, interval="2m"),
                    dict(base, bars=5), dict(base, capital=-1), dict(base, params={"fast": 9999}),
                    dict(base, params={"nope": 1}), dict(base, params=[1])):
            self.assertEqual(self.call("/api/backtests", bad)[0], 400, bad)

    def test_long_intervals_are_capped_so_requests_stay_fast(self):
        _, result = self.call("/api/backtests", {"strategy": "sma_crossover", "symbol": "AAPL", "interval": "1h", "bars": 3000})
        self.assertEqual(len(result["bars"]), 400)


class StrategyRunnerTests(unittest.TestCase):
    def setUp(self):
        self.store = InMemoryDocumentStore()
        self.terminal = Terminal(self.store)

    def start(self, **extra):
        return self.terminal.runner.start({"strategy": "rsi_reversion", "symbol": "NVDA", "interval": "1m",
                                           "allocation": 5000, "params": {"oversold": 50}, **extra})

    def test_run_trades_through_the_paper_broker_and_survives_restart(self):
        run = self.start()
        for _ in range(150):
            self.terminal.advance()
        self.assertGreater(len(self.terminal.broker.get_order_history()), 0)
        view = self.terminal.runner.describe()["runs"][0]
        cash_spent = 100000 - float(self.terminal.broker.balance.to_decimal())
        self.assertAlmostEqual(view["allocation"] - view["cash"], cash_spent, places=4)
        self.assertEqual(Terminal(self.store).runner.runs[0]["id"], run["id"])

    def test_swap_keeps_position_and_kill_switch_closes_it(self):
        run = self.start()
        for _ in range(150):
            self.terminal.advance()
        self.terminal.runner.swap(run["id"], {"strategy": "sma_crossover"})
        self.assertEqual(self.terminal.runner.runs[0]["strategy"], "sma_crossover")
        self.terminal.runner.kill(close_positions=True)
        view = self.terminal.runner.describe()["runs"][0]
        self.assertEqual((view["status"], view["position"]), ("stopped", 0.0))
        self.terminal.runner.remove(run["id"])
        self.assertEqual(self.terminal.runner.runs, [])

    def test_validation_and_limits(self):
        for bad in ({"strategy": "nope"}, {"symbol": "ZZZ"}, {"interval": "3m"}, {"allocation": 10},
                    {"allocation": 10_000_000}, {"params": {"oversold": 999}}):
            with self.assertRaises(ValueError, msg=bad):
                self.start(**bad)
        self.start()
        with self.assertRaises(ValueError):
            self.terminal.runner.stop("deadbeef")


if __name__ == "__main__":
    unittest.main()
