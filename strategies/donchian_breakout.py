"""Breakout: buy a new N-bar high, exit on a new shorter-term low."""
from backend.app.sdk.base_strategy import BaseStrategy, Param
from backend.app.sdk.indicators import highest, lowest


class DonchianBreakout(BaseStrategy):
    name = "Donchian breakout"
    description = "Buys when price closes above the highest high of the entry window and exits below the exit window's low."
    params = {
        "entry": Param(40, 5, 200, 1, "Entry window"),
        "exit": Param(15, 3, 100, 1, "Exit window"),
    }

    def prepare(self, bars):
        self.high = highest([b["high"] for b in bars], self.p["entry"])
        self.low = lowest([b["low"] for b in bars], self.p["exit"])
        self.warmup = max(self.p["entry"], self.p["exit"]) + 1

    def on_bar(self, ctx):
        i = ctx.index
        # Compare with the previous bar's channel so the current bar cannot break its own level.
        if ctx.position == 0 and ctx.bar["close"] > self.high[i - 1]:
            ctx.buy()
        elif ctx.position > 0 and ctx.bar["close"] < self.low[i - 1]:
            ctx.close()
