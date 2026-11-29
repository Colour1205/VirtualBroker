"""Mean reversion: buy oversold dips, sell once the RSI recovers."""
from backend.app.sdk.base_strategy import BaseStrategy, Param
from backend.app.sdk.indicators import rsi


class RsiReversion(BaseStrategy):
    name = "RSI mean reversion"
    description = "Buys when the RSI falls below the oversold level and sells when it rises above the exit level."
    params = {
        "period": Param(14, 2, 50, 1, "RSI period"),
        "oversold": Param(30, 5, 50, 1, "Buy below"),
        "exit": Param(55, 40, 95, 1, "Sell above"),
    }

    def prepare(self, bars):
        self.rsi = rsi([b["close"] for b in bars], self.p["period"])
        self.warmup = self.p["period"] + 1

    def on_bar(self, ctx):
        value = self.rsi[ctx.index]
        if ctx.position == 0 and value < self.p["oversold"]:
            ctx.buy()
        elif ctx.position > 0 and value > self.p["exit"]:
            ctx.close()
