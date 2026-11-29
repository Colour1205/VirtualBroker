"""SQLite archive of candles (1-minute from the live market, daily for generated markets).

SQLite is used because scanning ndjson files cannot serve millions of rows quickly; one indexed table answers a
range query without reading the rest. A MongoDB time-series adapter can implement the same
``BarArchiveInterface`` later without touching the callers.
"""
from __future__ import annotations

import math
import sqlite3
import threading
from pathlib import Path
from typing import Optional

from backend.app.use_cases.bar_archive_interface import INTERVALS

COLUMNS = ("time", "open", "high", "low", "close", "volume")


class SqliteBarArchive:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(str(self.path), check_same_thread=False)
        with self._lock:
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.execute("PRAGMA synchronous=NORMAL")
            self._db.execute("CREATE TABLE IF NOT EXISTS bars(symbol TEXT, interval TEXT, time INTEGER, open REAL, high REAL, low REAL, "
                             "close REAL, volume INTEGER, PRIMARY KEY(symbol, interval, time)) WITHOUT ROWID")
            self._db.execute("CREATE TABLE IF NOT EXISTS spans(symbol TEXT, interval TEXT, start INTEGER, end INTEGER, "
                             "PRIMARY KEY(symbol, interval, start)) WITHOUT ROWID")
            self._db.commit()

    @staticmethod
    def _interval(interval: str) -> str:
        if interval not in INTERVALS:
            raise ValueError(f"Unsupported interval {interval!r}; use one of {INTERVALS}")
        return interval

    @staticmethod
    def _row(bar: dict) -> tuple:
        stamp = bar.get("time")
        if isinstance(stamp, bool) or not isinstance(stamp, int):
            raise ValueError(f"Bar time must be an integer, got {stamp!r}")
        prices = [bar.get(key) for key in ("open", "high", "low", "close")]
        for price in prices:
            if isinstance(price, bool) or not isinstance(price, (int, float)) or not math.isfinite(price) or price <= 0:
                raise ValueError(f"Bar prices must be finite and positive, got {price!r}")
        volume = bar.get("volume", 0)
        if isinstance(volume, bool) or not isinstance(volume, (int, float)) or not math.isfinite(volume) or volume < 0:
            raise ValueError(f"Bar volume must be a finite number of at least 0, got {volume!r}")
        return (stamp, *map(float, prices), int(volume))

    def store(self, symbol: str, bars: list[dict], interval: str = "1m") -> int:
        rows = [(symbol, self._interval(interval), *self._row(bar)) for bar in bars]  # validate everything before writing anything
        if not rows:
            return 0
        with self._lock:
            with self._db:
                self._db.executemany("INSERT OR REPLACE INTO bars VALUES (?,?,?,?,?,?,?,?)", rows)
        return len(rows)

    def bars(self, symbol: str, start_ts: int, end_ts: int, interval: str = "1m") -> list[dict]:
        interval = self._interval(interval)
        with self._lock:
            rows = self._db.execute("SELECT time, open, high, low, close, volume FROM bars "
                                    "WHERE symbol=? AND interval=? AND time>=? AND time<? ORDER BY time", (symbol, interval, int(start_ts), int(end_ts))).fetchall()
        return [dict(zip(COLUMNS, row)) for row in rows]

    def coverage(self, symbol: str, interval: str = "1m") -> Optional[tuple[int, int]]:
        interval = self._interval(interval)
        with self._lock:
            # two index lookups: MIN and MAX in one statement would read every row of the symbol
            first = self._db.execute("SELECT time FROM bars WHERE symbol=? AND interval=? ORDER BY time LIMIT 1", (symbol, interval)).fetchone()
            last = self._db.execute("SELECT time FROM bars WHERE symbol=? AND interval=? ORDER BY time DESC LIMIT 1", (symbol, interval)).fetchone()
        return None if first is None else (first[0], last[0])

    def count(self, symbol: str, interval: str = "1m") -> int:
        interval = self._interval(interval)
        with self._lock:
            return self._db.execute("SELECT COUNT(*) FROM bars WHERE symbol=? AND interval=?", (symbol, interval)).fetchone()[0]

    def mark(self, symbol: str, interval: str, start_ts: int, end_ts: int) -> None:
        interval = self._interval(interval)
        start, end = int(start_ts), int(end_ts)
        if end <= start:
            return
        with self._lock:
            with self._db:
                rows = self._db.execute("SELECT start, end FROM spans WHERE symbol=? AND interval=? AND start<=? AND end>=?",
                                        (symbol, interval, end, start)).fetchall()  # overlapping or touching spans merge
                for first, last in rows:
                    start, end = min(start, first), max(end, last)
                self._db.execute("DELETE FROM spans WHERE symbol=? AND interval=? AND start<=? AND end>=?",
                                 (symbol, interval, end, start))
                self._db.execute("INSERT OR REPLACE INTO spans VALUES (?,?,?,?)", (symbol, interval, start, end))

    def missing(self, symbol: str, interval: str, start_ts: int, end_ts: int) -> list[tuple[int, int]]:
        interval = self._interval(interval)
        start, end = int(start_ts), int(end_ts)
        with self._lock:
            spans = self._db.execute("SELECT start, end FROM spans WHERE symbol=? AND interval=? AND end>? AND start<? ORDER BY start",
                                     (symbol, interval, start, end)).fetchall()
        gaps, cursor = [], start
        for first, last in spans:
            if first > cursor:
                gaps.append((cursor, first))
            cursor = max(cursor, last)
        if cursor < end:
            gaps.append((cursor, end))
        return gaps

    def symbols(self, interval: str = "1m") -> list[str]:
        interval = self._interval(interval)
        with self._lock:
            return [row[0] for row in self._db.execute("SELECT DISTINCT symbol FROM bars WHERE interval=? ORDER BY symbol", (interval,))]

    def close(self) -> None:
        with self._lock:
            self._db.close()
