import tempfile
import unittest
from pathlib import Path

from backend.app.app_factory import build_market_data_controller
from backend.app.data_access.in_memory_document_store import InMemoryDocumentStore
from backend.app.data_access.json_file_document_store import JsonFileDocumentStore
from backend.app.domain.order import CreateOrder
from backend.app.domain.portfolio import Portfolio
from backend.app.domain.position import Position
from backend.app.domain.user import User
from backend.app.domain.value_objects.money import Money
from backend.app.domain.value_objects.order_side import OrderSide
from backend.app.domain.value_objects.order_type import OrderType
from backend.app.domain.value_objects.quantity import Quantity
from backend.app.domain.value_objects.timeframe import Timeframe
from backend.app.interface_adapters.market_data_providers.csv_market_data_adapter import (
    CsvMarketDataAdapter,
)
from backend.app.interface_adapters.market_data_providers.mock_market_data_adapter import (
    MockMarketDataAdapter,
)


class TestDomainFixes(unittest.TestCase):
    def test_order_position_and_portfolio_accounting(self) -> None:
        user = User(balance=10000)
        buy_order = (
            CreateOrder()
            .user_id(user.user_id)
            .symbol("aapl")
            .order_side(OrderSide.BUY)
            .order_type(OrderType.LIMIT)
            .quantity(Quantity("2.5"))
            .limit_price(Money("200.00"))
            .create()
        )
        buy_order.mark_filled(Money("200.00"))

        pos = Position("AAPL")
        self.assertTrue(pos.add(buy_order))
        self.assertEqual(pos.quantity, Quantity("2.5"))
        self.assertEqual(pos.get_average_price(), Money("200.00"))

        sell_order = (
            CreateOrder()
            .user_id(user.user_id)
            .symbol("AAPL")
            .order_side(OrderSide.SELL)
            .order_type(OrderType.MARKET)
            .quantity(Quantity("1.0"))
            .create()
        )
        sell_order.mark_filled(Money("220.00"))
        self.assertTrue(pos.add(sell_order))
        self.assertEqual(pos.quantity, Quantity("1.5"))
        self.assertEqual(pos.realized_pnl, Money("20.00"))
        self.assertEqual(pos.get_average_price(), Money("200.00"))

        portfolio = Portfolio()
        portfolio.add_position(pos)
        self.assertEqual(portfolio.get_market_value({"AAPL": Money("220.00")}), Money("330.00"))
        self.assertEqual(portfolio.get_unrealized_pnl({"AAPL": Money("220.00")}), Money("30.00"))


class TestMarketDataCleanArchitecture(unittest.TestCase):
    def test_read_through_cache_and_deduplication_in_memory(self) -> None:
        ctrl = build_market_data_controller(
            store=InMemoryDocumentStore(),
            provider=MockMarketDataAdapter(),
        )

        first = ctrl.get_historical_data("AAPL", Timeframe.M1, limit=5)
        self.assertTrue(first.success)
        self.assertFalse(first.from_cache)
        self.assertEqual(len(first.bars), 5)

        second = ctrl.get_historical_data("AAPL", Timeframe.M1, limit=5)
        self.assertTrue(second.success)
        self.assertTrue(second.from_cache)
        self.assertEqual(len(second.bars), 5)

        # Force refresh should not create duplicate bars
        refreshed = ctrl.get_historical_data("AAPL", Timeframe.M1, limit=5, refresh_from_provider=True)
        self.assertFalse(refreshed.from_cache)
        cached_after = ctrl.get_historical_data("AAPL", Timeframe.M1, limit=10)
        self.assertEqual(len(cached_after.bars), 5)

    def test_json_file_store_persists_across_restarts(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            store1 = JsonFileDocumentStore(base_dir=tmpdir)
            ctrl1 = build_market_data_controller(store=store1, provider=MockMarketDataAdapter())

            hist = ctrl1.get_historical_data("SHOP", "5m", limit=4)
            self.assertTrue(hist.success)
            self.assertFalse(hist.from_cache)

            quote = ctrl1.get_live_quote("SHOP")
            self.assertTrue(quote.success)
            self.assertIsNotNone(quote.quote)

            search = ctrl1.search_securities("shop")
            self.assertTrue(search.success)
            self.assertEqual(search.securities[0].symbol, "SHOP")

            # New controller instance pointing at the same JSON store reads from disk cache
            store2 = JsonFileDocumentStore(base_dir=tmpdir)
            ctrl2 = build_market_data_controller(store=store2, provider=MockMarketDataAdapter())

            hist2 = ctrl2.get_historical_data("SHOP", "5m", limit=4)
            self.assertTrue(hist2.from_cache)
            self.assertEqual(len(hist2.bars), 4)

            cached_quote = ctrl2.get_live_quote("SHOP", use_cached=True)
            self.assertTrue(cached_quote.from_cache)
            self.assertEqual(cached_quote.quote.last, quote.quote.last)

            cached_search = ctrl2.search_securities("shop")
            self.assertTrue(cached_search.from_cache)
            self.assertEqual(cached_search.securities[0].symbol, "SHOP")

    def test_swappable_csv_provider_adapter(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            csv_dir = Path(tmpdir) / "csv"
            csv_dir.mkdir()
            (csv_dir / "NVDA_1d.csv").write_text(
                "timestamp,open,high,low,close,volume\n"
                "2026-11-25T20:00:00Z,138.00,141.50,137.20,140.10,500000\n"
                "2026-11-26T20:00:00Z,140.50,143.00,139.80,142.75,620000\n",
                encoding="utf-8",
            )

            ctrl = build_market_data_controller(
                store=JsonFileDocumentStore(base_dir=Path(tmpdir) / "nosql"),
                provider=CsvMarketDataAdapter(csv_dir=csv_dir),
            )
            res = ctrl.get_historical_data("NVDA", "1d")
            self.assertTrue(res.success)
            self.assertEqual(len(res.bars), 2)
            self.assertEqual(res.bars[-1].close, Money("142.75"))
            self.assertEqual(res.bars[-1].source, "csv")

            quote = ctrl.get_live_quote("NVDA")
            self.assertTrue(quote.success)
            self.assertEqual(quote.quote.last, Money("142.75"))


if __name__ == "__main__":
    unittest.main()
