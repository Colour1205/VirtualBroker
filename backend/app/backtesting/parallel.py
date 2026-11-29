"""Runs many independent backtests on every CPU core.

Backtests are pure Python, so threads would share one core (the GIL); separate processes do not. Each worker process
loads the strategy files itself, and bars are sent once per batch, not once per backtest. Anything unexpected (a pool
that cannot start, something that cannot be sent to a worker) returns None and the caller runs the work in-process.
"""
from __future__ import annotations

import multiprocessing
import os
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from pathlib import Path
from threading import Event, Lock

from backend.app.backtesting.engine import run_backtest

MIN_PARALLEL = 4  # fewer jobs than this finish sooner in-process than a round trip to the workers
_worker: dict = {}


def _registry(directory: str, signature: tuple):
    if _worker.get("key") != (directory, signature):
        from backend.app.sdk.strategy_loader import StrategyRegistry
        _worker["registry"] = StrategyRegistry(directory)
        _worker["key"] = (directory, signature)
    return _worker["registry"]


def _run(registry, strategy_id, params, bars, eval_from, settings):
    strategy = registry.create(strategy_id, params)
    return run_backtest(strategy, bars, capital=settings["capital"], commission_bps=settings["fee"],
                        slippage_bps=settings["slip"], interval_minutes=settings["minutes"], eval_from=eval_from)


def metrics_batch(directory, signature, strategy_id, params_list, bars, eval_from, settings):
    """Worker side: metrics of each parameter set over the same bars."""
    registry = _registry(directory, signature)
    try:
        return [_run(registry, strategy_id, params, bars, eval_from, settings)["metrics"] for params in params_list]
    except Exception as exc:  # strategy code is user-written; report its failure instead of losing the worker
        return f"Strategy error: {type(exc).__name__}: {exc}"


def slice_batch(directory, signature, strategy_id, params, pieces, settings):
    """Worker side: one full run per (bars, eval_from) piece."""
    registry = _registry(directory, signature)
    out = []
    try:
        for bars, eval_from in pieces:
            run = _run(registry, strategy_id, params, bars, eval_from, settings)
            out.append({"metrics": run["metrics"], "trades": len(run["trades"]),
                        "equity": [point["equity"] for point in run["equity"]]})
        return out
    except Exception as exc:
        return f"Strategy error: {type(exc).__name__}: {exc}"


class ParallelBacktests:
    def __init__(self, registry, workers: int | None = None):
        self.directory = str(registry.directory)
        self.workers = max(1, workers or (os.cpu_count() or 2) - 1)  # leave a core for the server itself
        self._pool: ProcessPoolExecutor | None = None
        self._lock = Lock()

    @property
    def usable(self) -> bool:
        return self.workers > 1 and Path(self.directory).is_dir()

    def _signature(self) -> tuple:
        files = sorted(Path(self.directory).glob("*.py"))
        return tuple((f.name, f.stat().st_mtime_ns) for f in files)  # edited strategy files reach the workers

    def _executor(self) -> ProcessPoolExecutor:
        with self._lock:
            if self._pool is None:
                self._pool = ProcessPoolExecutor(self.workers, mp_context=multiprocessing.get_context("spawn"))
            return self._pool

    def close(self) -> None:
        with self._lock:
            pool, self._pool = self._pool, None
        if pool is not None:
            pool.shutdown(wait=False, cancel_futures=True)

    def _gather(self, futures, cancel: Event | None, on_chunk=None) -> list | None:
        from backend.app.backtesting.optimizer import LabCancelled
        results = []
        try:
            for future in futures:
                while True:
                    if cancel is not None and cancel.is_set():
                        raise LabCancelled()
                    try:
                        chunk = future.result(timeout=0.2)
                        break
                    except TimeoutError:
                        continue  # still running: look again, so a cancel is noticed within a fraction of a second
                if isinstance(chunk, str):
                    raise ValueError(chunk)
                results.append(chunk)
                if on_chunk:
                    on_chunk(len(chunk))
        except LabCancelled:
            for future in futures:
                future.cancel()
            raise
        except ValueError:
            for future in futures:
                future.cancel()
            raise
        except (BrokenProcessPool, OSError, TypeError, AttributeError, RuntimeError):
            self.close()  # a broken pool is rebuilt next time; the caller falls back to running in-process
            return None
        return results

    def metrics(self, strategy_id, params_list, bars, eval_from, settings, cancel=None, on_chunk=None):
        """Metrics for every parameter set over the same bars, in order; None means "run it yourself"."""
        if not self.usable or len(params_list) < MIN_PARALLEL:
            return None
        size = max(1, -(-len(params_list) // (self.workers * 3)))
        chunks = [params_list[i:i + size] for i in range(0, len(params_list), size)]
        try:
            pool, signature = self._executor(), self._signature()
            futures = [pool.submit(metrics_batch, self.directory, signature, strategy_id, chunk, bars, eval_from, settings)
                       for chunk in chunks]
        except (BrokenProcessPool, OSError, RuntimeError):
            self.close()
            return None
        parts = self._gather(futures, cancel, on_chunk)
        return None if parts is None else [m for part in parts for m in part]

    def slices(self, strategy_id, params, pieces, settings, cancel=None, on_chunk=None):
        """A full run per (bars, eval_from) piece, in order; None means "run it yourself"."""
        if not self.usable or len(pieces) < MIN_PARALLEL:
            return None
        size = max(1, -(-len(pieces) // (self.workers * 3)))
        chunks = [pieces[i:i + size] for i in range(0, len(pieces), size)]
        try:
            pool, signature = self._executor(), self._signature()
            futures = [pool.submit(slice_batch, self.directory, signature, strategy_id, params, chunk, settings)
                       for chunk in chunks]
        except (BrokenProcessPool, OSError, RuntimeError):
            self.close()
            return None
        parts = self._gather(futures, cancel, on_chunk)
        return None if parts is None else [r for part in parts for r in part]
