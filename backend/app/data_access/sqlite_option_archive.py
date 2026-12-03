"""Option chains kept for good: every snapshot that was fetched, and a summary row per snapshot to chart over time."""
from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

SIDE_COLUMNS = ("bid", "ask", "last", "close", "iv", "delta", "gamma", "oi", "volume")
SUMMARY_COLUMNS = ("spot", "atm_iv", "call_wall", "put_wall", "max_pain", "put_call_oi", "expected_move", "call_oi", "put_oi")


class SqliteOptionArchive:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(str(self.path), check_same_thread=False)
        with self._lock:
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.execute("PRAGMA synchronous=NORMAL")
            self._db.execute("CREATE TABLE IF NOT EXISTS option_rows(symbol TEXT, expiry TEXT, asof INTEGER, strike REAL, right TEXT, "
                             + ", ".join(f"{c} REAL" for c in SIDE_COLUMNS) + ", PRIMARY KEY(symbol, expiry, asof, strike, right)) WITHOUT ROWID")
            self._db.execute("CREATE TABLE IF NOT EXISTS option_summary(symbol TEXT, expiry TEXT, asof INTEGER, "
                             + ", ".join(f"{c} REAL" for c in SUMMARY_COLUMNS) + ", PRIMARY KEY(symbol, expiry, asof)) WITHOUT ROWID")
            self._db.commit()

    def store(self, symbol: str, expiry: str, asof: int, rows: list[dict], summary: dict, spot: float) -> int:
        """Save one snapshot (idempotent for the same symbol, expiry and time). Returns the number of option rows written."""
        flat = []
        for row in rows:
            for right, key in (("C", "call"), ("P", "put")):
                side = row.get(key)
                if side:
                    flat.append((symbol, expiry, int(asof), float(row["strike"]), right, *(side.get(c) for c in SIDE_COLUMNS)))
        values = {**summary, "spot": spot}
        with self._lock:
            with self._db:
                self._db.executemany(f"INSERT OR REPLACE INTO option_rows VALUES (?,?,?,?,?,{','.join('?' * len(SIDE_COLUMNS))})", flat)
                self._db.execute(f"INSERT OR REPLACE INTO option_summary VALUES (?,?,?,{','.join('?' * len(SUMMARY_COLUMNS))})",
                                 (symbol, expiry, int(asof), *(values.get(c) for c in SUMMARY_COLUMNS)))
        return len(flat)

    def oi_before(self, symbol: str, expiry: str, before_ts: int, max_age: int) -> dict:
        """Open interest per (strike, right) from the newest snapshot taken at or before ``before_ts`` and no older than
        ``max_age`` seconds before it; empty when there is none."""
        with self._lock:
            newest = self._db.execute("SELECT MAX(asof) FROM option_rows WHERE symbol=? AND expiry=? AND asof<=? AND asof>=?",
                                      (symbol, expiry, int(before_ts), int(before_ts) - int(max_age))).fetchone()[0]
            if newest is None:
                return {}
            found = self._db.execute("SELECT strike, right, oi FROM option_rows WHERE symbol=? AND expiry=? AND asof=? AND oi IS NOT NULL",
                                     (symbol, expiry, newest)).fetchall()
        return {(strike, right): oi for strike, right, oi in found}

    def summaries(self, symbol: str, start_ts: int, end_ts: int, expiry: str | None = None) -> list[dict]:
        """Recorded summaries in [start_ts, end_ts), oldest first, optionally for one expiry."""
        sql = "SELECT expiry, asof, " + ", ".join(SUMMARY_COLUMNS) + " FROM option_summary WHERE symbol=? AND asof>=? AND asof<?"
        args: list = [symbol, int(start_ts), int(end_ts)]
        if expiry:
            sql, args = sql + " AND expiry=?", args + [expiry]
        with self._lock:
            found = self._db.execute(sql + " ORDER BY asof", args).fetchall()
        return [dict(zip(("expiry", "asof", *SUMMARY_COLUMNS), row)) for row in found]

    def close(self) -> None:
        with self._lock:
            self._db.close()
