import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from backend.app.app_factory import build_paper_broker
from backend.app.data_access.in_memory_document_store import InMemoryDocumentStore
from backend.app.domain.value_objects.money import Money
from backend.app.domain.value_objects.order_status import OrderStatus
from backend.app.domain.value_objects.quantity import Quantity
from backend.app.interface_adapters.market_data_providers.mock_market_data_adapter import MockMarketDataAdapter


class PaperTradingTests(unittest.TestCase):
    def setUp(self):
        self.store = InMemoryDocumentStore()
        self.feed = MockMarketDataAdapter()
        self.api = build_paper_broker("trader", store=self.store, provider=self.feed)

    def test_defaults_are_offline_and_restart_preserves_cash_and_fills(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {
            "VB_DATA_PROVIDER": "alpaca", "VB_STORE_BACKEND": "mongo",
        }):
            first = build_paper_broker("trader", data_dir=directory)
            self.assertEqual(first.market_data.get_live_quote("AAPL").quote.source, "mock")
            first.deposit_funds("1000", request_id="fund")
            order = first.place_order("aapl", "buy", "1.5", request_id="entry")
            first.execute_order(order.order_id)
            second = build_paper_broker("trader", data_dir=directory)
            again = second.place_order("AAPL", "buy", "1.50", request_id="entry")
            self.assertEqual(second.execute_order(again.order_id).filled_price, Money("230.02"))
            self.assertEqual(second.balance, Money("654.97"))
            self.assertEqual(second.portfolio.get_position("AAPL").quantity, Quantity("1.5"))
            self.assertEqual(len(second.get_order_history()), 1)
            second.deposit_funds("1000.00", request_id="fund")
            self.assertEqual(second.balance, Money("654.97"))

    def test_round_trip_with_simulated_price_change(self):
        self.api.deposit_funds(1000)
        buy = self.api.place_order("AAPL", "buy", 2)
        self.api.execute_order(buy.order_id)
        self.feed.set_price("AAPL", "240")
        sell = self.api.place_order("AAPL", "sell", "0.5")
        fill = self.api.execute_order(sell.order_id)
        self.assertEqual(fill.filled_price, Money("239.98"))
        position = self.api.portfolio.get_position("AAPL")
        self.assertEqual(position.realized_pnl, Money("4.98"))
        self.assertEqual(position.get_average_price(), Money("230.02"))
        self.assertEqual(self.api.withdraw_funds("59.95"), Money("600"))

    def test_limit_edit_cancel_and_account_isolation(self):
        self.api.deposit_funds(500)
        order = self.api.place_order("AAPL", "buy", 2, order_type="limit", limit_price=200)
        self.assertEqual(self.api.execute_order(order.order_id).order_status, OrderStatus.NEW)
        self.assertEqual(self.api.edit_order(order.order_id, quantity=1, limit_price=220).quantity, Quantity(1))
        other = build_paper_broker("another", store=self.store)
        with self.assertRaisesRegex(ValueError, "not found"):
            other.cancel_order(order.order_id)
        self.api.cancel_order(order.order_id)
        self.api.cancel_order(order.order_id)
        self.assertEqual(self.api.get_order_details(order.order_id).order_status, OrderStatus.CANCELLED)
        with self.assertRaises(ValueError):
            self.api.execute_order(order.order_id)
        with self.assertRaises(ValueError):
            self.api.edit_order(order.order_id, limit_price=300)
        self.assertEqual(self.api.balance, Money(500))

    def test_stop_limit_remembers_trigger_across_quotes(self):
        self.api.deposit_funds(500)
        order = self.api.place_order("AAPL", "buy", 1, order_type="stop_limit", stop_price=235, limit_price=234)
        self.assertFalse(self.api.execute_order(order.order_id).stop_triggered)
        self.feed.set_price("AAPL", 236)
        triggered = self.api.execute_order(order.order_id)
        self.assertTrue(triggered.stop_triggered)
        self.assertFalse(triggered.filled())
        self.feed.set_price("AAPL", 233)
        self.assertEqual(self.api.execute_order(order.order_id).filled_price, Money("233.02"))
        stop = self.api.place_order("AAPL", "sell", 1, order_type="stop", stop_price=220)
        self.assertFalse(self.api.execute_order(stop.order_id).filled())
        self.feed.set_price("AAPL", 219)
        self.assertEqual(self.api.execute_order(stop.order_id).filled_price, Money("218.98"))

    def test_rejected_operations_leave_account_intact(self):
        self.api.deposit_funds(10, request_id="seed")
        with self.assertRaisesRegex(ValueError, "different terms"):
            self.api.deposit_funds(11, request_id="seed")
        for amount in ("NaN", "-Infinity", "0", "-1", "11"):
            with self.subTest(amount=amount), self.assertRaises(ValueError):
                self.api.withdraw_funds(amount)
        for terms in ({"quantity": 0}, {"quantity": "Infinity"}, {"quantity": 1, "limit_price": 2},
                      {"quantity": 1, "order_type": "limit"}, {"quantity": 1, "order_type": "stop", "stop_price": 0}):
            with self.subTest(terms=terms), self.assertRaises(ValueError):
                self.api.place_order("AAPL", "buy", **terms)
        for symbol, side in (("AAPL", "buy"), ("AAPL", "sell"), ("UNKNOWN", "buy")):
            order = self.api.place_order(symbol, side, 1)
            with self.assertRaises(ValueError):
                self.api.execute_order(order.order_id)
            self.assertEqual(self.api.get_order_details(order.order_id).order_status, OrderStatus.NEW)
        self.assertEqual(self.api.balance, Money(10))
        self.assertEqual(self.api.portfolio.positions, {})

    def test_concurrent_fills_from_independent_json_stores(self):
        with tempfile.TemporaryDirectory() as directory:
            def connect():
                return build_paper_broker("trader", data_dir=directory)

            api = connect()
            api.deposit_funds(300)
            orders = [api.place_order("AAPL", "buy", 1) for _ in range(2)]

            def attempt(order):
                try:
                    return connect().execute_order(order.order_id).filled()
                except ValueError as exc:
                    self.assertEqual(str(exc), "Insufficient paper cash")
                    return False

            with ThreadPoolExecutor(max_workers=4) as pool:
                results = list(pool.map(attempt, orders * 2))
            self.assertEqual(results.count(True), 2)
            self.assertEqual(api.balance, Money("69.98"))
            self.assertEqual(api.portfolio.get_position("AAPL").quantity, Quantity(1))
