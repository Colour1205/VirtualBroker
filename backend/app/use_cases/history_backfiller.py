"""Background service that slowly fills the bar archive with as much 1-minute history as the market has.

IBKR allows roughly 60 history requests per 10 minutes in total and the live chart shares that budget, so the
backfiller makes one request every ``request_seconds`` and can wait while the rest of the app is busy.
"""
from __future__ import annotations

import sys
import threading
import time
from typing import Callable, Optional

from backend.app.use_cases.bar_archive_interface import BarArchiveInterface
from backend.app.use_cases.history_source_interface import HistorySourceInterface

DAY = 86_400
EMPTY_CHUNKS_TO_COMPLETE = 3
MIN_EMPTY_DAYS_WITH_HEAD = 14  # with a known head, short empty stretches are just holidays
GROW_AFTER_SUCCESSES = 3
RETRY_SECONDS = 60.0
ERROR_RETRY_SECONDS = 300.0


class _Track:
    """What the backfiller remembers about one symbol."""

    def __init__(self, chunk_days: int):
        self.chunk_days = chunk_days
        self.head: Optional[int] = None
        self.head_known = False
        self.forward_cursor: Optional[int] = None
        self.backward_cursor: Optional[int] = None
        self.complete = False
        self.empty_chunks = 0
        self.empty_days = 0
        self.successes = 0
        self.error: Optional[str] = None
        self.retry_at = 0.0
        self.touched = False


class HistoryBackfiller(threading.Thread):
    def __init__(self, source: HistorySourceInterface, archive: BarArchiveInterface, symbols: Callable[[], list[str]], *,
                 request_seconds: float = 12.0, now: Callable[[], float] = time.time,
                 pause: Optional[Callable[[float], None]] = None, first_chunk_days: int = 7, min_chunk_days: int = 1,
                 idle_check: Optional[Callable[[], bool]] = None):
        super().__init__(daemon=True, name="history-backfiller")
        self.source, self.archive, self.symbols = source, archive, symbols
        self.request_seconds, self.now, self.pause = request_seconds, now, pause
        self.first_chunk_days, self.min_chunk_days = first_chunk_days, min_chunk_days
        self.idle_check = idle_check
        self.stop_event = threading.Event()
        self._lock = threading.RLock()
        self._tracks: dict[str, _Track] = {}
        self._turn = 0
        self._resume_at = 0.0

    # --- public ---

    def status(self) -> dict:
        names = list(self.symbols())
        with self._lock:
            tracks = {name: self._tracks.get(name) for name in names}
            states = {}
            for name, track in tracks.items():
                if track is None or not track.touched:
                    states[name] = ("queued", None)
                elif track.error:
                    states[name] = ("error", track.error)
                else:
                    states[name] = ("complete" if track.complete else "running", None)
        result = {}
        for name in names:
            cover = self.archive.coverage(name)
            result[name] = {"first": cover[0] if cover else None, "last": cover[1] if cover else None,
                            "bars": self.archive.count(name), "state": states[name][0], "error": states[name][1]}
        return result

    def step(self) -> dict:
        """At most one request. Returns {"action": ..., "symbol": ..., "bars": n}; action is forward, backward,
        head, error, wait or idle."""
        if self.idle_check is not None and not self.idle_check():
            return {"action": "wait", "reason": "busy"}
        current = self.now()
        with self._lock:
            if current < self._resume_at:
                return {"action": "wait", "reason": "offline"}
            names = list(dict.fromkeys(self.symbols()))
            for offset in range(len(names)):
                name = names[(self._turn + offset) % len(names)]
                track = self._tracks.setdefault(name, _Track(self.first_chunk_days))
                if track.retry_at > current:
                    continue
                plan = self._plan(name, track, int(current))
                if plan is None:
                    continue
                self._turn = (self._turn + offset + 1) % len(names)
                track.touched = True
                break
            else:
                return {"action": "idle"}
        return self._run(name, track, plan, int(current))

    def run(self) -> None:
        wait = self.request_seconds  # let the live chart make its first requests before backfilling starts
        try:
            while not self._sleep(wait):
                try:
                    result = self.step()
                except Exception as exc:  # never let the thread die
                    print(f"history backfill error: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
                    result = {"action": "wait"}
                requested = result["action"] in ("forward", "backward", "head")
                wait = self.request_seconds if requested else max(self.request_seconds, 1.0)
        finally:
            close = getattr(self.archive, "close", None)  # the session is going away; release the file
            if close is not None:
                close()

    # --- internals ---

    def _sleep(self, seconds: float) -> bool:
        if self.pause is not None:
            self.pause(seconds)
            return self.stop_event.is_set()
        return self.stop_event.wait(seconds)

    def _plan(self, name: str, track: _Track, now: int) -> Optional[tuple[str, int, int]]:
        """(direction, begin, end) for the next request of this symbol, or None when it needs nothing."""
        chunk = track.chunk_days * DAY
        cover = self.archive.coverage(name)
        if cover is None and track.backward_cursor is None:
            return ("forward", now - chunk, now)
        if cover is not None:
            last = cover[1] + 60
            if track.forward_cursor is not None:
                last = max(last, track.forward_cursor)
            if now - last > chunk:
                return ("forward", last, min(now, last + chunk))
        if track.complete:
            return None
        ends = [value for value in (cover[0] if cover else None, track.backward_cursor) if value is not None]
        end = min(ends)
        if not track.head_known:
            return ("head", end, end)
        if track.head is not None and end <= track.head:
            track.complete = True
            return None
        begin = end - chunk
        if track.head is not None:
            begin = max(begin, track.head)
        return ("backward", begin, end)

    def _run(self, name: str, track: _Track, plan: tuple[str, int, int], now: int) -> dict:
        direction, begin, end = plan
        try:
            if direction == "head":
                head = self.source.head_timestamp(name)
                with self._lock:
                    track.head, track.head_known, track.error = head, True, None
                return {"action": "head", "symbol": name, "head": head, "bars": 0}
            rows = [bar for bar in self.source.fetch_minutes(name, begin, end) if begin <= bar["time"] < end]
            rows = [bar for bar in rows if bar["time"] + 60 <= now]  # a forming candle would be stored unfinished
            stored = self.archive.store(name, rows)
        except ConnectionError as exc:
            with self._lock:
                self._resume_at = self.now() + RETRY_SECONDS
            return {"action": "wait", "reason": "offline", "symbol": name, "detail": str(exc)}
        except ValueError as exc:
            with self._lock:
                track.successes = 0
                if track.chunk_days > self.min_chunk_days:
                    track.chunk_days = max(self.min_chunk_days, track.chunk_days // 2)
                else:
                    track.error, track.retry_at = str(exc) or "request refused", self.now() + ERROR_RETRY_SECONDS
            return {"action": "error", "symbol": name, "error": str(exc)}
        except Exception as exc:
            with self._lock:
                track.error, track.retry_at = f"{type(exc).__name__}: {exc}", self.now() + ERROR_RETRY_SECONDS
            return {"action": "error", "symbol": name, "error": str(exc)}
        with self._lock:
            track.error = None
            track.successes += 1
            if track.successes >= GROW_AFTER_SUCCESSES and track.chunk_days < self.first_chunk_days:
                track.chunk_days, track.successes = min(self.first_chunk_days, track.chunk_days * 2), 0
            if direction == "forward":
                track.forward_cursor = end
                if track.backward_cursor is None:  # the first window is covered even when the market was closed
                    track.backward_cursor = begin
            else:
                track.backward_cursor = begin
                if track.head is not None and begin <= track.head:
                    track.complete = True
                elif rows:
                    track.empty_chunks = track.empty_days = 0
                else:
                    track.empty_chunks += 1
                    track.empty_days += (end - begin) // DAY
                    if track.empty_chunks >= EMPTY_CHUNKS_TO_COMPLETE and (
                            track.head is None or track.empty_days >= MIN_EMPTY_DAYS_WITH_HEAD):
                        track.complete = True
        return {"action": direction, "symbol": name, "bars": stored}
