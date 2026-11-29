"""Mean reversion: buy a close below the lower Bollinger band, sell at the middle band."""
from backend.app.sdk.base_strategy import BaseStrategy, Param
from backend.app.sdk.indicators import bollinger


class BollingerReversion(BaseStrategy):
    name = "Bollinger band reversion"
    description = "Buys a close below the lower band and sells when price returns to the middle band."
    params = {
        "period": Param(20, 5, 100, 1, "Band period"),
        "deviations": Param(2.0, 0.5, 4.0, 0.1, "Std. deviations"),
    }

    def prepare(self, bars):
        self.mid, _, self.lower = bollinger([b["close"] for b in bars], self.p["period"], self.p["deviations"])
        self.warmup = self.p["period"]

    def on_bar(self, ctx):
        close = ctx.bar["close"]
        if ctx.position == 0 and close < self.lower[ctx.index]:
            ctx.buy()
        elif ctx.position > 0 and close >= self.mid[ctx.index]:
            ctx.close()
