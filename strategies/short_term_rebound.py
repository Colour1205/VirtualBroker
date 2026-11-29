"""Short-term rebound after a support break, on daily candles.

1. A strong support is a price zone that held several times (clustered swing lows).
2. Candle L is a red day that closes below that support. It may break it during the day or by gapping down.
3. After L, while price stays below the support, a red candle R that closes below the previous candle's low (its lower wick),
   followed by a green candle G that closes in the upper part of R's range (or above it), is the entry, taken at G's close.
4. Stop: R's low (the wick), never more than ``stop_cap_pct`` below the entry.
   Target: L's closing price, or the EMA of ``ema_period`` days if price reaches that first.
5. Close at the end of day ``max_hold_days`` after the entry if neither was hit.
6. The setup is dropped when price closes back at or above the support, or when L's close is closer to the entry than
   ``min_target_pct``. Each candle L is traded at most once.

Everything is derived from the candles, so the strategy keeps no state between candles and works the same in a live run.
"""
from bisect import bisect_left, bisect_right

from backend.app.sdk.base_strategy import BaseStrategy, Param
from backend.app.sdk.indicators import ema

PIVOT = 2  # a swing low is lower than the two candles on each side


class ShortTermRebound(BaseStrategy):
    name = "Short-term rebound"
    description = ("After a red candle closes below a strong support, buys the first red-then-green reversal at the green close, "
                   "with a stop under the red candle and a target at the broken candle's close or the EMA.")
    params = {
        "support_lookback": Param(120, 40, 250, 5, "Support lookback (days)"),
        "support_touches": Param(3, 2, 6, 1, "Touches for a strong support"),
        "support_zone_pct": Param(1.0, 0.3, 3.0, 0.1, "Support zone width (%)"),
        "break_pct": Param(1.0, 0.2, 8.0, 0.2, "Close below support by (%)"),
        "setup_window": Param(25, 5, 60, 1, "Days to find red then green"),
        "green_close_frac": Param(0.5, 0.3, 1.0, 0.05, "Green closes this far up the red candle"),
        "ema_period": Param(10, 3, 50, 1, "EMA period (early take-profit)"),
        "stop_cap_pct": Param(2.0, 0.5, 5.0, 0.1, "Maximum stop distance (%)"),
        "max_hold_days": Param(5, 2, 15, 1, "Close after (days)"),
        "min_target_pct": Param(2.0, 0.5, 6.0, 0.1, "Skip if target is closer than (%)"),
        "size": Param(1.0, 0.1, 1.0, 0.1, "Position size (fraction of cash)"),
    }

    def prepare(self, bars):
        p = self.p
        opens, highs = [b["open"] for b in bars], [b["high"] for b in bars]
        lows, closes = [b["low"] for b in bars], [b["close"] for b in bars]
        n = len(bars)
        self.ema = ema(closes, p["ema_period"])
        self.warmup = p["support_lookback"] + PIVOT + 1
        pivots = [j for j in range(PIVOT, n - PIVOT)
                  if lows[j] <= min(lows[j - PIVOT:j]) and lows[j] <= min(lows[j + 1:j + 1 + PIVOT])]
        pivot_low = [lows[j] for j in pivots]
        zone, signals = p["support_zone_pct"] / 100, {}
        for l in range(1, n):
            if not (closes[l] < opens[l] and closes[l] < closes[l - 1]):
                continue  # candle L is a loss day
            first = bisect_left(pivots, l - p["support_lookback"])
            known = bisect_right(pivots, l - 1 - PIVOT)  # a swing low needs its right-hand candles to have closed before L
            level = self._support(pivots[first:known], pivot_low[first:known], closes, l, zone)
            if level is None:
                continue
            found = self._setup(l, level, opens, highs, lows, closes)
            if found is not None:
                signals.setdefault(found[0], found[1:])
        self.signals = signals
        self.entries = sorted(signals)

    def _support(self, indexes, values, closes, l, zone):
        """Lower edge of the highest support zone that L closes below (and that held until L), or None."""
        p = self.p
        if len(values) < p["support_touches"]:
            return None
        for anchor in sorted(set(values), reverse=True):
            touches = [(i, v) for i, v in zip(indexes, values) if abs(v - anchor) <= anchor * zone]
            if len(touches) < p["support_touches"]:
                continue
            edge = min(v for _, v in touches)
            if closes[l - 1] >= edge and closes[l] < edge * (1 - p["break_pct"] / 100):
                held = min(closes[touches[0][0]:l])  # the support was not already lost before L
                if held >= edge * (1 - zone):
                    return edge
        return None

    def _setup(self, l, edge, opens, highs, lows, closes):
        """(entry index, L's close, stop, entry price) for the first valid red-then-green after L, or None."""
        p, n = self.p, len(closes)
        for g in range(l + 2, min(l + p["setup_window"], n - 1) + 1):
            r = g - 1
            if closes[r] >= edge or closes[g] >= edge:
                return None  # price is back at the support: the break thesis is gone
            reversal = (closes[r] < opens[r] and closes[r] < lows[r - 1] and closes[g] > opens[g]
                        and closes[g] >= lows[r] + p["green_close_frac"] * (highs[r] - lows[r]))
            if not reversal:
                continue
            entry = closes[g]
            if closes[l] < entry * (1 + p["min_target_pct"] / 100):
                return None  # too little room back to L's close
            stop = max(lows[r], entry * (1 - p["stop_cap_pct"] / 100))
            return (g, closes[l], stop, entry) if stop < entry else None
        return None

    def _target(self, i, l_close, entry):
        level = self.ema[i]
        return min(l_close, level) if level is not None and level > entry else l_close

    def on_bar(self, ctx):
        i = ctx.index
        if ctx.position == 0:
            setup = self.signals.get(i)
            if setup is None:
                ctx.clear_exit()
                return
            l_close, stop, entry = setup
            ctx.buy(self.p["size"], at_close=True)  # entry at the green candle's close
            ctx.set_exit(stop=stop, target=self._target(i, l_close, entry))
            return
        k = bisect_right(self.entries, i) - 1
        if k < 0:
            return
        g = self.entries[k]
        l_close, stop, entry = self.signals[g]
        if i - g >= self.p["max_hold_days"]:
            ctx.close(at_close=True)  # nothing was hit: the thesis is over at the end of this day
            ctx.clear_exit()
            return
        ctx.set_exit(stop=stop, target=self._target(i, l_close, ctx.entry_price or entry))
