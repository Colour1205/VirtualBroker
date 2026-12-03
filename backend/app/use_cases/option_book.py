"""The simulated option account: single options and vertical spreads, filled at the chain's bid and ask.

Cash moves through the paper broker (premium out, premium in, fees, settlement), so equity and the cash balance stay one
number. Positions are kept as the structure that was opened: a single long or short option, or a vertical spread; an order
that is the exact reverse of an open structure closes it. Short options reserve margin (see ``reserve``), and spreads reserve
their maximum loss. Expired positions settle at the underlying's close on the expiry day.
"""
from __future__ import annotations

import re
import time
import uuid
from datetime import datetime, timedelta, timezone
from threading import RLock
from typing import Callable, Optional

from backend.app.use_cases import option_math

MULTIPLIER = 100
FEE_PER_CONTRACT = 0.65  # per leg, like the usual retail broker schedule
QUOTE_EVERY = 15.0  # seconds between looks at working limit orders
SETTLE_AFTER = timedelta(hours=21, minutes=30)  # after the close of the expiry day (UTC)
COLLECTION = "option_book"


def leg_key(symbol: str, expiry: str, right: str, strike: float) -> str:
    return f"{symbol} {expiry} {right}{strike:g}"


class OptionBook:
    def __init__(self, store, broker, provider, now: Callable[[], float] = time.time, lock=None):
        self.store, self.broker, self.provider, self.now = store, broker, provider, now
        self.lock = lock or RLock()  # the session's lock when there is one, so cash moves never race a stock order
        doc = store.get_document(COLLECTION, "book") or {"version": 0, "positions": [], "orders": [], "realized": 0.0, "fees": 0.0}
        self.version = doc["version"]
        self.positions: list[dict] = doc["positions"]
        self.orders: list[dict] = doc["orders"]
        self.realized, self.fees = doc["realized"], doc["fees"]
        self._last_work = 0.0

    # ---- persistence ----
    def _save(self) -> None:
        doc = {"_id": "book", "version": self.version + 1, "positions": self.positions, "orders": self.orders,
               "realized": self.realized, "fees": self.fees}
        if not self.store.compare_and_swap(COLLECTION, doc, self.version):
            raise ValueError("Another server changed the option account. Restart this server to reconnect.")
        self.version += 1

    # ---- parsing ----
    @staticmethod
    def _legs(data: dict) -> tuple[str, str, list[dict]]:
        symbol = str(data.get("symbol", "")).upper()
        expiry = str(data.get("expiry", ""))
        legs = data.get("legs")
        if not re.fullmatch(r"[A-Z.]{1,10}", symbol) or not re.fullmatch(r"\d{8}", expiry):
            raise ValueError("Choose a symbol and an expiry")
        if not isinstance(legs, list) or not 1 <= len(legs) <= 2:
            raise ValueError("An option order has one leg, or two for a vertical spread")
        clean = []
        for leg in legs:
            right, side, strike = str(leg.get("right", "")).upper(), str(leg.get("side", "")).lower(), leg.get("strike")
            if right not in ("C", "P") or side not in ("buy", "sell") or isinstance(strike, bool) or not isinstance(strike, (int, float)) or not strike > 0:
                raise ValueError("Each leg needs a right (C or P), a side (buy or sell) and a strike")
            clean.append({"right": right, "side": side, "strike": float(strike)})
        if len(clean) == 2:
            a, b = clean
            if a["right"] != b["right"] or a["strike"] == b["strike"] or a["side"] == b["side"]:
                raise ValueError("A spread is a vertical: the same right, two strikes, one bought and one sold")
        return symbol, expiry, clean

    @staticmethod
    def _structure(legs: list[dict]) -> dict:
        if len(legs) == 1:
            return {"kind": "single", "right": legs[0]["right"], "long": legs[0]["strike"] if legs[0]["side"] == "buy" else None,
                    "short": legs[0]["strike"] if legs[0]["side"] == "sell" else None}
        longs = next(l["strike"] for l in legs if l["side"] == "buy")
        shorts = next(l["strike"] for l in legs if l["side"] == "sell")
        return {"kind": "vertical", "right": legs[0]["right"], "long": longs, "short": shorts}

    @staticmethod
    def _reverse(structure: dict) -> dict:
        return {**structure, "long": structure["short"], "short": structure["long"]}

    def _find(self, symbol: str, expiry: str, structure: dict) -> Optional[dict]:
        for position in self.positions:
            if position["symbol"] == symbol and position["expiry"] == expiry and position["structure"] == structure:
                return position
        return None

    # ---- prices ----
    def _quotes(self, symbol: str, expiry: str, legs: list[dict]) -> dict[str, dict]:
        wanted = [(symbol, expiry, leg["strike"], leg["right"]) for leg in legs]
        return self.provider.quotes(wanted)

    @staticmethod
    def _price(quote: Optional[dict], side: str) -> Optional[float]:
        """What one share of the option costs to buy (the ask) or fetches when sold (the bid); the last price or the
        model price stands in when the exchange sends no quote, so a delayed feed still works."""
        if not quote:
            return None
        edge = quote.get("ask") if side == "buy" else quote.get("bid")
        if edge and edge > 0:
            return float(edge)
        return quote.get("last") or quote.get("model") or quote.get("close") or None

    def _natural(self, symbol: str, expiry: str, legs: list[dict]) -> float:
        """The net price per share of an order at the quotes: positive is a debit, negative a credit."""
        quotes, net = self._quotes(symbol, expiry, legs), 0.0
        for leg in legs:
            price = self._price(quotes.get(leg_key(symbol, expiry, leg["right"], leg["strike"])), leg["side"])
            if price is None:
                raise ValueError(f"No price for the {leg['strike']:g} {'call' if leg['right'] == 'C' else 'put'}")
            net += price if leg["side"] == "buy" else -price
        return round(net, 4)

    def mark(self, position: dict, quotes: dict[str, dict]) -> Optional[float]:
        """Current value of one share of the structure (what closing it would be worth, at the mid)."""
        total = 0.0
        for strike, sign in ((position["structure"]["long"], 1), (position["structure"]["short"], -1)):
            if strike is None:
                continue
            quote = quotes.get(leg_key(position["symbol"], position["expiry"], position["structure"]["right"], strike))
            if not quote:
                return None
            bid, ask = quote.get("bid"), quote.get("ask")
            value = (bid + ask) / 2 if bid and ask and bid > 0 and ask > 0 else (quote.get("last") or quote.get("model") or quote.get("close"))
            if value is None:
                return None
            total += sign * value
        return total

    # ---- margin ----
    def reserve(self, position: dict, spot: Optional[float]) -> float:
        """Cash set aside for a position's worst case. Long options need none; a vertical reserves its maximum loss; a
        naked short uses the usual 20% of the underlying less the out-of-the-money amount, with a floor of 10%."""
        s, qty = position["structure"], position["qty"]
        if s["kind"] == "vertical":
            width = abs(s["long"] - s["short"])
            return max(width - max(-position["entry"], 0.0), 0.0) * MULTIPLIER * qty if position["entry"] < 0 else 0.0
        if s["short"] is None:
            return 0.0
        strike, premium = s["short"], abs(position["entry"])
        if spot is None:
            return strike * MULTIPLIER * qty * 0.2
        if s["right"] == "C":
            per_share = max(0.2 * spot - max(strike - spot, 0.0) + premium, 0.1 * spot + premium)
        else:
            per_share = max(0.2 * spot - max(spot - strike, 0.0) + premium, 0.1 * strike + premium)
        return per_share * MULTIPLIER * qty

    def _spot(self, symbol: str) -> Optional[float]:
        try:
            return float(self.provider.spot(symbol))
        except Exception:
            return None

    # ---- orders ----
    def place(self, data: dict) -> dict:
        with self.lock:
            return self._place(data)

    def _place(self, data: dict) -> dict:
        request_id = data.get("request_id")
        if not isinstance(request_id, str) or not re.fullmatch(r"[a-zA-Z0-9-]{1,80}", request_id):
            raise ValueError("Supply a request_id to submit an order")
        for order in self.orders:
            if order["request_id"] == request_id:
                return order  # the same request again is the same order
        symbol, expiry, legs = self._legs(data)
        contracts = data.get("quantity")
        if isinstance(contracts, bool) or not isinstance(contracts, int) or not 1 <= contracts <= 10_000:
            raise ValueError("Quantity is a whole number of contracts")
        kind = data.get("type", "market")
        limit = data.get("limit_price")
        if kind not in ("market", "limit") or (kind == "limit" and (isinstance(limit, bool) or not isinstance(limit, (int, float)))):
            raise ValueError("The order type is market, or limit with a net price per share (negative for a credit)")
        order = {"id": uuid.uuid4().hex[:12], "request_id": request_id, "symbol": symbol, "expiry": expiry, "legs": legs,
                 "quantity": contracts, "type": kind, "limit_price": float(limit) if kind == "limit" else None,
                 "status": "working", "created": int(self.now()), "filled": None, "net_price": None, "fees": 0.0, "note": ""}
        self.orders.append(order)
        try:
            self._try_fill(order)
        except ValueError as exc:
            order["status"], order["note"] = "rejected", str(exc)
            self._save()
            raise
        self._save()
        return order

    def _try_fill(self, order: dict) -> bool:
        natural = self._natural(order["symbol"], order["expiry"], order["legs"])
        if order["type"] == "limit" and natural > order["limit_price"] + 1e-9:
            return False  # not marketable yet; it stays working
        structure = self._structure(order["legs"])
        qty, fees = order["quantity"], round(FEE_PER_CONTRACT * len(order["legs"]) * order["quantity"], 2)
        closing = self._find(order["symbol"], order["expiry"], self._reverse(structure))
        if closing is not None and qty > closing["qty"]:
            raise ValueError(f"That closes {closing['qty']} contract{'s' if closing['qty'] != 1 else ''} at most; you asked for {qty}")
        cash = -natural * MULTIPLIER * qty - fees  # change in cash: negative when paying
        if closing is None:
            existing = self._find(order["symbol"], order["expiry"], structure)
            if existing is None:
                opened = {"symbol": order["symbol"], "expiry": order["expiry"], "structure": structure, "qty": qty, "entry": natural}
            else:
                total = existing["qty"] + qty
                opened = {**existing, "qty": total, "entry": (existing["entry"] * existing["qty"] + natural * qty) / total}
            after = [p for p in self.positions if p is not existing] + [opened]
            funds = float(self.broker.balance.to_decimal()) + cash
            if funds < 0:
                raise ValueError(f"Not enough cash: this costs ${-cash:,.2f} and the account has ${float(self.broker.balance.to_decimal()):,.2f}")
            needed = sum(self.reserve(p, self._spot(p["symbol"])) for p in after)
            if funds < needed:
                raise ValueError(f"Not enough cash for the margin: ${needed - funds:,.2f} more is needed")
        self._move_cash(order["id"], cash)
        if closing is not None:
            pnl = -(closing["entry"] + natural) * MULTIPLIER * qty - fees
            self.realized += pnl
            closing["qty"] -= qty
            if closing["qty"] == 0:
                self.positions.remove(closing)
            order["realized"] = round(pnl, 2)
        else:
            existing = self._find(order["symbol"], order["expiry"], structure)
            if existing is None:
                self.positions.append({"id": uuid.uuid4().hex[:12], "symbol": order["symbol"], "expiry": order["expiry"],
                                       "structure": structure, "qty": qty, "entry": natural, "opened": int(self.now())})
            else:
                total = existing["qty"] + qty
                existing["entry"] = (existing["entry"] * existing["qty"] + natural * qty) / total
                existing["qty"] = total
        self.fees += fees
        order.update(status="filled", filled=int(self.now()), net_price=natural, fees=fees)
        return True

    def _move_cash(self, key: str, amount: float) -> None:
        if abs(amount) < 0.005:
            return
        rid = f"option-{key}-{int(self.now())}"
        if amount > 0:
            self.broker.deposit_funds(f"{amount:.2f}", request_id=rid)
        else:
            self.broker.withdraw_funds(f"{-amount:.2f}", request_id=rid)

    def cancel(self, order_id: str) -> dict:
        with self.lock:
            return self._cancel(order_id)

    def _cancel(self, order_id: str) -> dict:
        for order in self.orders:
            if order["id"] == order_id:
                if order["status"] != "working":
                    raise ValueError("Only a working order can be cancelled")
                order["status"] = "cancelled"
                self._save()
                return order
        raise ValueError("Unknown order")

    def close_position(self, position_id: str, request_id: str) -> dict:
        """Close a whole position at the market with the exactly opposite order."""
        for position in self.positions:
            if position["id"] == position_id:
                s = position["structure"]
                legs = [{"right": s["right"], "strike": s["short"], "side": "buy"}] if s["kind"] == "single" and s["short"] else \
                       [{"right": s["right"], "strike": s["long"], "side": "sell"}] if s["kind"] == "single" else \
                       [{"right": s["right"], "strike": s["long"], "side": "sell"}, {"right": s["right"], "strike": s["short"], "side": "buy"}]
                return self.place({"symbol": position["symbol"], "expiry": position["expiry"], "legs": legs, "quantity": position["qty"],
                                   "type": "market", "request_id": request_id})
        raise ValueError("Unknown position")

    # ---- the account ----
    def value(self) -> float:
        """Market value of every open structure, in dollars (what closing them all would be worth at the mid)."""
        total = 0.0
        for position in self.positions:
            quotes = self.provider.quotes(self._contracts_of(position))
            mark = self.mark(position, quotes)
            total += (mark if mark is not None else position["entry"]) * MULTIPLIER * position["qty"]
        return total

    @staticmethod
    def _contracts_of(position: dict) -> list[tuple]:
        s = position["structure"]
        return [(position["symbol"], position["expiry"], strike, s["right"]) for strike in (s["long"], s["short"]) if strike is not None]

    def view(self) -> dict:
        rows = []
        for position in self.positions:
            quotes = self.provider.quotes(self._contracts_of(position))
            mark = self.mark(position, quotes)
            s = position["structure"]
            pnl = None if mark is None else (mark - position["entry"]) * MULTIPLIER * position["qty"]
            rows.append({**position, "mark": mark, "unrealized": pnl, "value": None if mark is None else mark * MULTIPLIER * position["qty"],
                         "reserve": self.reserve(position, self._spot(position["symbol"])),
                         "name": ("Long " if s["long"] and not s["short"] else "Short " if s["short"] and not s["long"] else "")
                                 + (f"{s['long']:g}/{s['short']:g} " if s["kind"] == "vertical" else f"{(s['long'] or s['short']):g} ")
                                 + ("call" if s["right"] == "C" else "put") + (" spread" if s["kind"] == "vertical" else "")})
        return {"positions": rows, "orders": list(reversed(self.orders[-60:])), "realized": round(self.realized, 2), "fees": round(self.fees, 2),
                "value": round(sum(r["value"] or 0 for r in rows), 2), "reserved": round(sum(r["reserve"] for r in rows), 2)}

    # ---- housekeeping, called every pulse ----
    def work(self) -> None:
        if self.now() - self._last_work < QUOTE_EVERY:
            return
        self._last_work = self.now()
        with self.lock:
            self._work()

    def _work(self) -> None:
        changed = False
        for order in self.orders:
            if order["status"] == "working":
                try:
                    changed = self._try_fill(order) or changed
                except ValueError as exc:
                    order["status"], order["note"] = "rejected", str(exc)
                    changed = True
        for position in list(self.positions):
            changed = self._settle(position) or changed
        if changed:
            self._save()

    def _settle(self, position: dict) -> bool:
        day = datetime.strptime(position["expiry"], "%Y%m%d").replace(tzinfo=timezone.utc)
        if self.now() < (day + SETTLE_AFTER).timestamp():
            return False
        try:
            close = float(self.provider.underlying_close(position["symbol"], position["expiry"]))
        except Exception:
            return False  # try again later; the underlying's close is not known yet
        s, qty = position["structure"], position["qty"]
        intrinsic = lambda strike: max(close - strike, 0.0) if s["right"] == "C" else max(strike - close, 0.0)
        per_share = (intrinsic(s["long"]) if s["long"] else 0.0) - (intrinsic(s["short"]) if s["short"] else 0.0)
        cash = per_share * MULTIPLIER * qty
        if cash < 0:
            cash = -min(-cash, float(self.broker.balance.to_decimal()))  # cannot take more than the account holds
        self._move_cash(f"settle-{position['id']}", cash)
        pnl = (per_share - position["entry"]) * MULTIPLIER * qty
        self.realized += pnl
        self.positions.remove(position)
        self.orders.append({"id": uuid.uuid4().hex[:12], "request_id": f"expiry-{position['id']}", "symbol": position["symbol"],
                            "expiry": position["expiry"], "legs": [], "quantity": qty, "type": "expiry", "limit_price": None,
                            "status": "expired", "created": int(self.now()), "filled": int(self.now()), "net_price": -per_share,
                            "fees": 0.0, "note": f"Settled at {close:.2f}", "realized": round(pnl, 2)})
        return True
