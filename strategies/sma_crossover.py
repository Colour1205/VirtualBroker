"""Trend following: buy when the fast average crosses above the slow one, sell when it crosses back."""
from backend.app.sdk.base_strategy import BaseStrategy, Param
from backend.app.sdk.indicators import sma


class SmaCrossover(BaseStrategy):
    name = "SMA crossover"
    description = "Buys when the fast moving average crosses above the slow one and exits on the reverse cross."
    params = {
        "fast": Param(10, 2, 100, 1, "Fast period"),
        "slow": Param(30, 5, 300, 1, "Slow period"),
    }

    def prepare(self, bars):
        closes = [b["close"] for b in bars]
        self.fast, self.slow = sma(closes, self.p["fast"]), sma(closes, self.p["slow"])
        self.warmup = max(self.p["fast"], self.p["slow"])

    def on_bar(self, ctx):
        i = ctx.index
        crossed_up = self.fast[i - 1] <= self.slow[i - 1] and self.fast[i] > self.slow[i]
        crossed_down = self.fast[i - 1] >= self.slow[i - 1] and self.fast[i] < self.slow[i]
        if crossed_up and ctx.position == 0:
            ctx.buy()
        elif crossed_down and ctx.position > 0:
            ctx.close()
