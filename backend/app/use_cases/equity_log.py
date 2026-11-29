"""Account value samples for modes where prices come from the real market, so the portfolio graph can be drawn
from what the account was actually worth rather than rebuilt from a simulated price tape."""
from __future__ import annotations

RANGES = {"1D": 86_400, "1W": 7 * 86_400, "1M": 30 * 86_400, "3M": 90 * 86_400, "1Y": 365 * 86_400, "ALL": None}
MAX_POINTS = 240


class EquityLog:
    def __init__(self, store):
        self.store = store

    def record(self, clock: int, equity: float) -> None:
        self.store.insert_one("equity_samples", {"_id": f"s{clock}", "t": int(clock), "e": round(float(equity), 2)})

    def performance(self, period: str, clock: int, equity: float) -> dict:
        """Same shape as the simulated tape's performance: profit and loss over the chosen window."""
        if period not in RANGES:
            raise ValueError("Unknown portfolio period")
        window = RANGES[period]
        since = 0 if window is None else clock - window
        samples = self.store.find("equity_samples", predicate=lambda d: d["t"] >= since, sort_key=lambda d: d["t"])
        samples = [(d["t"], d["e"]) for d in samples]
        if not samples:
            return {"period": period, "points": [{"time": int(clock), "pnl": 0.0}], "change": 0.0,
                    "equity": round(equity, 2), "percent": 0.0}
        stride = max(1, len(samples) // MAX_POINTS)
        base = samples[0][1]
        points = [{"time": t, "pnl": round(e - base, 2)} for t, e in samples[::stride]]
        points.append({"time": int(clock), "pnl": round(equity - base, 2)})
        return {"period": period, "points": points, "change": points[-1]["pnl"], "equity": round(equity, 2),
                "percent": (equity - base) / base * 100 if base else None}
