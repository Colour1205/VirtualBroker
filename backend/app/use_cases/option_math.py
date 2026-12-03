"""Option pricing maths and chain summaries: implied volatility, Greeks, call and put walls, max pain, expected move.

Plain functions on numbers. Prices use Black-Scholes without dividends (American-style early exercise is ignored), which is
close enough to read the market's volatility from a price; use the exchange's own figures when they are available.
"""
from __future__ import annotations

from math import erf, exp, log, pi, sqrt
from typing import Optional

RATE = 0.04  # yearly risk-free rate used when a price has to be turned into a volatility
YEAR_SECONDS = 365 * 86_400
MIN_YEARS = 0.5 / 365  # a contract about to expire still gets a sensible volatility


def _cdf(x: float) -> float:
    return 0.5 * (1 + erf(x / sqrt(2)))


def _pdf(x: float) -> float:
    return exp(-x * x / 2) / sqrt(2 * pi)


def years_to(expiry: str, now: float) -> float:
    """Years from ``now`` (epoch seconds) to the close of the expiry day (YYYYMMDD, about 21:00 UTC)."""
    from datetime import datetime, timezone
    day = datetime.strptime(expiry, "%Y%m%d").replace(hour=21, tzinfo=timezone.utc)
    return max((day.timestamp() - now) / YEAR_SECONDS, MIN_YEARS)


def session_anchor(now: float) -> float:
    """The moment option prices were last live: now during the US session (13:30 to 21:00 UTC on weekdays), otherwise the
    latest session close. Prices read after hours or at the weekend still carry that time to expiry."""
    from datetime import datetime, timedelta, timezone
    moment = datetime.fromtimestamp(now, timezone.utc)
    close = moment.replace(hour=21, minute=0, second=0, microsecond=0)
    opening = moment.replace(hour=13, minute=30, second=0, microsecond=0)
    if moment.weekday() < 5 and opening <= moment < close:
        return now
    if moment.weekday() < 5 and moment >= close:
        return close.timestamp()
    day = close - timedelta(days=1)
    while day.weekday() >= 5 or day > moment:
        day -= timedelta(days=1)
    return day.timestamp()


def price(spot: float, strike: float, years: float, vol: float, right: str, rate: float = RATE) -> float:
    discounted = strike * exp(-rate * years)
    if years <= 0 or vol <= 0:
        return max(spot - discounted, 0.0) if right == "C" else max(discounted - spot, 0.0)
    root = vol * sqrt(years)
    d1 = (log(spot / strike) + (rate + vol * vol / 2) * years) / root
    call = spot * _cdf(d1) - discounted * _cdf(d1 - root)
    return call if right == "C" else call - spot + discounted


def greeks(spot: float, strike: float, years: float, vol: float, right: str, rate: float = RATE) -> dict:
    root = vol * sqrt(years)
    d1 = (log(spot / strike) + (rate + vol * vol / 2) * years) / root
    delta = _cdf(d1) if right == "C" else _cdf(d1) - 1
    return {"delta": delta, "gamma": _pdf(d1) / (spot * root), "vega": spot * _pdf(d1) * sqrt(years) / 100}


def implied_vol(option_price: float, spot: float, strike: float, years: float, right: str, rate: float = RATE) -> Optional[float]:
    """The volatility that makes the model price equal ``option_price``, or None when no such volatility exists."""
    if not (option_price > 0 and spot > 0 and strike > 0 and years > 0):
        return None
    low, high = 0.01, 5.0
    if price(spot, strike, years, low, right, rate) > option_price or price(spot, strike, years, high, right, rate) < option_price:
        return None  # below intrinsic value (a stale or crossed quote) or beyond 500%
    for _ in range(60):
        mid = (low + high) / 2
        if price(spot, strike, years, mid, right, rate) < option_price:
            low = mid
        else:
            high = mid
    return (low + high) / 2


def usable_price(side: dict) -> Optional[float]:
    """The best price to read a volatility from: the mid of a live quote, else the last trade, else the previous close."""
    bid, ask = side.get("bid"), side.get("ask")
    if bid and ask and bid > 0 and ask > 0 and ask >= bid:
        return (bid + ask) / 2
    for key in ("last", "close"):
        if side.get(key) and side[key] > 0:
            return side[key]
    return None


def fill_greeks(rows: list[dict], spot: float, years: float) -> None:
    """Give every side that lacks them an implied volatility and Greeks computed from its price."""
    for row in rows:
        for right, key in (("C", "call"), ("P", "put")):
            side = row.get(key)
            if not side:
                continue
            if side.get("iv") is None:
                found = usable_price(side)
                side["iv"] = implied_vol(found, spot, row["strike"], years, right) if found else None
            if side.get("iv") and (side.get("delta") is None or side.get("gamma") is None):
                side.update({k: v for k, v in greeks(spot, row["strike"], years, side["iv"], right).items() if k in ("delta", "gamma")})


def summarize(rows: list[dict], spot: float, years: float) -> dict:
    """Walls and volatility figures for one expiry. ``rows`` hold per-strike ``call`` and ``put`` dicts with oi, iv."""
    def oi(row, key):
        return (row.get(key) or {}).get("oi") or 0

    above = [r for r in rows if r["strike"] >= spot and oi(r, "call") > 0]
    below = [r for r in rows if r["strike"] <= spot and oi(r, "put") > 0]
    call_wall = max(above or [r for r in rows if oi(r, "call") > 0], key=lambda r: oi(r, "call"), default=None)
    put_wall = max(below or [r for r in rows if oi(r, "put") > 0], key=lambda r: oi(r, "put"), default=None)
    ivs = []
    for row in sorted(rows, key=lambda r: abs(r["strike"] - spot))[:4]:  # the strikes around the money
        ivs += [side["iv"] for side in (row.get("call"), row.get("put")) if side and side.get("iv")]
    atm_iv = sum(ivs[:2]) / len(ivs[:2]) if ivs else None  # the nearest strike's call and put
    calls, puts = sum(oi(r, "call") for r in rows), sum(oi(r, "put") for r in rows)
    pain, best = None, None
    for settle in (r["strike"] for r in rows):
        total = sum(oi(r, "call") * max(0.0, settle - r["strike"]) + oi(r, "put") * max(0.0, r["strike"] - settle) for r in rows)
        if best is None or total < best:
            pain, best = settle, total
    move = spot * atm_iv * sqrt(years) if atm_iv else None
    return {"atm_iv": atm_iv, "call_wall": call_wall["strike"] if call_wall else None,
            "call_wall_oi": oi(call_wall, "call") if call_wall else None,
            "put_wall": put_wall["strike"] if put_wall else None, "put_wall_oi": oi(put_wall, "put") if put_wall else None,
            "max_pain": pain if calls + puts else None, "put_call_oi": puts / calls if calls else None,
            "call_oi": calls, "put_oi": puts, "expected_move": move,
            "move_low": spot - move if move else None, "move_high": spot + move if move else None}
