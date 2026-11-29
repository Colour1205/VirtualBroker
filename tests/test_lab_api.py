import json
import time
import unittest
from datetime import datetime, timezone
from http.client import HTTPConnection
from threading import Thread

from backend.app.data_access.in_memory_document_store import InMemoryDocumentStore
from backend.app.interface_adapters.market_data_providers.live_simulation import LiveSimulation, MINUTE_MS
from backend.app.interface_adapters.market_data_providers.terminal_simulation import TerminalSimulation
from backend.server import Terminal, make_server
from test_ibkr import NOW, Base, FakeBar

START = TerminalSimulation.start_time
DAY = 86_400


class Clock:
    def __init__(self, ms):
        self.ms = ms

    def __call__(self):
        return self.ms


class LabApiTests(unittest.TestCase):
    """The lab over HTTP, on a simulated market whose clock is frozen so the data never changes between runs."""

    def setUp(self):
        self.clock = Clock(START * 1000 + 6 * DAY * 1000)
        self.session = Terminal(InMemoryDocumentStore(), feed=LiveSimulation(now_ms=self.clock))
        self.server = make_server(0, self.session)
        Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def call(self, path, data=None):
        conn = HTTPConnection("127.0.0.1", self.server.server_port, timeout=30)
        try:
            conn.request("GET" if data is None else "POST", path, body=json.dumps(data) if data is not None else None,
                         headers={"Content-Type": "application/json"})
            response = conn.getresponse()
            return response.status, json.loads(response.read())
        finally:
            conn.close()

    def finish(self, job_id, timeout=60):
        deadline = time.time() + timeout
        while time.time() < deadline:
            code, job = self.call(f"/api/lab/jobs/{job_id}")
            self.assertEqual(code, 200)
            if job["status"] in ("done", "error", "cancelled"):
                return job
            time.sleep(0.05)
        self.fail("the run did not finish")

    def run_job(self, **request):
        code, started = self.call("/api/lab/run", request)
        self.assertEqual(code, 200, started)
        return self.finish(started["job"])

    # ---- the period control ----
    def test_window_fills_in_the_missing_field_from_any_two(self):
        now = self.session.feed.clock
        _, w = self.call("/api/lab/window", {"interval": "5m", "end": now, "duration": 2 * DAY})
        self.assertEqual((w["start"], w["duration"]), (now - 2 * DAY, 2 * DAY))
        _, w = self.call("/api/lab/window", {"interval": "5m", "start": now - 3 * DAY, "end": now - DAY})
        self.assertEqual(w["duration"], 2 * DAY)
        _, w = self.call("/api/lab/window", {"interval": "1h", "start": now - 5 * DAY, "duration": DAY})
        self.assertEqual(w["end"], now - 4 * DAY)
        _, w = self.call("/api/lab/window", {"interval": "5m"})  # nothing given: the last 7 days
        self.assertEqual((w["end"], w["duration"]), (now, 7 * DAY))

    def test_window_errors_are_plain_language_400s(self):
        self.assertEqual(self.call("/api/lab/window", {"interval": "2x"})[0], 400)
        code, body = self.call("/api/lab/window", {"interval": "1m", "duration": 60})
        self.assertEqual(code, 400)
        self.assertTrue(body["error"])
        self.assertEqual(self.call("/api/lab/window", {"interval": "1m", "duration": 400 * DAY})[0], 400)

    def test_a_pool_window_has_no_bar_limit_but_a_normal_window_does(self):
        long_pool = {"interval": "5m", "duration": 2000 * DAY}
        self.assertEqual(self.call("/api/lab/window", long_pool)[0], 400)
        code, body = self.call("/api/lab/window", {**long_pool, "pool": True})
        self.assertEqual(code, 200)
        self.assertGreater(body["bars"], 60_000)

    # ---- the four tools ----
    def test_backtest_over_an_exact_range(self):
        now = self.session.feed.clock
        job = self.run_job(kind="backtest", strategy="sma_crossover", symbol="NVDA", interval="5m",
                           start=now - 2 * DAY, end=now - DAY)
        self.assertEqual(job["status"], "done", job.get("error"))
        result = job["result"]
        self.assertGreaterEqual(result["bars"][0]["time"], now - 2 * DAY)
        self.assertLess(result["bars"][-1]["time"], now - DAY)
        self.assertEqual(result["window"]["duration"], DAY)
        self.assertIn("total_return", result["metrics"])

    def test_auto_backtest_is_reproducible_with_a_seed(self):
        request = dict(kind="auto_backtest", strategy="rsi_reversion", symbol="AAPL", interval="15m", slice_duration=6 * 3600,
                       iterations=4, pool_duration=3 * DAY, seed=7, params={"oversold": 50})
        first, second = self.run_job(**request), self.run_job(**request)
        self.assertEqual(first["status"], "done", first.get("error"))
        self.assertEqual([s["start"] for s in first["result"]["slices"]], [s["start"] for s in second["result"]["slices"]])
        self.assertEqual(first["result"]["seed"], 7)
        self.assertIn("profitable_pct", first["result"]["summary"])
        self.assertEqual(first["progress"]["done"], first["progress"]["total"])

    def test_train_checks_the_tuned_parameters_on_unseen_data(self):
        job = self.run_job(kind="train", strategy="sma_crossover", symbol="NVDA", interval="15m",
                           window={"duration": 4 * DAY}, iterations=12, min_trades=1, top_k=3, seed=3,
                           optimize={"fast": {"min": 3, "max": 20, "step": 1}, "slow": {"min": 20, "max": 60, "step": 2}})
        self.assertEqual(job["status"], "done", job.get("error"))
        result = job["result"]
        self.assertEqual(result["split"], 0.75)
        self.assertLessEqual(result["train_window"]["end"], result["validation_window"]["start"])
        self.assertTrue(result["leaderboard"] and "validation" in result["leaderboard"][0])
        self.assertIn(result["verdict"]["verdict"], {"holds_up", "possibly_overfit", "overfit", "inconclusive"})
        self.assertIn("label", result["sensitivity"])

    def test_auto_train_uses_only_a_duration_and_can_save_a_passing_result(self):
        job = self.run_job(kind="auto_train", strategy="bollinger_reversion", symbol="MSFT", interval="15m", duration=4 * DAY,
                           save_if_passes=True, seed=5)
        self.assertIn(job["status"], ("done", "error"))
        if job["status"] == "done":
            saved = job["result"].get("saved_profile_id")
            self.assertEqual(bool(saved), job["result"]["verdict"]["verdict"] == "holds_up")
        else:  # a strategy may simply not trade enough in this synthetic period; the message must say so
            self.assertIn("trades", job["error"])

    def test_bad_requests_are_rejected_before_anything_runs(self):
        self.assertEqual(self.call("/api/lab/run", {"kind": "nope"})[0], 400)
        job = self.run_job(kind="backtest", strategy="missing", symbol="NVDA", interval="5m")
        self.assertEqual(job["status"], "error")
        self.assertEqual(self.call("/api/lab/jobs/000000000000")[0], 400)

    # ---- saved parameter sets ----
    def test_profiles_can_be_saved_listed_and_deleted(self):
        body = {"strategy": "sma_crossover", "name": "Fast cross", "params": {"fast": 8, "slow": 40}, "symbol": "NVDA",
                "interval": "5m", "window": {"start": 1, "end": 2}, "metrics": {"total_return": 0.01}, "objective": "sharpe"}
        code, saved = self.call("/api/lab/profiles", body)
        self.assertEqual((code, saved["params"]), (200, {"fast": 8, "slow": 40}))
        _, listed = self.call("/api/lab/profiles?strategy=sma_crossover")
        self.assertEqual([p["id"] for p in listed["profiles"]], [saved["id"]])
        self.assertEqual(self.call("/api/lab/profiles?strategy=rsi_reversion")[1]["profiles"], [])
        self.assertEqual(self.call(f"/api/lab/profiles/{saved['id']}/delete", {})[1], {"deleted": True})
        self.assertEqual(self.call("/api/lab/profiles?strategy=sma_crossover")[1]["profiles"], [])

    def test_a_profile_with_out_of_range_parameters_is_refused(self):
        body = {"strategy": "sma_crossover", "name": "Bad", "params": {"fast": 9999}, "symbol": "NVDA", "interval": "5m"}
        self.assertEqual(self.call("/api/lab/profiles", body)[0], 400)
        self.assertEqual(self.call("/api/lab/profiles", {"strategy": "sma_crossover"})[0], 400)


class ProfileMetricsTests(unittest.TestCase):
    def test_auto_saved_profiles_use_the_same_metrics_shape_as_hand_saved_ones(self):
        from backend.app.backtesting.lab import profile_metrics
        best = {"train": {"score": 2.5, "metrics": {"total_return": 0.2}}, "validation": {"score": 1.5, "metrics": {"total_return": 0.1}},
                "degradation": 0.4}
        self.assertEqual(profile_metrics(best, {"verdict": "holds_up"}),
                         {"train": {"score": 2.5, "total_return": 0.2}, "validation": {"score": 1.5, "total_return": 0.1},
                          "degradation": 0.4, "verdict": "holds_up"})


class StepRangeTests(unittest.TestCase):
    def test_stepped_simulation_answers_a_date_range_with_finished_candles(self):
        sim = TerminalSimulation(600)
        start = sim.start_time + 60 * 100
        rows = sim.history_range("NVDA", "5m", start, sim.start_time + 60 * 400)
        self.assertTrue(rows)
        self.assertTrue(all(start <= r["time"] < sim.start_time + 60 * 400 for r in rows))
        self.assertTrue(all((r["time"] - sim.start_time) % 300 == 0 for r in rows))
        newest = sim.history("NVDA", "5m", 10)
        shared = {r["time"]: r for r in rows}
        self.assertTrue(all(shared[b["time"]] == b for b in newest if b["time"] in shared))
        ahead = sim.history_range("NVDA", "5m", sim.start_time + 60 * 590, sim.start_time + 60 * 9000)
        self.assertTrue(all(r["time"] + 300 <= sim.start_time + 60 * 601 for r in ahead))  # nothing from the future


class IbkrRangeTests(Base):
    def test_a_long_range_is_fetched_in_chunks_merged_and_trimmed_to_finished_candles(self):
        _, feed = self.feed()
        pauses = []
        feed.pause = pauses.append
        step = 300
        end = NOW - NOW % step  # the newest candle that is still open starts here
        start = end - 10 * DAY
        newer = [FakeBar(end - step * i, 100 + i) for i in range(0, 5)][::-1] + [FakeBar(end - step * 3, 999)]  # a duplicate time
        older = [FakeBar(end - 7 * DAY - step * i, 50 + i) for i in range(0, 4)][::-1]
        self.ib.history_results = [newer, older]
        bars = feed.history_range("AAPL", "5m", start, end + step)
        calls = self.ib.history_calls
        self.assertEqual(len(calls), 2)
        self.assertEqual([c[1]["durationStr"] for c in calls], ["7 D", "4 D"])  # the newest chunk ends at "now", 30 s into a candle, so the rest rounds up
        self.assertIsInstance(calls[0][1]["endDateTime"], datetime)
        self.assertEqual(calls[0][1]["endDateTime"].tzinfo, timezone.utc)
        self.assertEqual(len(pauses), 1)
        times = [b["time"] for b in bars]
        self.assertEqual(times, sorted(set(times)))
        self.assertTrue(all(b["time"] + step <= NOW for b in bars))  # the forming candle is excluded
        self.assertIn(end - 7 * DAY, times)

    def test_an_empty_answer_is_a_plain_error(self):
        _, feed = self.feed()
        feed.pause = lambda s: None
        self.ib.history_results = [[]]
        with self.assertRaisesRegex(ValueError, "No historical data"):
            feed.history_range("AAPL", "1h", NOW - 3600 * 5, NOW)


if __name__ == "__main__":
    unittest.main()
