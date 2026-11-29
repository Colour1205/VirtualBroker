"""Event-driven, long-only backtester for ``BaseStrategy`` plugins.

Orders requested on a bar fill at the next bar's open, adjusted for slippage and commission, so a
strategy cannot trade at a price it has already seen. Orders requested on the final bar never fill.
"""
from __future__ import annotations

from math import sqrt

from backend.app.sdk.base_strategy import BaseStrategy

EPSILON = 1e-12


class OrderContext:
    def __init__(self, bars):
        self.bars = bars
        self.index = 0
        self.bar = bars[0]
        self.cash = 0.0
        self.position = 0.0
        self.entry_price = None
        self.equity = 0.0
        self.orders: list[tuple[str, float, bool]] = []  # (side, fraction, fill at this candle's close instead of the next open)
        self.exits: dict | None = None  # {"stop": price or None, "target": price or None}, kept while a position is open

    def buy(self, fraction=1.0, at_close=False):
        self.orders.append(("buy", self._fraction(fraction), self._flag(at_close)))

    def sell(self, fraction=1.0, at_close=False):
        self.orders.append(("sell", self._fraction(fraction), self._flag(at_close)))

    def close(self, at_close=False):
        self.orders.append(("sell", 1.0, self._flag(at_close)))

    def set_exit(self, stop=None, target=None):
        """Protect the position with a stop and/or a take-profit price. They replace any earlier exits, stay until the
        position is closed, and are checked from the next candle on (a stop wins when both are touched in one candle)."""
        for name, price in (("stop", stop), ("target", target)):
            if price is not None and (isinstance(price, bool) or not isinstance(price, (int, float)) or not price > 0):
                raise ValueError(f"The {name} must be a price above zero")
        self.exits = {"stop": stop, "target": target} if stop is not None or target is not None else None

    def clear_exit(self):
        self.exits = None

    @staticmethod
    def _flag(value):
        if not isinstance(value, bool):
            raise ValueError("at_close must be True or False")
        return value

    @staticmethod
    def _fraction(value):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 < value <= 1:
            raise ValueError("Order fraction must be greater than 0 and at most 1")
        return float(value)


def run_backtest(strategy: BaseStrategy, bars: list[dict], *, capital=10_000.0, commission_bps=1.0,
                 slippage_bps=1.0, interval_minutes=1, eval_from: int = 0) -> dict:
    """``eval_from`` marks where scoring starts: earlier bars only warm the indicators up."""
    if not 0 <= eval_from <= len(bars) - 2:
        raise ValueError("Backtests need at least two bars")
    if not capital > 0:
        raise ValueError("Starting capital must be positive")
    fee, slip = commission_bps / 10_000, slippage_bps / 10_000
    strategy.prepare(bars)
    ctx = OrderContext(bars)
    ctx.index, ctx.bar = eval_from, bars[eval_from]
    ctx.cash = ctx.equity = float(capital)
    equity_curve, markers, trades = [], [], []
    trade = None  # the open round trip, from flat back to flat

    def fill(side, fraction, bar, raw_price, slipped=True):
        """Execute at ``raw_price`` (the candle's open, close, or an exit level), after slippage unless ``slipped`` is off."""
        nonlocal trade
        if side == "buy":
            price = raw_price * (1 + slip)
            quantity = ctx.cash * fraction / (price * (1 + fee))
            if quantity <= EPSILON:
                return
            cost = quantity * price
            commission = cost * fee
            ctx.cash -= cost + commission
            held = ctx.position + quantity
            ctx.entry_price = ((ctx.entry_price or 0) * ctx.position + price * quantity) / held
            ctx.position = held
            if trade is None:
                trade = {"entry_time": bar["time"], "bought": 0.0, "cost": 0.0,
                         "sold": 0.0, "proceeds": 0.0, "fees": 0.0}
            trade["bought"] += quantity
            trade["cost"] += cost
            trade["fees"] += commission
        else:
            quantity = ctx.position * fraction
            if quantity <= EPSILON:
                return
            price = raw_price * (1 - slip) if slipped else raw_price
            proceeds = quantity * price
            commission = proceeds * fee
            ctx.cash += proceeds - commission
            ctx.position -= quantity
            trade["sold"] += quantity
            trade["proceeds"] += proceeds
            trade["fees"] += commission
            if ctx.position <= EPSILON:
                ctx.position, ctx.entry_price, ctx.exits = 0.0, None, None
                trades.append(_finish(trade, bar["time"], False))
                trade = None
        markers.append({"time": bar["time"], "side": side, "price": price, "quantity": quantity})

    def trigger_exits(bar):
        """A held position meets its stop or target inside this candle. Gaps fill at the open, which is worse for a stop."""
        stop, target = ctx.exits["stop"], ctx.exits["target"]
        if stop is not None and bar["open"] <= stop:
            fill("sell", 1.0, bar, bar["open"])
        elif target is not None and bar["open"] >= target:
            fill("sell", 1.0, bar, bar["open"], slipped=False)
        elif stop is not None and bar["low"] <= stop:  # both touched in one candle: the stop is assumed to come first
            fill("sell", 1.0, bar, stop)
        elif target is not None and bar["high"] >= target:
            fill("sell", 1.0, bar, target, slipped=False)

    for i in range(eval_from, len(bars)):
        bar = bars[i]
        for side, fraction, _now in ctx.orders:  # requested on the previous candle: fills at this open
            fill(side, fraction, bar, bar["open"])
        ctx.orders = []
        if ctx.position > EPSILON and ctx.exits:
            trigger_exits(bar)
        ctx.index, ctx.bar = i, bar
        ctx.equity = ctx.cash + ctx.position * bar["close"]
        if strategy.warmup <= i < len(bars) - 1:
            strategy.on_bar(ctx)
            now = [order for order in ctx.orders if order[2]]
            ctx.orders = [order for order in ctx.orders if not order[2]]
            for side, fraction, _now in now:  # asked to fill at this candle's close
                fill(side, fraction, bar, bar["close"])
            ctx.equity = ctx.cash + ctx.position * bar["close"]
        equity_curve.append({"time": bar["time"], "equity": ctx.equity})

    if trade is not None:  # mark the open position to the final close, with no exit fee
        last = bars[-1]
        trade["sold"] += ctx.position
        trade["proceeds"] += ctx.position * last["close"]
        trades.append(_finish(trade, last["time"], True))
    return {"metrics": _metrics(bars[eval_from:], equity_curve, trades, capital, interval_minutes),
            "equity": equity_curve, "trades": trades, "markers": markers}


def _finish(trade, exit_time, is_open):
    pnl = trade["proceeds"] - trade["cost"] - trade["fees"]
    return {"entry_time": trade["entry_time"], "exit_time": exit_time, "quantity": trade["bought"],
            "entry_price": trade["cost"] / trade["bought"],
            "exit_price": trade["proceeds"] / trade["sold"] if trade["sold"] else None,
            "pnl": pnl, "return": pnl / trade["cost"] if trade["cost"] else 0.0, "open": is_open}


def _metrics(bars, curve, trades, capital, interval_minutes):
    values = [point["equity"] for point in curve]
    final = values[-1]
    peak, drawdown = values[0], 0.0
    for value in values:
        peak = max(peak, value)
        drawdown = min(drawdown, value / peak - 1)
    returns = [b / a - 1 for a, b in zip(values, values[1:]) if a > 0]
    mean = sum(returns) / len(returns) if returns else 0.0
    deviation = sqrt(sum((r - mean) ** 2 for r in returns) / len(returns)) if returns else 0.0
    per_year = 365 * 1440 / interval_minutes  # the simulated market trades around the clock
    wins = [t["pnl"] for t in trades if t["pnl"] > 0]
    losses = [t["pnl"] for t in trades if t["pnl"] < 0]
    return {"start_capital": capital, "final_equity": final, "total_return": final / capital - 1,
            "buy_hold_return": bars[-1]["close"] / bars[0]["open"] - 1, "max_drawdown": drawdown,
            "sharpe": mean / deviation * sqrt(per_year) if deviation else 0.0,
            "trades": len(trades), "win_rate": len(wins) / len(trades) if trades else 0.0,
            "profit_factor": sum(wins) / -sum(losses) if losses else None,  # None: no losing trades
            "avg_trade": sum(t["pnl"] for t in trades) / len(trades) if trades else 0.0,
            "best_trade": max((t["pnl"] for t in trades), default=0.0),
            "worst_trade": min((t["pnl"] for t in trades), default=0.0)}
