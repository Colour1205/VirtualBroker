import math
import random
import threading
import unittest

from backend.app.backtesting import optimizer, robustness, windows
from backend.app.backtesting.engine import run_backtest
from backend.app.backtesting.jobs import JobManager
from backend.app.backtesting.lab import LabCancelled, StrategyLab
from backend.app.backtesting.profiles import ProfileStore
from backend.app.data_access.in_memory_document_store import InMemoryDocumentStore
from backend.app.sdk.base_strategy import BaseStrategy, Param
from backend.app.sdk.strategy_loader import StrategyRegistry

NOW = 1_700_000_000 // 3600 * 3600
DAY = 86_400
MINUTES = 100 * 24 * 60
ORIGIN = NOW - MINUTES * 60


def _minute_series():
    """One shared 1-minute price path (mean-reverting around a drifting level) so every test sees the same market."""
    rng, x, closes = random.Random(7), 0.0, []
    for i in range(MINUTES):
        x += -0.02 * x + rng.gauss(0, 0.0015)
        closes.append(100 * math.exp(x + 0.04 * math.sin(i / 400)))
    return closes


MINUTE_CLOSES = _minute_series()


def make_provider(shift_after=None):
    """Deterministic provider. ``shift_after`` perturbs every price from that time on."""
    calls = []

    def provider(symbol, interval, start, end):
        calls.append((symbol, interval, start, end))
        step = windows.interval_seconds(interval)
        first = max(windows.snap_up(start, step), windows.snap_up(ORIGIN, step))
        bars = []
        for t in range(first, min(end, NOW), step):
            i, j = (t - ORIGIN) // 60, min(MINUTES, (t - ORIGIN) // 60 + step // 60)
            chunk = MINUTE_CLOSES[i:j]
            before = MINUTE_CLOSES[i - 1] if i else chunk[0]
            factor = 1.0 if shift_after is None or t < shift_after else 1 + 0.002 * ((t // step) % 7 - 3)
            o, c = before * factor, chunk[-1] * factor
            bars.append({"time": t, "open": o, "high": max(o, c, max(chunk) * factor),
                         "low": min(o, c, min(chunk) * factor), "close": c, "volume": 100})
        return bars

    provider.calls = calls
    return provider


def metrics(**overrides):
    base = {"start_capital": 10_000, "final_equity": 10_000, "total_return": 0.0, "buy_hold_return": 0.0,
            "max_drawdown": -0.1, "sharpe": 0.0, "trades": 10, "win_rate": 0.5, "profit_factor": 1.5,
            "avg_trade": 0.0, "best_trade": 0.0, "worst_trade": 0.0}
    return {**base, **overrides}


def flat_bars(n, start=1_000_000, step=60):
    return [{"time": start + step * i, "open": 100 + i, "high": 101 + i, "low": 99 + i, "close": 100 + i,
             "volume": 1} for i in range(n)]


REGISTRY = StrategyRegistry()
WEEK = 7 * DAY


class WindowTests(unittest.TestCase):
    def resolve(self, **kw):
        return windows.resolve_window(interval="5m", now=NOW, **kw)

    def test_every_pair_determines_the_third(self):
        a = self.resolve(start=NOW - 3 * DAY, end=NOW - DAY)
        b = self.resolve(start=NOW - 3 * DAY, duration=2 * DAY)
        c = self.resolve(end=NOW - DAY, duration=2 * DAY)
        for window in (a, b, c):
            self.assertEqual(window, {"start": NOW - 3 * DAY, "end": NOW - DAY, "duration": 2 * DAY,
                                      "bars": 2 * DAY // 300})

    def test_defaults_when_fewer_than_two_are_given(self):
        self.assertEqual(self.resolve(), {"start": NOW - WEEK, "end": NOW, "duration": WEEK, "bars": WEEK // 300})
        self.assertEqual(self.resolve(start=NOW - DAY + 100)["start"], NOW - DAY + 300)  # snapped to the candle grid
        self.assertEqual(self.resolve(start=NOW - DAY)["end"], NOW)
        only_end = self.resolve(end=NOW - DAY)
        self.assertEqual((only_end["duration"], only_end["end"]), (WEEK, NOW - DAY))
        only_duration = self.resolve(duration=DAY)
        self.assertEqual((only_duration["end"], only_duration["start"]), (NOW, NOW - DAY))

    def test_end_in_the_future_is_clamped(self):
        self.assertEqual(self.resolve(start=NOW - DAY, end=NOW + DAY)["end"], NOW)
        self.assertEqual(self.resolve(start=NOW - DAY, duration=2 * DAY)["end"], NOW)

    def test_validation_messages(self):
        with self.assertRaisesRegex(ValueError, "start must be before the end"):
            self.resolve(start=NOW - DAY, end=NOW - 2 * DAY)
        with self.assertRaisesRegex(ValueError, r"too short.*5m.*at least 1\.7 hours"):
            self.resolve(duration=3600)
        with self.assertRaisesRegex(ValueError, r"too long.*5m.*at most 208 days"):
            self.resolve(duration=300 * DAY)
        with self.assertRaisesRegex(ValueError, "Unknown candle size"):
            windows.resolve_window(interval="2x", now=NOW)
        with self.assertRaisesRegex(ValueError, "must be a number"):
            self.resolve(start="yesterday")

    def test_split_is_chronological_and_on_the_grid(self):
        window = self.resolve(start=NOW - 3 * DAY, end=NOW - DAY)
        train, validation = windows.split_window(window, 0.75, "5m")
        self.assertEqual((train["start"], validation["end"]), (window["start"], window["end"]))
        self.assertEqual(train["end"], validation["start"])
        self.assertEqual(train["end"] % 300, 0)
        self.assertAlmostEqual(train["duration"] / window["duration"], 0.75, places=2)
        self.assertEqual(train["bars"] + validation["bars"], window["bars"])

    def test_warmup_and_slicing_helpers(self):
        self.assertEqual(windows.warmup_start(10_000, "5m", 4), 10_000 - 1200)
        bars = flat_bars(10)
        self.assertEqual(len(windows.slice_bars(bars, 1_000_120, 1_000_300)), 3)
        self.assertEqual(windows.index_at(bars, 1_000_120), 2)
        self.assertEqual(windows.index_at(bars, 9_999_999), 10)

    def test_random_slices(self):
        args = (NOW - 30 * DAY, NOW, DAY, 50)
        first = windows.random_slices(*args, 42, "15m")
        self.assertEqual(first, windows.random_slices(*args, 42, "15m"))
        self.assertNotEqual(first, windows.random_slices(*args, 43, "15m"))
        self.assertTrue(all(s % 900 == 0 and e - s == DAY and args[0] <= s and e <= NOW for s, e in first))
        starts = sorted(s for s, _ in first)
        self.assertTrue(any(b - a < DAY for a, b in zip(starts, starts[1:])), "overlap must be allowed")
        with self.assertRaisesRegex(ValueError, "shorter than one slice"):
            windows.random_slices(NOW - DAY, NOW, 2 * DAY, 3, 1)


class RecordingStrategy(BaseStrategy):
    params = {"period": Param(3, 1, 10, 1)}

    def prepare(self, bars):
        self.seen, self.warmup, self.visited = len(bars), 2, []

    def on_bar(self, ctx):
        self.visited.append(ctx.index)
        if ctx.index % 4 == 0 and ctx.position == 0:
            ctx.buy()
        elif ctx.position > 0:
            ctx.close()


class EngineEvalFromTests(unittest.TestCase):
    def test_zero_is_the_old_behaviour(self):
        bars = make_provider()("X", "5m", NOW - DAY, NOW)
        strategy = REGISTRY.create("sma_crossover")
        default = run_backtest(strategy, bars, interval_minutes=5)
        explicit = run_backtest(REGISTRY.create("sma_crossover"), bars, interval_minutes=5, eval_from=0)
        self.assertEqual(default, explicit)
        self.assertEqual(len(default["equity"]), len(bars))

    def test_warmup_bars_are_excluded_from_everything(self):
        bars = flat_bars(30)
        strategy = RecordingStrategy()
        result = run_backtest(strategy, bars, capital=1000, commission_bps=0, slippage_bps=0, eval_from=10)
        self.assertEqual(strategy.seen, 30)  # prepare still sees all the bars
        self.assertEqual(min(strategy.visited), 10)
        self.assertEqual(len(result["equity"]), 20)
        self.assertEqual(result["equity"][0]["time"], bars[10]["time"])
        self.assertTrue(all(m["time"] >= bars[10]["time"] for m in result["markers"]))
        self.assertTrue(all(t["entry_time"] >= bars[10]["time"] for t in result["trades"]))
        self.assertAlmostEqual(result["metrics"]["buy_hold_return"], bars[-1]["close"] / bars[10]["open"] - 1)

    def test_strategy_warmup_still_applies_inside_the_window(self):
        strategy = RecordingStrategy()
        strategy.warmup = 0
        run_backtest(strategy, flat_bars(30), eval_from=1)
        self.assertEqual(min(strategy.visited), 2)  # prepare() resets warmup to 2

    def test_bad_eval_from(self):
        with self.assertRaises(ValueError):
            run_backtest(RecordingStrategy(), flat_bars(10), eval_from=9)


class OptimizerTests(unittest.TestCase):
    specs = REGISTRY.strategies["rsi_reversion"].params

    def space(self, optimize=None):
        base = {k: s.default for k, s in self.specs.items()}
        return optimizer.build_space(self.specs, base, optimize)

    def test_objectives(self):
        m = metrics(sharpe=1.2, total_return=0.2, max_drawdown=-0.05, profit_factor=None)
        self.assertEqual(optimizer.score(m, "sharpe"), 1.2)
        self.assertEqual(optimizer.score(m, "return"), 0.2)
        self.assertAlmostEqual(optimizer.score(m, "return_over_drawdown"), 4.0)
        self.assertEqual(optimizer.score(m, "profit_factor"), 0.0)
        self.assertEqual(optimizer.score(metrics(profit_factor=99), "profit_factor"), 10.0)
        self.assertAlmostEqual(optimizer.score(metrics(total_return=0.1, max_drawdown=-0.001),
                                               "return_over_drawdown"), 10.0)
        with self.assertRaisesRegex(ValueError, "Unknown objective"):
            optimizer.score(m, "luck")

    def test_space_respects_narrowing_fixing_and_integers(self):
        space = self.space({"period": {"min": 5, "max": 9, "step": 2}, "oversold": {}})
        self.assertEqual(space.axes["period"].values, [5, 7, 9])
        self.assertTrue(all(isinstance(v, int) for v in space.axes["oversold"].values))
        self.assertEqual(space.size, 3 * 46)
        self.assertEqual(space.fixed, {"exit": 55})
        candidate = space.defaults()
        self.assertEqual(list(candidate), ["period", "oversold", "exit"])
        self.assertEqual(self.space({}).size, 1)
        with self.assertRaisesRegex(ValueError, "Unknown parameter"):
            self.space({"nope": {}})
        with self.assertRaisesRegex(ValueError, "cannot be above"):
            self.space({"period": {"min": 9, "max": 5}})

    def test_float_axes_stay_clean(self):
        specs = REGISTRY.strategies["bollinger_reversion"].params
        space = optimizer.build_space(specs, {"period": 20, "deviations": 2.0}, {"deviations": {}})
        self.assertEqual(space.axes["deviations"].values[:3], [0.5, 0.6, 0.7])
        self.assertEqual(space.axes["deviations"].values[-1], 4.0)

    def test_auto_picks_grid_when_small_and_random_when_large(self):
        small = self.space({"period": {"min": 5, "max": 9}, "oversold": {"min": 20, "max": 30, "step": 5}})
        self.assertLessEqual(small.size, 300)
        self.assertEqual(optimizer.choose_method(small, "auto", 50), "grid")
        large = self.space()
        self.assertEqual(optimizer.choose_method(large, "auto", 50), "random")
        self.assertEqual(len(optimizer.candidates_for(small, "grid", 50, 1)), small.size)
        picks = optimizer.candidates_for(large, "random", 40, 3)
        self.assertEqual(len(picks), 40)
        self.assertEqual(len({tuple(p.items()) for p in picks}), 40)
        self.assertIn(large.defaults(), picks)
        self.assertEqual(picks, optimizer.candidates_for(large, "random", 40, 3))
        self.assertNotEqual(picks, optimizer.candidates_for(large, "random", 40, 4))
        with self.assertRaisesRegex(ValueError, "Unknown search method"):
            optimizer.choose_method(large, "magic", 5)

    def test_min_trades_disqualifies_and_ranking_is_best_first(self):
        space = self.space({"period": {"min": 2, "max": 6}, "oversold": {}, "exit": {}} and
                           {"period": {"min": 2, "max": 6}, "oversold": {"min": 30, "max": 30}, "exit": {"min": 55, "max": 55}})

        def evaluate(params):  # period 2 trades too little, period 4 is best
            return metrics(sharpe={2: 9, 3: 1, 4: 3, 5: 2, 6: 0.5}[params["period"]],
                           trades=1 if params["period"] == 2 else 8)
        out = optimizer.optimise(space, evaluate, min_trades=5)
        self.assertEqual([c["params"]["period"] for c in out["candidates"]], [4, 5, 3, 6, 2])
        self.assertEqual(out["candidates"][-1]["score"], float("-inf"))
        self.assertEqual(out["evaluated"], 5)

    def test_progress_and_cancel(self):
        space = self.space({"period": {"min": 2, "max": 10}})
        seen, stop = [], threading.Event()

        def progress(done, total):
            seen.append((done, total))
            if done == 3:
                stop.set()
        evaluated = []
        with self.assertRaises(LabCancelled):
            optimizer.optimise(space, lambda p: evaluated.append(p) or metrics(), progress=progress, cancel=stop)
        self.assertEqual(seen, [(1, 9), (2, 9), (3, 9)])
        self.assertEqual(len(evaluated), 3)


class RobustnessTests(unittest.TestCase):
    def verdict(self, train, validation, objective="sharpe"):
        return robustness.judge(train, validation, optimizer.score(train, objective), optimizer.score(validation, objective))

    def test_holds_up(self):
        out = self.verdict(metrics(sharpe=2, total_return=0.1), metrics(sharpe=1.0, total_return=0.04, trades=3))
        self.assertEqual(out["verdict"], "holds_up")
        self.assertAlmostEqual(out["degradation"], 0.5)
        self.assertTrue(all(isinstance(r, str) for r in out["reasons"]))

    def test_overfit(self):
        out = self.verdict(metrics(sharpe=2, total_return=0.1), metrics(sharpe=-1, total_return=-0.05))
        self.assertEqual(out["verdict"], "overfit")

    def test_inconclusive_with_few_validation_trades(self):
        out = self.verdict(metrics(sharpe=2, total_return=0.1), metrics(sharpe=2, total_return=0.1, trades=2))
        self.assertEqual(out["verdict"], "inconclusive")

    def test_possibly_overfit(self):
        weak = self.verdict(metrics(sharpe=2, total_return=0.1), metrics(sharpe=0.5, total_return=0.01))
        flat = self.verdict(metrics(sharpe=2, total_return=0.1), metrics(sharpe=0.0, total_return=0.0))
        self.assertEqual((weak["verdict"], flat["verdict"]), ("possibly_overfit", "possibly_overfit"))

    def test_degradation_is_none_without_a_training_edge(self):
        self.assertIsNone(robustness.degradation(0, 1))

    def test_summary_hand_checked(self):
        rows = [metrics(total_return=0.10, buy_hold_return=0.05, max_drawdown=-0.02, sharpe=1, trades=4),
                metrics(total_return=-0.04, buy_hold_return=0.01, max_drawdown=-0.10, sharpe=-1, trades=6),
                metrics(total_return=0.02, buy_hold_return=0.05, max_drawdown=-0.04, sharpe=3, trades=8),
                metrics(total_return=0.00, buy_hold_return=-0.01, max_drawdown=-0.03, sharpe=0, trades=2)]
        s = robustness.summarise_slices(rows)
        self.assertEqual(s["profitable_pct"], 50.0)
        self.assertAlmostEqual(s["median_return"], 0.01)
        self.assertAlmostEqual(s["mean_return"], 0.02)
        self.assertEqual((s["worst_return"], s["best_return"]), (-0.04, 0.10))
        self.assertEqual(s["worst_drawdown"], -0.10)
        self.assertAlmostEqual(s["median_drawdown"], -0.035)
        self.assertEqual(s["median_sharpe"], 0.5)
        self.assertEqual(s["beats_buy_hold_pct"], 50.0)  # slices 1 and 4
        self.assertEqual(s["median_trades"], 5)
        hist = robustness.return_histogram([r["total_return"] for r in rows])
        self.assertEqual(len(hist["edges"]), 11)
        self.assertEqual(sum(hist["counts"]), 4)
        self.assertEqual((hist["edges"][0], hist["edges"][-1]), (-0.04, 0.10))
        self.assertEqual((hist["counts"][0], hist["counts"][-1]), (1, 1))
        self.assertEqual(robustness.return_histogram([0.1, 0.1])["counts"][0], 2)

    def test_sensitivity(self):
        space = optimizer.build_space(REGISTRY.strategies["rsi_reversion"].params,
                                      {"period": 14, "oversold": 30, "exit": 55}, {"period": {}, "oversold": {}})
        best = {"period": 14, "oversold": 30, "exit": 55}
        stable = robustness.sensitivity(best, 1.0, space, lambda p: 0.9)
        self.assertEqual((stable["stability"], stable["label"]), (1.0, "stable plateau"))
        self.assertEqual(len(stable["neighbours"]), 4)
        self.assertEqual({(n["param"], n["direction"]) for n in stable["neighbours"]},
                         {("period", -1), ("period", 1), ("oversold", -1), ("oversold", 1)})
        fragile = robustness.sensitivity(best, 1.0, space, lambda p: 0.9 if p["period"] > 14 else -1)
        self.assertEqual(fragile["stability"], 0.25)
        self.assertEqual(fragile["label"], "sensitive: a small change breaks it")
        self.assertEqual(robustness.sensitivity(best, 0.0, space, lambda p: 1)["stability"], 0.0)
        edge = optimizer.build_space(REGISTRY.strategies["rsi_reversion"].params, best, {"period": {"min": 14, "max": 14}})
        self.assertEqual(robustness.sensitivity(best, 1.0, edge, lambda p: 1)["stability"], None)


def lab(provider=None, **kw):
    return StrategyLab(REGISTRY, provider or make_provider(), now=lambda: NOW, **kw)


class LabTests(unittest.TestCase):
    base = {"strategy": "sma_crossover", "symbol": "SIM", "interval": "5m"}

    def test_backtest_loads_once_and_scores_only_the_window(self):
        provider = make_provider()
        result = lab(provider).backtest({**self.base, "duration": 2 * DAY})
        self.assertEqual(len(provider.calls), 1)
        window = result["window"]
        self.assertEqual(provider.calls[0][3], window["end"])
        self.assertLess(provider.calls[0][2], window["start"])  # warm-up candles requested
        self.assertEqual(result["bars"][0]["time"], window["start"])
        self.assertEqual(result["equity"][0]["time"], window["start"])
        self.assertEqual(len(result["bars"]), len(result["equity"]))
        self.assertEqual(result["params"], {"fast": 10, "slow": 30})
        self.assertTrue(all(t["entry_time"] >= window["start"] for t in result["trades"]))
        for key in ("metrics", "trades", "markers", "symbol", "interval", "strategy"):
            self.assertIn(key, result)
        self.assertGreater(result["metrics"]["trades"], 0)

    def test_backtest_errors_are_plain(self):
        with self.assertRaisesRegex(ValueError, "Unknown strategy"):
            lab().backtest({**self.base, "strategy": "nope"})
        with self.assertRaisesRegex(ValueError, "Parameter fast"):
            lab().backtest({**self.base, "params": {"fast": 1000}})
        with self.assertRaisesRegex(ValueError, "Not enough price data"):
            lab(lambda *a: []).backtest(self.base)

    def test_auto_backtest(self):
        provider = make_provider()
        req = {**self.base, "slice_duration": DAY, "iterations": 6, "pool_duration": 6 * DAY, "seed": 11}
        progress = []
        first = lab(provider).auto_backtest(req, progress=lambda d, t: progress.append((d, t)))
        self.assertEqual(len(provider.calls), 6)  # each slice loads only itself (plus warm-up), never the whole pool
        self.assertEqual(len(first["slices"]), 6)
        self.assertEqual(progress[-1], (6, 6))
        self.assertEqual(first["seed"], 11)
        self.assertEqual((first["iterations"], first["slice_seconds"]), (6, DAY))
        self.assertEqual(sum(first["histogram"]["counts"]), 6)
        for item in first["slices"]:
            self.assertEqual(item["trades"], item["metrics"]["trades"])
            self.assertLessEqual(len(item["equity"]), 100)
            self.assertAlmostEqual(item["equity"][0], 1.0)
            self.assertTrue(first["pool"]["start"] <= item["start"] and item["end"] <= first["pool"]["end"])
        again = lab().auto_backtest(req)
        self.assertEqual([s["start"] for s in first["slices"]], [s["start"] for s in again["slices"]])
        self.assertEqual(first["summary"], again["summary"])
        seedless = lab().auto_backtest({k: v for k, v in req.items() if k != "seed"})
        self.assertIsInstance(seedless["seed"], int)
        self.assertEqual(lab().auto_backtest({**req, "seed": seedless["seed"]})["summary"], seedless["summary"])

    def test_auto_backtest_pool_may_be_far_longer_than_the_bar_limit(self):
        provider = make_provider()
        req = {**self.base, "interval": "5m", "slice_duration": DAY, "iterations": 2, "pool_duration": 2000 * DAY, "seed": 3}
        result = lab(provider).auto_backtest(req)
        self.assertGreaterEqual(len(result["slices"]), 1)  # a slice that lands before the stored history is skipped
        self.assertGreater(result["pool"]["bars"], windows.MAX_BARS)
        for call in provider.calls:
            self.assertLess(call[3] - call[2], 3 * DAY)  # a slice and its warm-up, not years of candles

    def test_auto_backtest_defaults_and_errors(self):
        result = lab().auto_backtest({**self.base, "interval": "1h", "slice_duration": 5 * DAY, "iterations": 2, "seed": 1})
        self.assertEqual((result["pool"]["end"], result["pool"]["duration"]), (NOW, 90 * DAY))
        small = lab().auto_backtest({**self.base, "interval": "1m", "slice_duration": DAY, "iterations": 1, "seed": 1})
        self.assertEqual(small["pool"]["bars"], windows.MAX_BARS)  # the default pool is capped, not rejected
        with self.assertRaisesRegex(ValueError, "too short"):
            lab().auto_backtest({**self.base, "slice_duration": 600})
        with self.assertRaisesRegex(ValueError, "iterations"):
            lab().auto_backtest({**self.base, "slice_duration": DAY, "iterations": 1_000_001})
        with self.assertRaisesRegex(ValueError, "shorter than one slice"):
            lab().auto_backtest({**self.base, "slice_duration": 3 * DAY, "pool_duration": 2 * DAY})

    def test_auto_backtest_cancel(self):
        stop = threading.Event()
        stop.set()
        with self.assertRaises(LabCancelled):
            lab().auto_backtest({**self.base, "slice_duration": DAY, "iterations": 3}, cancel=stop)

    def train_req(self, **kw):
        return {**self.base, "window": {"duration": 8 * DAY}, "iterations": 12, "seed": 5, **kw}

    def test_worker_processes_give_the_same_answers_as_one_process(self):
        from backend.app.backtesting.parallel import ParallelBacktests
        pool = ParallelBacktests(REGISTRY, workers=3)
        self.addCleanup(pool.close)
        req = self.train_req(min_trades=0, iterations=12)
        alone, together = lab().train(req), lab(parallel=pool).train(req)
        self.assertEqual([c["params"] for c in alone["leaderboard"]], [c["params"] for c in together["leaderboard"]])
        self.assertEqual(alone["best"]["train"]["score"], together["best"]["train"]["score"])
        many = {**self.base, "slice_duration": DAY, "iterations": 8, "pool_duration": 6 * DAY, "seed": 4}
        self.assertEqual(lab().auto_backtest(many)["summary"], lab(parallel=pool).auto_backtest(many)["summary"])

    def test_a_long_pool_is_downloaded_in_big_pieces_and_progress_says_what_it_is_doing(self):
        provider = make_provider()
        notes, ticks = [], []
        callback = lambda done, total: ticks.append((done, total))
        callback.note = notes.append
        req = {**self.base, "interval": "1h", "slice_duration": 5 * DAY, "iterations": 12, "pool_duration": 90 * DAY, "seed": 2}
        lab(provider).auto_backtest(req, progress=callback)
        self.assertEqual(notes, ["Downloading history", "Loading slices", "Running backtests"])
        pieces = [c for c in provider.calls if c[3] - c[2] >= 25 * DAY]
        self.assertGreaterEqual(len(pieces), 3)  # the 90-day pool came in 30-day pieces before any slice was loaded
        self.assertEqual(ticks[-1][0], ticks[-1][1])

    def test_train_end_to_end(self):
        provider = make_provider()
        result = lab(provider).train(self.train_req(min_trades=3))
        self.assertEqual(len(provider.calls), 1)
        self.assertEqual(result["method"], "random")
        self.assertEqual(result["evaluated"], 12)
        self.assertEqual(result["seed"], 5)
        train, validation = result["train_window"], result["validation_window"]
        self.assertEqual(train["end"], validation["start"])
        self.assertEqual(result["window"]["bars"], train["bars"] + validation["bars"])
        board = result["leaderboard"]
        self.assertLessEqual(len(board), 5)
        scores = [row["train"]["score"] for row in board]
        self.assertEqual(scores, sorted(scores, reverse=True))
        self.assertEqual([row["rank"] for row in board], list(range(1, len(board) + 1)))
        self.assertEqual(result["best"], board[0])
        self.assertIn(result["verdict"]["verdict"], ("holds_up", "possibly_overfit", "overfit", "inconclusive"))
        self.assertEqual(result["verdict"]["verdict"], board[0]["verdict"])
        self.assertIn("label", result["sensitivity"])
        for part in ("train", "validation"):
            series = result["equity"][part]
            self.assertTrue(0 < len(series) <= 300 and {"time", "equity"} <= set(series[0]))
        self.assertEqual(result["equity"]["train"][-1]["time"] < validation["start"], True)
        self.assertGreaterEqual(result["equity"]["validation"][0]["time"], validation["start"])
        self.assertEqual({"fast", "slow"}, set(board[0]["params"]))

    def test_train_rsi_grid_and_fixed_params(self):
        result = lab().train(self.train_req(strategy="rsi_reversion", min_trades=1,
                                            optimize={"period": {"min": 5, "max": 9}, "oversold": {"min": 25, "max": 35, "step": 5}},
                                            params={"exit": 60}))
        self.assertEqual((result["method"], result["evaluated"]), ("grid", 15))
        self.assertTrue(all(row["params"]["exit"] == 60 for row in result["leaderboard"]))
        none = lab().train(self.train_req(strategy="rsi_reversion", optimize={}, min_trades=0))
        self.assertEqual(none["evaluated"], 1)
        self.assertIsNone(none["sensitivity"]["stability"])

    def test_validation_data_never_influences_the_ranking(self):
        req = self.train_req(min_trades=0, iterations=15)
        first = lab().train(req)
        boundary = first["validation_window"]["start"]
        second = lab(make_provider(shift_after=boundary)).train(req)
        self.assertEqual([r["params"] for r in first["leaderboard"]], [r["params"] for r in second["leaderboard"]])
        self.assertEqual([r["train"] for r in first["leaderboard"]], [r["train"] for r in second["leaderboard"]])
        self.assertNotEqual([r["validation"]["metrics"] for r in first["leaderboard"]],
                            [r["validation"]["metrics"] for r in second["leaderboard"]])

    def test_train_is_deterministic_and_reports_when_nothing_qualifies(self):
        self.assertEqual(lab().train(self.train_req(min_trades=0)), lab().train(self.train_req(min_trades=0)))
        with self.assertRaisesRegex(ValueError, "No parameter set made at least 500 trades on the training period; "
                                                "widen the period or lower the minimum trades."):
            lab().train(self.train_req(min_trades=500))
        with self.assertRaisesRegex(ValueError, "split"):
            lab().train(self.train_req(split=0.95))
        with self.assertRaisesRegex(ValueError, "Unknown objective"):
            lab().train(self.train_req(objective="luck"))

    def test_train_progress_and_cancel(self):
        stop, seen = threading.Event(), []

        def progress(done, total):
            seen.append((done, total))
            if done == 4:
                stop.set()
        with self.assertRaises(LabCancelled):
            lab().train(self.train_req(), progress=progress, cancel=stop)
        self.assertEqual(seen[-1], (4, 12))

    def test_auto_train_saves_only_when_the_verdict_holds_up(self):
        profiles = ProfileStore(InMemoryDocumentStore(), now=lambda: NOW)
        the_lab = lab(profiles=profiles)
        req = {**self.base, "duration": 8 * DAY, "save_if_passes": True, "seed": 2}
        real = the_lab.train
        outcome = real({"strategy": "sma_crossover", "symbol": "SIM", "interval": "5m",
                        "window": {"duration": 8 * DAY}, "iterations": 5, "seed": 2, "min_trades": 0})
        for verdict, expect_saved in (("overfit", False), ("holds_up", True)):
            fake = {**outcome, "verdict": {**outcome["verdict"], "verdict": verdict}}
            the_lab.train = lambda *a, **k: fake
            result = the_lab.auto_train(req)
            self.assertEqual(result["saved_profile_id"] is not None, expect_saved)
        saved = profiles.list()
        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0]["id"], result["saved_profile_id"])
        self.assertEqual((saved[0]["params"], saved[0]["source"]), (outcome["best"]["params"], "auto_train"))
        the_lab.train = lambda *a, **k: {**fake, "verdict": {**fake["verdict"], "verdict": "holds_up"}}
        self.assertIsNone(the_lab.auto_train({**req, "save_if_passes": False})["saved_profile_id"])
        with self.assertRaisesRegex(ValueError, "not available"):
            lab().auto_train(req)

    def test_auto_train_real_run_uses_defaults(self):
        result = lab().auto_train({**self.base, "duration": 8 * DAY, "iterations": 6, "seed": 3})
        self.assertEqual(result["split"], 0.75)
        self.assertIsNone(result["saved_profile_id"])
        self.assertEqual(result["window"]["end"], NOW)


class ProfileTests(unittest.TestCase):
    def test_crud(self):
        clock = iter(range(1000, 2000))
        store = ProfileStore(InMemoryDocumentStore(), now=lambda: next(clock))
        args = dict(symbol="SIM", interval="5m", window={"start": 1, "end": 2}, metrics={"sharpe": 1},
                    objective="sharpe", source="manual")
        one = store.save("sma_crossover", "  fast  ", {"fast": 5, "slow": 40}, **args)
        two = store.save("rsi_reversion", "rsi", {"period": 7}, **args)
        self.assertEqual((one["name"], one["created_at"]), ("fast", 1000))
        self.assertEqual(len(one["id"]), 12)
        self.assertEqual([p["id"] for p in store.list()], [two["id"], one["id"]])
        self.assertEqual([p["id"] for p in store.list("sma_crossover")], [one["id"]])
        self.assertEqual(store.get(one["id"]), one)
        self.assertNotIn("_id", store.get(one["id"]))
        self.assertTrue(store.delete(one["id"]))
        self.assertFalse(store.delete(one["id"]))
        self.assertIsNone(store.get(one["id"]))
        self.assertEqual([p["id"] for p in store.list()], [two["id"]])
        with self.assertRaisesRegex(ValueError, "name"):
            store.save("sma_crossover", " ", {}, **args)

    def test_save_validated_uses_the_strategy_rules(self):
        store = ProfileStore(InMemoryDocumentStore())
        args = dict(symbol="SIM", interval="5m", window={}, metrics={}, objective="sharpe", source="manual")
        saved = store.save_validated(REGISTRY, "sma_crossover", "ok", {"fast": "7"}, **args)
        self.assertEqual(saved["params"], {"fast": 7, "slow": 30})
        with self.assertRaisesRegex(ValueError, "Parameter fast"):
            store.save_validated(REGISTRY, "sma_crossover", "bad", {"fast": 9999}, **args)
        with self.assertRaisesRegex(ValueError, "Unknown parameter"):
            store.save_validated(REGISTRY, "sma_crossover", "bad", {"zzz": 1}, **args)


class JobTests(unittest.TestCase):
    def setUp(self):
        self.jobs = JobManager(max_workers=2, keep=3)

    def test_success_with_progress(self):
        release = threading.Event()

        def work(progress, cancel):
            progress(1, 4)
            release.wait(5)
            progress(4, 4)
            return {"answer": 42}
        job_id = self.jobs.submit("train", work)
        for _ in range(500):
            if self.jobs.get(job_id)["progress"]["done"] == 1:
                break
            threading.Event().wait(0.01)
        running = self.jobs.get(job_id)
        self.assertEqual((running["status"], running["progress"], running["result"]),
                         ("running", {"done": 1, "total": 4, "note": ""}, None))
        self.assertEqual(len(job_id), 12)
        release.set()
        done = self.jobs.wait(job_id)
        self.assertEqual((done["status"], done["result"], done["error"], done["kind"]),
                         ("done", {"answer": 42}, None, "train"))
        self.assertEqual(done["progress"], {"done": 4, "total": 4, "note": ""})
        self.assertIn("created", done)

    def test_errors(self):
        def invalid(progress, cancel):
            raise ValueError("Bad period")

        def crash(progress, cancel):
            raise KeyError("boom")
        a, b = self.jobs.submit("x", invalid), self.jobs.submit("x", crash)
        first, second = self.jobs.wait(a), self.jobs.wait(b)
        self.assertEqual((first["status"], first["error"], first["result"]), ("error", "Bad period", None))
        self.assertEqual(second["error"], "Unexpected error: KeyError: 'boom'")

    def test_cancel_running_and_queued(self):
        started, hold = threading.Event(), threading.Event()

        def cooperative(progress, cancel):
            started.set()
            while not cancel.is_set():
                cancel.wait(0.01)
            raise LabCancelled()

        def blocker(progress, cancel):
            hold.wait(5)
        running = self.jobs.submit("a", cooperative)
        blocking = self.jobs.submit("b", blocker)
        queued = self.jobs.submit("c", lambda p, c: 1)  # both workers are busy
        self.assertTrue(started.wait(5))
        self.assertEqual(self.jobs.get(queued)["status"], "queued")
        self.assertTrue(self.jobs.cancel(queued))
        self.assertEqual(self.jobs.get(queued)["status"], "cancelled")
        self.assertTrue(self.jobs.cancel(running))
        self.assertEqual(self.jobs.wait(running)["status"], "cancelled")
        self.assertFalse(self.jobs.cancel(running))
        self.assertFalse(self.jobs.cancel("missing"))
        hold.set()
        self.assertEqual(self.jobs.wait(blocking)["status"], "done")

    def test_queue_runs_after_a_slot_frees_and_old_jobs_are_pruned(self):
        ids = [self.jobs.submit("n", lambda p, c, i=i: i) for i in range(6)]
        for job_id in ids:
            self.jobs.wait(job_id)
        listing = self.jobs.list()
        self.assertEqual(len(listing), 3)
        self.assertTrue(all("result" not in row and row["status"] == "done" for row in listing))
        self.assertIsNone(self.jobs.get(ids[0]))
        self.assertIsNotNone(self.jobs.get(ids[-1]))

    def test_runs_a_real_lab_job(self):
        the_lab = lab()
        job_id = self.jobs.submit("backtest", lambda p, c: the_lab.backtest(
            {"strategy": "sma_crossover", "symbol": "SIM", "interval": "5m", "duration": DAY}, p, c))
        done = self.jobs.wait(job_id)
        self.assertEqual(done["status"], "done")
        self.assertIn("metrics", done["result"])


if __name__ == "__main__":
    unittest.main()
