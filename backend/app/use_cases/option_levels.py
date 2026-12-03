"""Strike-level view of an option chain across several expiries: open interest, volume, gamma exposure (GEX), notional value,
walls ranked by GEX or by open interest, net GEX and the gamma flip.

GEX is the dollar change in dealers' hedging per 1% move in the stock: gamma x open interest x 100 x price^2 x 1%. Calls count
positive and puts negative, which assumes customers are net long calls and net short puts (the usual convention); open interest
alone cannot show who really holds the contracts, so treat the sign as an assumption.
"""
from __future__ import annotations

from math import exp, log, pi, sqrt
from typing import Callable, Optional

MULTIPLIER = 100


def gex(gamma: Optional[float], oi: Optional[float], spot: float) -> float:
    """Gamma exposure of one side of a strike in dollars per 1% move (always positive; the caller applies the sign)."""
    if not gamma or not oi:
        return 0.0
    return gamma * oi * MULTIPLIER * spot * spot * 0.01


def _gamma_at(spot: float, strike: float, years: float, vol: float) -> float:
    root = vol * sqrt(years)
    d1 = (log(spot / strike) + (0.04 + vol * vol / 2) * years) / root
    return exp(-d1 * d1 / 2) / sqrt(2 * pi) / (spot * root)


def gamma_flip(contracts: list[tuple], spot: float) -> Optional[float]:
    """The price, within 15% of the current one, where net GEX changes sign (closest to the current price), or None.
    ``contracts`` hold (sign, strike, years, iv, oi); the profile re-prices gamma at each trial price."""
    usable = [c for c in contracts if c[3] and c[4] and c[2] > 0]
    if not usable:
        return None
    grid = [spot * (0.85 + 0.005 * i) for i in range(61)]
    profile = [sum(sign * _gamma_at(price, strike, years, vol) * oi * MULTIPLIER * price * price * 0.01
                   for sign, strike, years, vol, oi in usable) for price in grid]
    crossings = []
    for (p0, v0), (p1, v1) in zip(zip(grid, profile), zip(grid[1:], profile[1:])):
        if v0 == 0 or v0 * v1 < 0:
            crossings.append(p0 if v1 == v0 else p0 + (p1 - p0) * (0 - v0) / (v1 - v0))
    return min(crossings, key=lambda p: abs(p - spot)) if crossings else None


def build_levels(chains: list[dict], previous: Optional[Callable[[str], dict]] = None) -> dict:
    """Merge chains of the same symbol (one per expiry) into strike levels.

    ``previous(expiry)`` may return {(strike, "C"/"P"): open interest} from an earlier day, to show the change since then."""
    if not chains:
        raise ValueError("No chains to combine")
    spot = chains[0]["spot"]
    levels: dict[float, dict] = {}
    contracts = []
    for chain in chains:
        before = previous(chain["expiry"]) if previous else {}
        for row in chain["rows"]:
            level = levels.setdefault(row["strike"], {"strike": row["strike"], "by_expiry": {}})
            for right, key in (("C", "call"), ("P", "put")):
                side = row.get(key)
                if not side:
                    continue
                entry = level.setdefault(key, {"oi": 0.0, "volume": 0.0, "gex": 0.0, "iv_weight": 0.0, "iv_sum": 0.0, "oi_change": None})
                oi = side.get("oi") or 0.0
                entry["oi"] += oi
                entry["volume"] += side.get("volume") or 0.0
                entry["gex"] += gex(side.get("gamma"), oi, spot)
                if side.get("iv"):
                    entry["iv_sum"] += side["iv"] * (oi or 1.0)
                    entry["iv_weight"] += oi or 1.0
                    contracts.append((1 if right == "C" else -1, row["strike"], chain["years"], side["iv"], oi))
                old = before.get((row["strike"], right))
                if old is not None:
                    entry["oi_change"] = (entry["oi_change"] or 0.0) + oi - old
                if oi:
                    level["by_expiry"].setdefault(chain["expiry"], {"call": 0.0, "put": 0.0})[key] += oi
    totals = {"call_oi": 0.0, "put_oi": 0.0, "call_gex": 0.0, "put_gex": 0.0}
    for level in levels.values():
        for key in ("call", "put"):
            entry = level.get(key)
            if entry is None:
                continue
            entry["iv"] = entry["iv_sum"] / entry["iv_weight"] if entry["iv_weight"] else None
            entry["notional"] = entry["oi"] * MULTIPLIER * spot
            for scratch in ("iv_sum", "iv_weight"):
                entry.pop(scratch)
            totals[f"{key}_oi"] += entry["oi"]
            totals[f"{key}_gex"] += entry["gex"]
    ordered = [levels[k] for k in sorted(levels)]
    for level in ordered:
        level["distance_pct"] = 100 * (level["strike"] / spot - 1)
        for key, total in (("call", totals["call_oi"]), ("put", totals["put_oi"])):
            if level.get(key):
                level[key]["share"] = level[key]["oi"] / total if total else None
        level["net_gex"] = (level.get("call", {}).get("gex", 0.0)) - (level.get("put", {}).get("gex", 0.0))

    def top(key, by, keep):
        return max((l for l in ordered if l.get(key) and l[key][by] > 0 and keep(l["strike"])), key=lambda l: l[key][by], default=None)

    walls = {}
    for by in ("gex", "oi"):
        call, put = top("call", by, lambda k: k >= spot), top("put", by, lambda k: k <= spot)
        walls[by] = {"call": call["strike"] if call else None, "put": put["strike"] if put else None}
    front = chains[0]["summary"]
    return {"symbol": chains[0]["symbol"], "spot": spot, "expiries": [c["expiry"] for c in chains], "expirations": chains[0]["expirations"],
            "years": chains[0]["years"], "asof": chains[0]["asof"], "source": chains[0]["source"], "strikes": ordered,
            "summary": {**totals, "net_gex": totals["call_gex"] - totals["put_gex"], "gamma_flip": gamma_flip(contracts, spot),
                        "walls": walls, "atm_iv": front.get("atm_iv"), "expected_move": front.get("expected_move"), "max_pain": front.get("max_pain"),
                        "put_call_oi": totals["put_oi"] / totals["call_oi"] if totals["call_oi"] else None}}
