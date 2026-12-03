"""One trading session: a market feed, a broker, optional risk limits, take-profit and stop-loss levels, and strategy
runs. It depends only on the interfaces in this package, so the same code runs against the simulated market, real
market data with simulated orders, or real orders. ``app_factory.build_trading_session`` supplies the parts."""
from __future__ import annotations

import re
import sys
import time
import uuid
from decimal import Decimal
from threading import RLock

from backend.app.backtesting.engine import run_backtest
from backend.app.use_cases.account_valuation import AccountValuation
from backend.app.use_cases.market_feed_interface import MarketFeedInterface
from backend.app.use_cases.performance_source_interface import PerformanceSourceInterface
from backend.app.use_cases.position_exits import PositionExits
from backend.app.use_cases.pre_trade_risk import PreTradeRisk, RiskRejected
from backend.app.use_cases.stepped_clock_interface import SteppedClockInterface
from backend.app.use_cases.strategy_registry_interface import StrategyRegistryInterface
from backend.app.use_cases.trading_broker_interface import TradingBrokerInterface

SAMPLE_SECONDS = 60


class TradingSession:
    def __init__(self, *, mode: str, feed: MarketFeedInterface, broker: TradingBrokerInterface,
                 registry: StrategyRegistryInterface, risk: PreTradeRisk, exits: PositionExits, runner,
                 performance_source: PerformanceSourceInterface, valuation: AccountValuation,
                 lab=None, stepper: SteppedClockInterface | None = None, gateway=None, options=None):
        self.mode, self.feed, self.broker, self.registry = mode, feed, broker, registry
        self.risk, self.exits, self.runner = risk, exits, runner
        self.performance_source, self.valuation = performance_source, valuation
        self.stepper, self.gateway, self.lab = stepper, gateway, lab
        self.options = options  # an OptionsProviderInterface, or None where option chains are not available
        self.option_book = None  # the option account (simulated), set by the session builder
        self.lock = RLock()
        self.threads: list = []
        self.closers: list = []  # called after the threads stop, to release files and connections
        self._last_sample, self._reported = 0.0, None

    @property
    def live(self) -> bool:
        """True when the market moves by itself, so time cannot be stepped by hand."""
        return self.feed.realtime

    def equity(self) -> float:
        return self.valuation.equity()

    # ---- what the browser shows ----
    def snapshot(self, symbol, interval, period="1D", chart_time=None, with_bars=True):
        if symbol not in self.feed.securities or interval not in self.feed.intervals:
            raise ValueError("Unknown symbol or chart interval")
        positions = []
        for symbol_id, position in self.broker.portfolio.positions.items():
            if position.is_closed() and self.mode == "live":
                continue
            price = self.feed.get_live_quote(symbol_id).last
            positions.append({"symbol": symbol_id, "quantity": str(position.quantity.to_decimal()),
                              "average": float(position.get_average_price().to_decimal()) if not position.is_closed() else None,
                              "value": position.market_value(price).amount(),
                              "unrealized": float(position.unrealized_pnl(price).to_decimal()),
                              "realized": position.realized_pnl.amount()})
        orders = []
        for order in self.broker.get_order_history():
            row = order.to_document()
            legacy_tick = self.performance_source.legacy_execution_tick(order.order_id)
            row["execution_time"] = None
            if order.execution_quote_time is not None:
                row["execution_time"] = order.execution_quote_time.get() // 1_000_000_000
            elif legacy_tick is not None:
                row["execution_time"] = self.feed.start_time + legacy_tick * 60
            orders.append(row)
        end = None
        if chart_time is not None:
            if self.live:
                raise ValueError("Viewing a past execution is only available in the stepped simulation")
            stamp = int(chart_time)
            if not self.feed.start_time <= stamp <= self.feed.clock:
                raise ValueError("Execution time is outside this simulation")
            end = (stamp - self.feed.start_time) // 60 + 12 * self.feed.intervals[interval]
        cash = str(self.broker.balance.to_decimal())
        return {"mode": self.mode, "symbol": symbol, "interval": interval,
                "bars": self.feed.chart(symbol, interval, end) if with_bars else [],
                "watchlist": self.feed.watchlist(symbol), "quote": self.feed.instrument_quote(symbol),
                "clock": self.feed.clock, "cash": cash, "exits": self.exits.exits, "positions": positions,
                "orders": orders, "performance": self.performance_source.performance(period, orders, cash, self.equity())}

    # ---- strategies ----
    def backtest(self, data):
        """Run a strategy plugin over market history. Does not touch the account."""
        def number(key, default, low, high):
            value = data.get(key, default)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
                raise ValueError(f"{key} must be a number between {low:g} and {high:g}")
            return value
        symbol, interval = data.get("symbol"), data.get("interval")
        if symbol not in self.feed.securities or interval not in self.feed.intervals:
            raise ValueError("Unknown symbol or chart interval")
        count = int(number("bars", 1500, 50, 3000))
        capital = number("capital", 10000, 100, 1_000_000_000)
        commission = number("commission_bps", 1, 0, 100)
        slippage = number("slippage_bps", 1, 0, 100)
        params = data.get("params", {})
        if not isinstance(params, dict):
            raise ValueError("params must be an object")
        strategy = self.registry.create(data.get("strategy"), params)
        bars = self.feed.closed_history(symbol, interval, count)
        try:
            result = run_backtest(strategy, bars, capital=capital, commission_bps=commission,
                                  slippage_bps=slippage, interval_minutes=self.feed.intervals[interval])
        except Exception as exc:  # strategy code is user-written; report its failure instead of crashing
            raise ValueError(f"Strategy error: {type(exc).__name__}: {exc}") from exc
        return {"strategy": data["strategy"], "symbol": symbol, "interval": interval, "params": strategy.p,
                "bars": bars, **result}

    # ---- orders ----
    @staticmethod
    def amount(value):
        if not isinstance(value, (str, int, float)) or isinstance(value, bool):
            raise ValueError("Enter a numeric amount")
        number = Decimal(str(value))
        if not number.is_finite() or not Decimal("0.00000001") <= number <= Decimal("1000000000"):
            raise ValueError("Amount is outside the trading range")
        if number.as_tuple().exponent < -8:
            raise ValueError("Use at most eight decimal places")
        return str(number)

    def submit(self, data):
        symbol = data.get("symbol")
        if not isinstance(symbol, str) or symbol not in self.feed.securities:
            raise ValueError("Choose a symbol from the watchlist")
        key = data.get("request_id")
        if not isinstance(key, str) or not re.fullmatch(r"[a-zA-Z0-9-]{1,80}", key):
            raise ValueError("Supply a request_id to submit an order")
        label = "Live order" if self.mode == "live" else "Paper order"
        kwargs = {k: self.amount(data[k]) for k in ("limit_price", "stop_price") if data.get(k) is not None}
        order = self.broker.place_order(symbol, data.get("side"), self.amount(data.get("quantity")),
                                        order_type=data.get("type", "market"), request_id=key, **kwargs)
        if order.order_status.is_final():
            return {"order": order.to_document()}
        try:
            self.guard(order)
        except RiskRejected as exc:
            self.broker.cancel_order(order.order_id)
            raise ValueError(f"{exc}. {label} cancelled.") from exc
        try:
            order = self.broker.execute_order(order.order_id)
        except ValueError as exc:
            if self.mode != "live":  # a live broker already recorded how the exchange ended the order
                self.broker.cancel_order(order.order_id)
            raise ValueError(f"{exc}. {label} cancelled." if self.mode != "live" else str(exc)) from exc
        return {"order": order.to_document()}

    def held(self, symbol):
        position = self.broker.portfolio.positions.get(symbol)
        return position.quantity.to_decimal() if position and not position.is_closed() else Decimal(0)

    def close_position(self, symbol):
        """Sell everything held in a symbol at the market and drop its take-profit and stop-loss levels."""
        quantity = self.held(symbol)
        if quantity <= 0:
            raise ValueError(f"No open {symbol} position to close")
        result = self.submit({"symbol": symbol, "side": "sell", "quantity": format(quantity, "f"),
                              "request_id": f"close-{symbol}-{self.feed.tick}-{uuid.uuid4().hex[:8]}"})
        self.exits.clear(symbol)
        return result

    def set_exits(self, symbol, data):
        if symbol not in self.feed.securities or self.held(symbol) <= 0:
            raise ValueError(f"No open {symbol} position")
        last = float(self.feed.get_live_quote(symbol).last.amount())
        return {"exits": self.exits.set(symbol, data.get("tp"), data.get("sl"), last)}

    def check_exits(self):
        """Close any position whose price has reached its take-profit or stop-loss."""
        for symbol in list(self.exits.exits):
            if self.held(symbol) <= 0:
                self.exits.clear(symbol)
            elif self.exits.triggered(symbol, float(self.feed.get_live_quote(symbol).last.amount())):
                try:
                    self.close_position(symbol)
                except ValueError as exc:  # leave the levels in place and try again next time
                    print(f"Could not close {symbol}: {exc}", file=sys.stderr, flush=True)

    def guard(self, order):
        """Run the optional risk checks against an order that is about to execute."""
        quote = self.feed.get_live_quote(order.symbol)
        side = order.order_side.value
        reference = order.limit_price or order.stop_price or (quote.ask if side == "buy" else quote.bid)
        held = self.broker.portfolio.positions.get(order.symbol)
        self.risk.check(order.symbol, side, order.quantity.to_decimal(), float(reference.amount()),
                        held.quantity.to_decimal() if held else 0, self.feed.tick, self.feed.clock)

    # ---- time ----
    def advance(self):
        """Step the simulated clock one minute. Only a stepped simulation can be advanced by hand."""
        if self.stepper is None:
            raise ValueError("This market runs in real time and cannot be stepped")
        tick = self.stepper.advance()
        self.work()
        return {"tick": tick}

    def work(self):
        """What happens whenever the market moves: open orders are re-checked, then exits and strategies run."""
        for order in reversed(self.broker.get_order_history()):
            if not order.order_status.is_final():
                try:
                    self.broker.execute_order(order.order_id)
                except ValueError:
                    if self.mode != "live":
                        self.broker.cancel_order(order.order_id)
        self.check_exits()
        self.runner.on_tick()

    def pulse(self):
        """Called several times a second by the background clock."""
        if self.option_book is not None:  # outside the lock: it may wait on the market for a quote
            try:
                self.option_book.work()
            except (ValueError, ConnectionError) as exc:
                self._report(exc)
        with self.lock:
            if self.stepper is not None:
                return self.advance()
            if time.time() - self._last_sample >= SAMPLE_SECONDS:
                self._last_sample = time.time()
                try:
                    self.performance_source.sample(self.feed.clock, self.equity())
                except (ValueError, ConnectionError) as exc:
                    self._report(exc)
            try:
                self.work()
            except (ValueError, ConnectionError) as exc:  # one failed step must not stop the next pulse
                self._report(exc)

    def _report(self, exc):
        if repr(exc) != self._reported:  # say it once, not every quarter second
            self._reported = repr(exc)
            print(f"{self.mode}: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)

    def close(self):
        for thread in self.threads:
            thread.stop_event.set()
        for thread in self.threads:
            thread.join(timeout=3)
        for release in self.closers:
            release()
        if self.gateway is not None:
            self.gateway.stop()
