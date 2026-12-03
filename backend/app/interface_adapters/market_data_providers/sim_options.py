"""Option chains for the simulated market: Black-Scholes prices around the simulated price, with a volatility smile and
open interest that clusters at round strikes. Deterministic for a symbol and expiry, and clearly marked as simulated."""
from __future__ import annotations

import hashlib
import math
import time
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional

from backend.app.use_cases import option_math
from backend.app.use_cases.option_levels import build_levels

BASE_VOL = 0.38


def _unit(*parts) -> float:
    """A repeatable pseudo-random number in [0, 1) for the given parts."""
    return int(hashlib.sha256("|".join(map(str, parts)).encode()).hexdigest()[:8], 16) / 0x100000000


class SimOptions:
    def __init__(self, feed, now: Callable[[], float] = time.time):
        self.feed, self.now = feed, now

    def _spot(self, symbol: str) -> float:
        return float(self.feed.get_live_quote(symbol).last.amount())

    def _expirations(self) -> list[str]:
        today = datetime.fromtimestamp(self.now(), timezone.utc).date()
        day, found = today, []
        while len(found) < 12:
            if day.weekday() == 4:
                found.append(day.strftime("%Y%m%d"))
            day += timedelta(days=1)
        return found

    @staticmethod
    def _step(spot: float) -> float:
        return 0.5 if spot < 25 else 1.0 if spot < 100 else 2.5 if spot < 250 else 5.0 if spot < 1000 else 10.0

    def _side(self, symbol, expiry, strike, right, spot, years, step) -> dict:
        move = math.log(strike / spot)
        vol = BASE_VOL * (1 + 8 * 0.6 * move * move - 0.25 * move)  # a smile, steeper on the downside
        fair = option_math.price(spot, strike, years, vol, right)
        round_bonus = 2.2 if strike % (step * 4) == 0 else 1.0
        near_bonus = math.exp(-((strike - spot) / (spot * 0.06)) ** 2)
        side = {"bid": round(max(fair * 0.985 - 0.01, 0.01), 2), "ask": round(fair * 1.015 + 0.01, 2),
                "last": round(fair, 2), "close": round(fair, 2), "iv": vol,
                "oi": float(int((300 + 9000 * near_bonus * _unit(symbol, expiry, strike, right)) * round_bonus)),
                "volume": float(int(2000 * near_bonus * _unit(symbol, expiry, strike, right, "v")))}
        greeks = option_math.greeks(spot, strike, years, vol, right)
        side["delta"], side["gamma"] = greeks["delta"], greeks["gamma"]
        return side

    # --- what the option account needs ---

    def spot(self, symbol: str) -> float:
        return self._spot(symbol)

    def quotes(self, wanted: list[tuple]) -> dict[str, dict]:
        """Quotes for (symbol, expiry, strike, right) tuples, priced from the simulated underlying right now."""
        found = {}
        for symbol, expiry, strike, right in wanted:
            spot = self._spot(symbol)
            side = self._side(symbol, expiry, strike, right, spot, option_math.years_to(expiry, self.now()), self._step(spot))
            found[f"{symbol} {expiry} {right}{strike:g}"] = {k: side[k] for k in ("bid", "ask", "last", "close", "iv")}
        return found

    def underlying_close(self, symbol: str, expiry: str) -> float:
        return self._spot(symbol)  # the simulated market has no separate closing print

    def chain(self, symbol: str, expiry: Optional[str] = None, width: float = 0.12, fresh: bool = False) -> dict:
        if symbol not in self.feed.securities:
            raise ValueError(f"Unknown symbol {symbol}")
        spot = self._spot(symbol)
        expirations = self._expirations()
        expiry = expiry if expiry in expirations else expirations[0]
        years = option_math.years_to(expiry, self.now())
        step = self._step(spot)
        width = min(max(float(width), 0.02), 0.5)
        centre = round(spot / step) * step
        count = max(3, min(int(spot * width / step), 30))
        rows = []
        for k in range(-count, count + 1):
            strike = round(centre + k * step, 2)
            if strike <= 0:
                continue
            row = {"strike": strike}
            for right, key in (("C", "call"), ("P", "put")):
                row[key] = self._side(symbol, expiry, strike, right, spot, years, step)
            rows.append(row)
        return {"symbol": symbol, "spot": spot, "expiry": expiry, "expirations": expirations, "years": years, "asof": int(self.now()),
                "source": "simulated", "rows": rows, "summary": option_math.summarize(rows, spot, years)}


    def levels(self, symbol: str, count: int = 4, width: float = 0.12, fresh: bool = False) -> dict:
        """Strike levels combined over the nearest ``count`` expiries: OI, volume, GEX, notional, walls and the gamma flip."""
        first = self.chain(symbol, None, width, fresh)
        expiries = first["expirations"][:max(1, min(int(count), 8))]
        chains = [first if e == first["expiry"] else self.chain(symbol, e, width, fresh) for e in expiries]
        return build_levels(chains)

    def history(self, symbol: str, start_ts: int, end_ts: int) -> list[dict]:
        return []  # simulated chains are not recorded
