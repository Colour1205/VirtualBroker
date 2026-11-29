"""Run from the repository root with python -m examples.paper_session."""

from backend.app.app_factory import build_paper_broker
from backend.app.interface_adapters.market_data_providers.mock_market_data_adapter import MockMarketDataAdapter


def main() -> None:
    feed = MockMarketDataAdapter()
    broker = build_paper_broker("demo", store_backend="memory", provider=feed)
    broker.deposit_funds("1000")

    order = broker.place_order("AAPL", "buy", 2, order_type="limit", limit_price="225")
    print("Buy at initial simulated quote:", broker.execute_order(order.order_id).order_status.value)
    feed.set_price("AAPL", "224")
    print("Buy fill:", broker.execute_order(order.order_id).filled_price)

    feed.set_price("AAPL", "230")
    sale = broker.place_order("AAPL", "sell", 2)
    print("Sell fill:", broker.execute_order(sale.order_id).filled_price)
    print("Realized P&L:", broker.portfolio.get_position("AAPL").realized_pnl)
    print("Ending paper cash:", broker.balance)


if __name__ == "__main__":
    main()
