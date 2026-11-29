"""Sends REAL orders to Interactive Brokers; exposes the same surface as BrokerAPI for Terminal/StrategyRunner."""
from __future__ import annotations

import threading
from decimal import Decimal
from typing import Any, Optional
from uuid import uuid4

from backend.app.data_access.document_store_interface import DocumentStoreInterface
from backend.app.domain.order import Order
from backend.app.domain.portfolio import Portfolio
from backend.app.domain.position import Position
from backend.app.domain.value_objects.money import Money, Number
from backend.app.domain.value_objects.order_side import OrderSide
from backend.app.domain.value_objects.order_status import OrderStatus
from backend.app.domain.value_objects.order_type import OrderType
from backend.app.domain.value_objects.quantity import Quantity
from backend.app.domain.value_objects.time import Time
from backend.app.interface_adapters.market_data_providers.ibkr_market_feed import valid_symbol

COLLECTION = "live_orders"
DEAD = {"Cancelled", "ApiCancelled", "Inactive"}
WAIT_STEPS = {"submit": 50, "cancel": 30, "account": 30}  # x 0.1 s on the IB thread


class LiveBroker:
    """Real-money broker. Every ib call goes through the gateway thread; orders persist before they are sent."""

    def __init__(self, gateway: Any, feed: Any, store: DocumentStoreInterface, user_id: str = "live",
                 module: Any = None):
        if gateway.readonly:
            raise ValueError("LiveBroker needs a gateway connected with readonly=False")
        self.gateway = gateway
        self.feed = feed
        self.store = store
        self.user_id = user_id
        self._module = module
        self._lock = threading.RLock()
        self._orders: dict[str, Order] = {}
        self._meta: dict[str, dict] = {}
        for doc in store.find(COLLECTION, lambda d: d.get("user_id") == user_id):
            self._orders[doc["_id"]] = Order.from_document(doc)
            self._meta[doc["_id"]] = {key: doc.get(key) for key in ("request_id", "terms", "ib_order_id", "ib_perm_id")}

    @property
    def account_id(self) -> Optional[str]:
        return self.gateway.account_id

    def _mod(self) -> Any:
        return self._module or self.gateway.module

    # --- account ---

    @property
    def balance(self) -> Money:
        """Spendable cash: the lower of TotalCashValue and AvailableFunds."""
        def read(ib: Any) -> Optional[Decimal]:
            account = self._account(ib)
            for attempt in range(WAIT_STEPS["account"] + 1):
                found = {}
                for tag in ("TotalCashValue", "AvailableFunds"):
                    rows = [v for v in ib.accountValues(account) if v.tag == tag and v.account in ("", account)]
                    row = next((v for v in rows if v.currency == "USD"), None) or \
                        next((v for v in rows if v.currency == "BASE"), None)
                    if row is not None:
                        found[tag] = Decimal(str(row.value))
                if len(found) == 2 or (found and attempt == WAIT_STEPS["account"]):
                    return min(found.values())
                if attempt < WAIT_STEPS["account"]:
                    ib.sleep(0.1)
            return None

        amount = self.gateway.call(read)
        if amount is None:
            raise ValueError("Account data not available yet")
        return Money(amount)

    @property
    def portfolio(self) -> Portfolio:
        def read(ib: Any) -> list[tuple[str, Decimal, Decimal]]:
            account = self._account(ib)
            return [(row.contract.symbol, Decimal(str(row.position)), Decimal(str(row.avgCost)))
                    for row in ib.positions()
                    if row.contract.secType == "STK" and row.position and row.account in ("", account)]

        portfolio = Portfolio()
        for symbol, quantity, average in self.gateway.call(read):
            position = Position(symbol)
            position.quantity = Quantity(quantity)
            position.book_cost = Money(average * quantity)  # avgCost is per share for stocks
            portfolio.add_position(position)
        return portfolio

    @staticmethod
    def _account(ib: Any) -> str:
        accounts = ib.managedAccounts()
        if not accounts:
            raise ValueError("No IBKR account available")
        return accounts[0]

    def deposit_funds(self, amount: Number, *, request_id: str | None = None) -> Money:
        raise ValueError("Funds are managed in your IBKR account")

    def withdraw_funds(self, amount: Number, *, request_id: str | None = None) -> Money:
        raise ValueError("Funds are managed in your IBKR account")

    def edit_order(self, order_id: str, **_: Any) -> Order:
        raise ValueError("Live orders cannot be edited; cancel and place a new order")

    # --- orders ---

    def _persist(self, order: Order) -> None:
        meta = self._meta[order.order_id]
        self.store.upsert_many(COLLECTION, [{**order.to_document(), "_id": order.order_id, **meta}])

    def _order(self, order_id: str) -> Order:
        if order_id not in self._orders:
            raise ValueError("Order not found")
        return self._orders[order_id]

    def place_order(self, symbol: str, side: str | OrderSide, quantity: Number, *,
                    order_type: str | OrderType = OrderType.MARKET, limit_price: Number | None = None,
                    stop_price: Number | None = None, request_id: str | None = None) -> Order:
        """Records the order locally; nothing reaches IBKR until execute_order."""
        cleaned = valid_symbol(symbol)
        if cleaned is None:
            raise ValueError("Symbol is required")
        side, kind, qty = OrderSide(side), OrderType(order_type), Quantity(quantity)
        limit = Money(limit_price) if limit_price is not None else None
        stop = Money(stop_price) if stop_price is not None else None
        Order.validate_terms(kind, qty, limit, stop)
        if qty.to_decimal() != qty.to_decimal().to_integral_value():
            raise ValueError("Live orders must be whole shares")
        terms = {"symbol": cleaned, "side": side.value, "type": kind.value,
                 "quantity": str(qty.to_decimal().normalize()),
                 "limit": str(limit.to_decimal().normalize()) if limit else None,
                 "stop": str(stop.to_decimal().normalize()) if stop else None}
        if request_id is not None and (not isinstance(request_id, str) or not request_id.strip()):
            raise ValueError("Request ID must be a non-empty string")
        with self._lock:
            if request_id is not None:
                for order_id, meta in self._meta.items():
                    if meta.get("request_id") == request_id:
                        if meta["terms"] != terms:
                            raise ValueError("Request ID already used with different terms")
                        return self._orders[order_id]
            order = Order(self.user_id, cleaned, side, kind, qty, limit, stop, order_id=uuid4().hex)
            self._orders[order.order_id] = order
            self._meta[order.order_id] = {"request_id": request_id, "terms": terms,
                                          "ib_order_id": None, "ib_perm_id": None}
            self._persist(order)
            return order

    def get_order_details(self, order_id: str) -> Order:
        return self._order(order_id)

    def get_order_history(self) -> tuple[Order, ...]:
        with self._lock:
            return tuple(sorted(reversed(self._orders.values()), key=lambda o: o.time.get(), reverse=True))

    def _build(self, order: Order) -> Any:
        module, action, qty = self._mod(), order.order_side.value.upper(), int(order.quantity.to_decimal())
        limit = float(order.limit_price.to_decimal()) if order.limit_price is not None else None
        stop = float(order.stop_price.to_decimal()) if order.stop_price is not None else None
        if order.order_type == OrderType.MARKET:
            return module.MarketOrder(action, qty)
        if order.order_type == OrderType.LIMIT:
            return module.LimitOrder(action, qty, limit)
        if order.order_type == OrderType.STOP:
            return module.StopOrder(action, qty, stop)
        return module.StopLimitOrder(action, qty, limit, stop)

    @staticmethod
    def _find_trade(ib: Any, ib_order_id: int, perm_id: Optional[int]) -> Any:
        for trade in ib.trades():
            if perm_id and trade.order.permId == perm_id:
                return trade
            if not perm_id and trade.order.orderId == ib_order_id:
                return trade
        return None

    @staticmethod
    def _snapshot(trade: Any) -> dict:
        messages = [entry.message for entry in trade.log if getattr(entry, "message", "")]
        fills = list(getattr(trade, "fills", []) or [])
        return {"status": trade.orderStatus.status, "filled": trade.orderStatus.filled,
                "avg_price": trade.orderStatus.avgFillPrice, "perm_id": trade.order.permId or None,
                "fill_ns": int(fills[-1].time.timestamp() * 1_000_000_000) if fills else None,
                "message": messages[-1] if messages else trade.orderStatus.status}

    def _apply(self, order: Order, snap: dict) -> None:
        """Fold an IBKR trade snapshot into the local order, persisting every change before raising."""
        meta = self._meta[order.order_id]
        if snap["perm_id"]:
            meta["ib_perm_id"] = snap["perm_id"]
        if snap["status"] == "Filled":
            order.mark_filled(Money(snap["avg_price"]), order.broker_order_id)
            if snap["fill_ns"] is not None:
                order.execution_quote_time = Time(snap["fill_ns"])
        elif snap["status"] in DEAD:
            order.set_status(OrderStatus.CANCELLED)
        self._persist(order)
        if order.order_status == OrderStatus.CANCELLED:
            raise ValueError("IBKR rejected or cancelled the order: " + snap["message"])

    def execute_order(self, order_id: str) -> Order:
        """Send the order once (persisted first, so a crash can never resubmit), then track it."""
        with self._lock:
            order = self._order(order_id)
            if order.filled():
                return order
            if order.order_status != OrderStatus.NEW:
                raise ValueError("Only an open order can execute")
            meta = self._meta[order_id]
            if meta["ib_order_id"] is None:
                snap = self.gateway.call(lambda ib: self._submit(ib, order), timeout=30)
            else:
                snap = self.gateway.call(
                    lambda ib: self._sync(ib, meta["ib_order_id"], meta["ib_perm_id"]), timeout=15)
            if snap is not None:
                self._apply(order, snap)
            return order

    def _submit(self, ib: Any, order: Order) -> dict:
        contract = self.feed.qualified_contract(ib, order.symbol)
        ib_order = self._build(order)
        ib_order.orderId = ib.client.getReqId()
        ib_order.account = self._account(ib)
        meta = self._meta[order.order_id]
        meta["ib_order_id"] = ib_order.orderId
        order._broker_order_id = f"ibkr-{ib_order.orderId}"  # no setter on Order; must be stored before sending
        self._persist(order)
        trade = ib.placeOrder(contract, ib_order)
        for _ in range(WAIT_STEPS["submit"]):
            status = trade.orderStatus.status
            if status == "Filled" or status in DEAD:
                break
            ib.sleep(0.1)
        return self._snapshot(trade)

    def _sync(self, ib: Any, ib_order_id: int, perm_id: Optional[int]) -> Optional[dict]:
        trade = self._find_trade(ib, ib_order_id, perm_id)
        return self._snapshot(trade) if trade is not None else None

    def cancel_order(self, order_id: str) -> None:
        with self._lock:
            order = self._order(order_id)
            meta = self._meta[order_id]
            if order.order_status == OrderStatus.CANCELLED:
                return
            if order.filled():
                raise ValueError("Order already filled")
            if meta["ib_order_id"] is None:
                order.set_status(OrderStatus.CANCELLED)
                self._persist(order)
                return
            snap = self.gateway.call(lambda ib: self._cancel(ib, meta["ib_order_id"], meta["ib_perm_id"]), timeout=15)
            if snap["perm_id"]:
                meta["ib_perm_id"] = snap["perm_id"]
            if snap["status"] == "Filled":
                self._apply(order, snap)
                raise ValueError("Order already filled")
            if snap["status"] in DEAD:
                order.set_status(OrderStatus.CANCELLED)
                self._persist(order)
                return
            self._persist(order)
            raise ValueError("Cancel requested; waiting for IBKR to confirm")

    def _cancel(self, ib: Any, ib_order_id: int, perm_id: Optional[int]) -> dict:
        trade = self._find_trade(ib, ib_order_id, perm_id)
        if trade is None:
            raise ValueError("The IBKR order was not found in this session; cancel it in TWS")
        if trade.orderStatus.status != "Filled" and trade.orderStatus.status not in DEAD:
            ib.cancelOrder(trade.order)
            for _ in range(WAIT_STEPS["cancel"]):
                status = trade.orderStatus.status
                if status == "Filled" or status in DEAD:
                    break
                ib.sleep(0.1)
        return self._snapshot(trade)
