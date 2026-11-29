"""Runs strategy plugins against the paper broker, one evaluation per closed candle.

A run owns an allocation of paper cash. It trades through the same ``BrokerAPI`` as a person would,
so its fills appear in the order history. Runs can be stopped, resumed, hot-swapped to another strategy
(keeping their position) and killed together. Run state is stored as one document so it survives restarts.
"""
from __future__ import annotations

import re
import uuid
from decimal import ROUND_DOWN, Decimal

from backend.app.backtesting.engine import OrderContext
from backend.app.sdk.strategy_loader import StrategyRegistry

MAX_RUNS = 10
MAX_LOG = 25
QUANTUM = Decimal("0.00000001")


class StrategyRunner:
    def __init__(self, store, broker, feed, registry: StrategyRegistry, history=300, risk=None):
        self.store, self.broker, self.feed, self.registry, self.history = store, broker, feed, registry, history
        self.risk = risk
        doc = store.get_document("strategy_runs", "paper") or {"version": 0, "runs": []}
        self.version, self.runs = doc["version"], doc["runs"]

    # ---- persistence ----
    def _save(self):
        doc = {"_id": "paper", "version": self.version + 1, "runs": self.runs}
        if not self.store.compare_and_swap("strategy_runs", doc, self.version):
            raise ValueError("Another server changed these runs. Restart this server to reconnect.")
        self.version += 1

    def _find(self, run_id):
        for run in self.runs:
            if run["id"] == run_id:
                return run
        raise ValueError("Unknown run")

    def _note(self, run, text):
        run["log"] = ([{"time": self.feed.clock, "text": text}] + run["log"])[:MAX_LOG]

    def reconcile(self):
        """At startup, stop any run that claims more shares than the account actually holds."""
        held = {}
        for symbol, position in self.broker.portfolio.positions.items():
            held[symbol] = float(position.quantity.to_decimal()) if not position.is_closed() else 0.0
        claimed = {}
        for run in self.runs:
            claimed[run["symbol"]] = claimed.get(run["symbol"], 0.0) + run["position"]
        changed = False
        for run in self.runs:
            if claimed[run["symbol"]] > held.get(run["symbol"], 0.0) + 1e-6 and run["status"] == "running":
                run["status"] = "stopped"
                self._note(run, "Stopped at startup: the account holds fewer shares than the runs expect. Review the position.")
                changed = True
        if changed:
            self._save()

    # ---- commands ----
    @staticmethod
    def _number(data, key, default, low, high):
        value = data.get(key, default)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
            raise ValueError(f"{key} must be a number between {low:g} and {high:g}")
        return float(value)

    def start(self, data):
        if len(self.runs) >= MAX_RUNS:
            raise ValueError(f"At most {MAX_RUNS} runs. Remove a stopped run first.")
        symbol, interval = data.get("symbol"), data.get("interval")
        if symbol not in self.feed.securities or interval not in self.feed.intervals:
            raise ValueError("Unknown symbol or candle interval")
        share = (self.risk.limits.get("portfolio_share_pct") if self.risk is not None else None) or 100
        default = float(self.broker.balance.to_decimal()) * share / 100  # the run sees this share of the account
        allocation = self._number(data, "allocation", round(default, 2), 100, 1_000_000_000)
        params = data.get("params", {})
        if not isinstance(params, dict):
            raise ValueError("params must be an object")
        strategy = self.registry.create(data.get("strategy"), params)  # validates the id and parameters
        if Decimal(str(allocation)) > self.broker.balance.to_decimal():
            raise ValueError("Allocation is more than the paper account's cash")
        run = {"id": uuid.uuid4().hex[:8], "strategy": data["strategy"], "params": strategy.p, "symbol": symbol,
               "interval": interval, "allocation": allocation, "cash": allocation, "position": 0.0, "cost": 0.0,
               "realized": 0.0, "status": "running", "last_eval": None, "log": []}
        self._note(run, "Started. It first checks the market when the next candle closes.")
        self.runs.append(run)
        self._save()
        return self.view(run)

    def stop(self, run_id):
        run = self._find(run_id)
        run["status"] = "stopped"
        self._note(run, "Stopped. Any position stays open.")
        self._save()
        return self.view(run)

    def resume(self, run_id):
        run = self._find(run_id)
        run["status"] = "running"
        self._note(run, "Resumed.")
        self._save()
        return self.view(run)

    def remove(self, run_id):
        run = self._find(run_id)
        if run["position"] > 0:
            raise ValueError("Close this run's position before removing it (stop and sell, or use the kill switch)")
        self.runs.remove(run)
        self._save()
        return {"removed": run_id}

    def swap(self, run_id, data):
        """Hot-swap the strategy logic. Symbol, allocation, cash and position carry over."""
        run = self._find(run_id)
        strategy = self.registry.create(data.get("strategy"), data.get("params", {}))
        run["strategy"], run["params"] = data["strategy"], strategy.p
        self._note(run, f"Swapped to {strategy.name}.")
        self._save()
        return self.view(run)

    def kill(self, close_positions=False):
        """Kill switch: stop every run and optionally sell what they hold at the current quote."""
        for run in self.runs:
            run["status"] = "stopped"
            self._note(run, "Kill switch pressed.")
            if close_positions and run["position"] > 0:
                try:
                    self._sell(run, 1.0, f"kill-{self.feed.tick}")
                except ValueError as exc:
                    self._note(run, f"Could not close: {exc}")
        self._save()
        return self.describe()

    # ---- evaluation ----
    def _watch_exits(self, run) -> bool:
        """Sell everything when the live price reaches the stop or the take-profit the strategy asked for."""
        exits = run.get("exits")
        if not exits or run["position"] <= 0:
            return False
        try:
            price = float(self.feed.get_live_quote(run["symbol"]).bid.amount())
        except Exception:
            return False
        hit = "stop" if exits.get("stop") is not None and price <= exits["stop"] else               "take-profit" if exits.get("target") is not None and price >= exits["target"] else None
        if hit is None:
            return False
        try:
            self._sell(run, 1.0, f"run{run['id']}-{hit}-{self.feed.clock}")
            self._note(run, f"Sold at the {hit} level.")
        except ValueError as exc:
            self._note(run, f"Sell at the {hit} not placed: {exc}")
        run["exits"] = None
        return True

    def on_tick(self):
        """Called after the simulation advances. Evaluates runs whose candle just closed."""
        tick = getattr(self.feed, "completed_tick", self.feed.tick)  # the newest candle that has finished
        changed = False
        for run in self.runs:
            if run["status"] == "running" and self._watch_exits(run):
                changed = True
            step = self.feed.intervals[run["interval"]]
            if run["status"] != "running" or (tick + 1) % step != 0 or run["last_eval"] == tick:
                continue
            run["last_eval"] = tick
            changed = True
            try:
                self._evaluate(run, tick)
            except Exception as exc:  # a faulty strategy stops its own run, not the whole simulation
                run["status"] = "stopped"
                self._note(run, f"Stopped after an error: {type(exc).__name__}: {exc}")
        if changed:
            self._save()

    def _evaluate(self, run, tick):
        strategy = self.registry.create(run["strategy"], run["params"])
        bars = getattr(self.feed, "closed_history", self.feed.history)(run["symbol"], run["interval"], self.history)
        if len(bars) <= strategy.warmup + 1:
            return
        strategy.prepare(bars)
        quote = self.feed.get_live_quote(run["symbol"])
        ctx = OrderContext(bars)
        ctx.index, ctx.bar = len(bars) - 1, bars[-1]
        ctx.cash, ctx.position = run["cash"], run["position"]
        ctx.entry_price = run["cost"] / run["position"] if run["position"] else None
        ctx.equity = run["cash"] + run["position"] * float(quote.last.amount())
        strategy.on_bar(ctx)
        for number, (side, fraction, _at_close) in enumerate(ctx.orders):  # the candle just closed: both kinds fill now
            key = f"run{run['id']}-{tick}-{number}"
            try:
                (self._buy if side == "buy" else self._sell)(run, fraction, key)
            except ValueError as exc:
                self._note(run, f"{side.capitalize()} not placed: {exc}")
        run["exits"] = ctx.exits if run["position"] > 0 else None  # a stop and target the strategy set are watched every tick

    def _trade(self, run, side, quantity, key):
        """Place and execute one paper market order. Returns the fill price."""
        if self.risk is not None:
            quote = self.feed.get_live_quote(run["symbol"])
            held = self.broker.portfolio.positions.get(run["symbol"])
            self.risk.check(run["symbol"], side, quantity, float((quote.ask if side == "buy" else quote.bid).amount()),
                            held.quantity.to_decimal() if held else 0, self.feed.tick, self.feed.clock)
        order = self.broker.place_order(run["symbol"], side, str(quantity), request_id=key)
        try:
            order = self.broker.execute_order(order.order_id)
        except ValueError:
            self.broker.cancel_order(order.order_id)
            raise
        return float(order.filled_price.to_decimal())

    def _buy(self, run, fraction, key):
        ask = float(self.feed.get_live_quote(run["symbol"]).ask.amount())
        notional = min(run["cash"] * fraction, float(self.broker.balance.to_decimal()))
        quantity = (Decimal(str(notional)) / Decimal(str(ask))).quantize(QUANTUM, ROUND_DOWN)
        if quantity < QUANTUM or float(quantity) * ask < 1:
            raise ValueError("order too small")
        price = self._trade(run, "buy", quantity, key)
        spent = float(quantity) * price
        run["cash"] -= spent
        run["position"] += float(quantity)
        run["cost"] += spent
        self._note(run, f"Bought {quantity} at {price:.2f}.")

    def _sell(self, run, fraction, key):
        account = self.broker.portfolio.positions.get(run["symbol"])
        owned = account.quantity.to_decimal() if account and not account.is_closed() else Decimal(0)
        if owned < Decimal(str(run["position"])):  # shares were sold outside this run, for example by a stop-loss
            self._note(run, "Position was closed outside this run. Resynced.")
            average = run["cost"] / run["position"] if run["position"] else 0.0
            run["position"] = float(owned)
            run["cost"] = average * run["position"]
        held = Decimal(str(run["position"]))
        quantity = (held * Decimal(str(fraction))).quantize(QUANTUM, ROUND_DOWN)
        if quantity < QUANTUM:
            raise ValueError("nothing to sell")
        price = self._trade(run, "sell", quantity, key)
        average = run["cost"] / run["position"]
        proceeds, basis = float(quantity) * price, float(quantity) * average
        run["cash"] += proceeds
        run["cost"] -= basis
        run["position"] = max(0.0, run["position"] - float(quantity))
        if run["position"] < 1e-8:
            run["position"], run["cost"] = 0.0, 0.0
        run["realized"] += proceeds - basis
        self._note(run, f"Sold {quantity} at {price:.2f}.")

    # ---- reporting ----
    def view(self, run):
        price = float(self.feed.get_live_quote(run["symbol"]).last.amount())
        value = run["position"] * price
        equity = run["cash"] + value
        return {**run, "price": price, "equity": equity, "pnl": equity - run["allocation"],
                "unrealized": value - run["cost"], "strategy_name": self._name(run["strategy"])}

    def _name(self, strategy_id):
        cls = self.registry.strategies.get(strategy_id)
        return cls.name if cls else f"{strategy_id} (missing)"

    def describe(self):
        return {"runs": [self.view(run) for run in self.runs]}
