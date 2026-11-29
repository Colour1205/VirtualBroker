"""The strategy lab: backtests, randomised robustness runs and parameter training.

"Training" tunes a strategy's Param values on one period and checks them on a later period the
search never saw. Strategy files are never modified.
"""
from __future__ import annotations

import random
import time
from bisect import bisect_left
from datetime import datetime, timezone
from threading import Event
from typing import Callable

from backend.app.backtesting import optimizer, robustness
from backend.app.backtesting.engine import run_backtest
from backend.app.backtesting.optimizer import LabCancelled
from backend.app.backtesting.windows import (MAX_BARS, MIN_BARS, describe_duration, interval_seconds, random_slices,
                                             resolve_window, split_window, warmup_start)

__all__ = ["StrategyLab", "LabCancelled"]

Progress = Callable[[int, int], None]
WARMUP_MARGIN = 5
MAX_WARMUP_BARS = 1_000
POOL_DEFAULT_DURATION = 90 * 86_400
EQUITY_POINTS_SLICE = 100
SLICES_LISTED = 200  # more slices still count in the summary and histogram; only this many are listed and drawn
EQUITY_POINTS_TRAIN = 300
OBJECTIVE_PROBE = {"sharpe": 0, "total_return": 0, "max_drawdown": 0, "profit_factor": 0}


def _number(req: dict, key: str, default, low: float, high: float, integer: bool = False):
    value = req.get(key, default)
    if value is None:
        value = default
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
        raise ValueError(f"{key} must be a number between {low:g} and {high:g}")
    return int(value) if integer else value


def _seed(req: dict) -> int:
    if req.get("seed") is None:
        return random.randrange(2 ** 31)
    return _number(req, "seed", None, 0, 2 ** 63, integer=True)


def _checkpoint(cancel: Event | None) -> None:
    if cancel is not None and cancel.is_set():
        raise LabCancelled()


def _downsample(items: list, limit: int) -> list:
    if len(items) <= limit:
        return items
    picks = sorted({round(i * (len(items) - 1) / (limit - 1)) for i in range(limit)})
    return [items[i] for i in picks]


def profile_metrics(best: dict, verdict: dict) -> dict:
    """The summary stored with a saved parameter set, in the same shape the web app saves by hand."""
    def part(side: str) -> dict:
        return {"score": best[side]["score"], "total_return": best[side]["metrics"]["total_return"]}
    return {"train": part("train"), "validation": part("validation"),
            "degradation": best.get("degradation"), "verdict": verdict["verdict"]}


class StrategyLab:
    def __init__(self, registry, bars_provider: Callable[[str, str, int, int], list[dict]],
                 now: Callable[[], float] = time.time, profiles=None, parallel=None):
        self.registry, self.bars_provider, self.now, self.profiles = registry, bars_provider, now, profiles
        self.parallel = parallel  # runs independent backtests on every core; without it everything runs in this process

    # --- shared plumbing -------------------------------------------------------------------

    def _common(self, req: dict) -> dict:
        if not isinstance(req, dict):
            raise ValueError("The request must be an object")
        strategy_id, symbol, interval = req.get("strategy"), req.get("symbol"), req.get("interval")
        if strategy_id not in self.registry.strategies:
            raise ValueError("Unknown strategy")
        if not isinstance(symbol, str) or not symbol:
            raise ValueError("Choose a symbol")
        interval_seconds(interval)
        params = req.get("params") or {}
        if not isinstance(params, dict):
            raise ValueError("params must be an object")
        return {"strategy": strategy_id, "symbol": symbol, "interval": interval, "params": params,
                "capital": _number(req, "capital", 10_000, 100, 1_000_000_000),
                "fee": _number(req, "commission_bps", 1, 0, 100), "slip": _number(req, "slippage_bps", 1, 0, 100)}

    def _warmup(self, strategy_id: str, params_list: list[dict]) -> int:
        """Bars a strategy needs before it can trade, taking the largest over ``params_list``."""
        probe = [{"time": i * 60, "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0, "volume": 1}
                 for i in range(3)]
        found = 0
        for params in params_list:
            try:
                strategy = self.registry.create(strategy_id, params)
                strategy.prepare(probe)
                found = max(found, int(strategy.warmup))
            except Exception:  # unusual indicator code: fall back to the class default
                found = max(found, int(self.registry.strategies[strategy_id].warmup))
        return min(found, MAX_WARMUP_BARS) + WARMUP_MARGIN

    def _load(self, symbol: str, interval: str, start: int, end: int, warm: int) -> list[dict]:
        first = warmup_start(start, interval, warm)
        raw = self.bars_provider(symbol, interval, first, end)
        unique = {b["time"]: b for b in raw if first <= b["time"] < end}
        return [unique[t] for t in sorted(unique)]

    @staticmethod
    def _settings(common: dict) -> dict:
        return {"capital": common["capital"], "fee": common["fee"], "slip": common["slip"],
                "minutes": interval_seconds(common["interval"]) // 60}

    def _run(self, common: dict, params: dict, bars: list[dict], eval_from: int):
        if len(bars) - eval_from < 2:
            raise ValueError("Not enough price data for that period. Try a different period or candle size")
        strategy = self.registry.create(common["strategy"], params)
        try:
            result = run_backtest(strategy, bars, capital=common["capital"], commission_bps=common["fee"],
                                  slippage_bps=common["slip"],
                                  interval_minutes=interval_seconds(common["interval"]) // 60, eval_from=eval_from)
        except Exception as exc:  # strategy code is user-written; report its failure instead of crashing
            raise ValueError(f"Strategy error: {type(exc).__name__}: {exc}") from exc
        return result, strategy

    @staticmethod
    def _window_args(source: dict) -> tuple:
        if not isinstance(source, dict):
            raise ValueError("The period must be an object")
        return source.get("start"), source.get("end"), source.get("duration")

    # --- 1. a single backtest --------------------------------------------------------------

    def backtest(self, req: dict, progress: Progress | None = None, cancel: Event | None = None) -> dict:
        common = self._common(req)
        window = resolve_window(*self._window_args(req), interval=common["interval"], now=self.now())
        _checkpoint(cancel)
        warm = self._warmup(common["strategy"], [common["params"]])
        bars = self._load(common["symbol"], common["interval"], window["start"], window["end"], warm)
        eval_from = bisect_left([b["time"] for b in bars], window["start"])
        result, strategy = self._run(common, common["params"], bars, eval_from)
        if progress:
            progress(1, 1)
        return {"strategy": common["strategy"], "symbol": common["symbol"], "interval": common["interval"],
                "params": strategy.p, "bars": bars[eval_from:], **result, "window": window}

    # --- 2. many random slices -------------------------------------------------------------

    def auto_backtest(self, req: dict, progress: Progress | None = None, cancel: Event | None = None) -> dict:
        common = self._common(req)
        interval, step = common["interval"], interval_seconds(common["interval"])
        iterations = _number(req, "iterations", 20, 1, 1_000_000, integer=True)
        slice_seconds = _number(req, "slice_duration", None, 1, 10 ** 9)
        if slice_seconds // step < MIN_BARS:
            raise ValueError(f"Each slice is too short: with {interval} candles it must be at least "
                             f"{describe_duration(MIN_BARS * step)} long")
        seed = _seed(req)
        pool = resolve_window(req.get("pool_start"), req.get("pool_end"), req.get("pool_duration"),
                              interval=interval, now=self.now(), max_bars=None,  # only the slices are loaded, never the whole pool
                              default_duration=min(POOL_DEFAULT_DURATION, MAX_BARS * step))
        slices = random_slices(pool["start"], pool["end"], slice_seconds, iterations, seed, interval)
        warm = self._warmup(common["strategy"], [common["params"]])
        label = getattr(progress, "note", None) or (lambda text: None)
        self._prefetch(common["symbol"], interval, pool, slices, slice_seconds, warm, progress, label, cancel)
        label("Loading slices")
        if progress:
            progress(0, len(slices))
        pieces = []  # (start, end, bars, index of the first candle that counts)
        for loaded, (start, end) in enumerate(slices, 1):
            _checkpoint(cancel)
            try:
                bars = self._load(common["symbol"], interval, start, end, warm)  # just this slice and its warm-up
            except ValueError:
                bars = []  # no stored history for this stretch of a long pool: skip the slice
            first = bisect_left([b["time"] for b in bars], start)
            if len(bars) - first >= 2:
                pieces.append((start, end, bars, first))
            if progress and (loaded % 20 == 0 or loaded == len(slices)):
                progress(loaded, len(slices))
        label("Running backtests")
        if progress:
            progress(len(slices) - len(pieces), len(slices))
        runs, finished = None, [0]

        def chunk_done(count: int) -> None:
            finished[0] += count
            if progress:
                progress(len(slices) - len(pieces) + finished[0], len(slices))
        if self.parallel is not None:
            runs = self.parallel.slices(common["strategy"], common["params"], [(p[2], p[3]) for p in pieces],
                                        self._settings(common), cancel, chunk_done)
        if runs is None:
            runs = []
            for done, (start, end, bars, first) in enumerate(pieces, 1):
                _checkpoint(cancel)
                run, _ = self._run(common, common["params"], bars, first)
                runs.append({"metrics": run["metrics"], "trades": len(run["trades"]),
                             "equity": [point["equity"] for point in run["equity"]]})
                if progress:
                    progress(len(slices) - len(pieces) + done, len(slices))
                time.sleep(0)
        results, all_metrics = [], []
        for (start, end, _bars, _first), run in zip(pieces, runs):
            all_metrics.append(run["metrics"])
            if len(results) < SLICES_LISTED:
                curve = [value / common["capital"] for value in run["equity"]]
                results.append({"start": start, "end": end, "metrics": run["metrics"], "trades": run["trades"],
                                "equity": [round(v, 6) for v in _downsample(curve, EQUITY_POINTS_SLICE)]})
        if not all_metrics:
            raise ValueError("Not enough price data in that pool of history. Try a different period or candle size")
        metrics = all_metrics
        return {"slices": results, "summary": robustness.summarise_slices(metrics),
                "histogram": robustness.return_histogram([m["total_return"] for m in metrics]),
                "seed": seed, "pool": pool, "slice_seconds": slices[0][1] - slices[0][0],
                "iterations": iterations}

    def _prefetch(self, symbol, interval, pool, slices, slice_seconds, warm, progress, label, cancel) -> None:
        """When the slices together cover much of a long pool, download it in big sequential pieces first: far fewer
        and larger requests than one small fetch per slice, and every candle fetched is kept for later runs."""
        step = interval_seconds(interval)
        if len(slices) * slice_seconds < (pool["end"] - pool["start"]) / 2 or pool["end"] - pool["start"] < 60 * 86_400:
            return
        window = 30 * 86_400
        starts = list(range(pool["start"] - warm * step, pool["end"], window))
        label("Downloading history")
        for done, begin in enumerate(starts):
            _checkpoint(cancel)
            if progress:
                progress(done, len(starts))
            try:
                self.bars_provider(symbol, interval, begin, min(begin + window, pool["end"]))  # kept by the market feed
            except ValueError:
                pass  # no history for this stretch (before the first candle, or no data subscription)
        if progress:
            progress(len(starts), len(starts))

    # --- 3. training -----------------------------------------------------------------------

    def train(self, req: dict, progress: Progress | None = None, cancel: Event | None = None) -> dict:
        common = self._common(req)
        interval, strategy_id = common["interval"], common["strategy"]
        window_source = req["window"] if isinstance(req.get("window"), dict) else req
        window = resolve_window(*self._window_args(window_source), interval=interval, now=self.now())
        split = _number(req, "split", 0.75, 0.5, 0.9)
        objective = req.get("objective") or "sharpe"
        optimizer.score(OBJECTIVE_PROBE, objective)  # rejects unknown objectives
        iterations = _number(req, "iterations", optimizer.DEFAULT_ITERATIONS, 1, 1_000_000, integer=True)
        min_trades = _number(req, "min_trades", optimizer.DEFAULT_MIN_TRADES, 0, 1_000, integer=True)
        top_k = _number(req, "top_k", 5, 1, 50, integer=True)
        seed = _seed(req)
        optimize = req.get("optimize")
        if optimize is not None and not isinstance(optimize, dict):
            raise ValueError("optimize must be an object")

        base = self.registry.create(strategy_id, common["params"]).p  # validates the fixed values
        space = optimizer.build_space(self.registry.strategies[strategy_id].params, base, optimize)
        method = optimizer.choose_method(space, req.get("method") or "auto", iterations)
        train_window, validation_window = split_window(window, split, interval)

        corners = [space.defaults(), space.assemble({k: a.hi for k, a in space.axes.items()}),
                   space.assemble({k: a.lo for k, a in space.axes.items()})]
        warm = self._warmup(strategy_id, corners)
        bars = self._load(common["symbol"], interval, window["start"], window["end"], warm)
        times = [b["time"] for b in bars]
        first, boundary = bisect_left(times, window["start"]), bisect_left(times, validation_window["start"])
        if boundary - first < 2 or len(bars) - boundary < 2:
            raise ValueError("Not enough price data for that period. Try a different period or candle size")
        train_bars = bars[:boundary]  # the search never sees a validation candle

        cache: dict[tuple, dict] = {}

        def train_metrics(params: dict) -> dict:
            key = tuple(params.items())
            if key not in cache:
                cache[key] = self._run(common, params, train_bars, first)[0]["metrics"]
            return cache[key]

        def train_many(wave: list[dict]) -> list[dict]:
            todo = [p for p in wave if tuple(p.items()) not in cache]
            fast = None
            if todo and self.parallel is not None:
                fast = self.parallel.metrics(strategy_id, todo, train_bars, first, self._settings(common), cancel)
            if fast is not None:
                cache.update({tuple(p.items()): m for p, m in zip(todo, fast)})
            return [train_metrics(p) for p in wave]  # anything not already cached runs here, one at a time

        workers = self.parallel.workers if self.parallel is not None and self.parallel.usable else 1
        search = optimizer.optimise(space, train_metrics, objective=objective, method=method,
                                    iterations=iterations, min_trades=min_trades, seed=seed,
                                    progress=progress, cancel=cancel,
                                    evaluate_many=train_many if workers > 1 else None, batch=workers * 4)
        qualified = [c for c in search["candidates"] if c["score"] > float("-inf")]
        if not qualified:
            raise ValueError(f"No parameter set made at least {min_trades} trades on the training period; "
                             "widen the period or lower the minimum trades.")

        leaderboard = []
        for rank, candidate in enumerate(qualified[:top_k], 1):
            _checkpoint(cancel)
            run, _ = self._run(common, candidate["params"], bars, boundary)
            val_score = optimizer.score(run["metrics"], objective)
            verdict = robustness.judge(candidate["metrics"], run["metrics"], candidate["score"], val_score)
            leaderboard.append({"rank": rank, "params": candidate["params"],
                                "train": {"metrics": candidate["metrics"], "score": candidate["score"]},
                                "validation": {"metrics": run["metrics"], "score": val_score},
                                "degradation": verdict["degradation"], "verdict": verdict["verdict"]})
        best = leaderboard[0]
        best_verdict = robustness.judge(best["train"]["metrics"], best["validation"]["metrics"],
                                        best["train"]["score"], best["validation"]["score"])
        sensitivity = robustness.sensitivity(
            best["params"], best["train"]["score"], space,
            lambda params: optimizer.score(train_metrics(params), objective))
        train_run, _ = self._run(common, best["params"], train_bars, first)
        validation_run, _ = self._run(common, best["params"], bars, boundary)
        return {"window": window, "train_window": train_window, "validation_window": validation_window,
                "split": split, "method": search["method"], "objective": objective,
                "evaluated": search["evaluated"], "leaderboard": leaderboard, "best": best,
                "verdict": best_verdict, "sensitivity": sensitivity,
                "equity": {"train": _downsample(train_run["equity"], EQUITY_POINTS_TRAIN),
                           "validation": _downsample(validation_run["equity"], EQUITY_POINTS_TRAIN)},
                "seed": seed}

    def auto_train(self, req: dict, progress: Progress | None = None, cancel: Event | None = None,
                   profiles=None) -> dict:
        """Train with every default over the last ``duration`` seconds; optionally save a passing result."""
        if not isinstance(req, dict):
            raise ValueError("The request must be an object")
        store = profiles or self.profiles
        save = bool(req.get("save_if_passes"))
        if save and store is None:
            raise ValueError("Saving profiles is not available here")
        keys = ("strategy", "symbol", "interval", "objective", "capital", "commission_bps", "slippage_bps",
                "seed", "params")
        train_req = {key: req[key] for key in keys if key in req}
        train_req["window"] = {key: req[key] for key in ("duration", "end") if req.get(key) is not None}
        result = self.train(train_req, progress, cancel)
        saved = None
        if save and result["verdict"]["verdict"] == "holds_up":
            best = result["best"]
            stamp = datetime.fromtimestamp(self.now(), timezone.utc).strftime("%Y-%m-%d")
            saved = store.save_validated(
                self.registry, req["strategy"], f"{req['strategy']} auto-tuned {stamp}", best["params"],
                req["symbol"], req["interval"], result["window"], profile_metrics(best, result["verdict"]),
                result["objective"], "auto_train")["id"]
        return {**result, "saved_profile_id": saved}
