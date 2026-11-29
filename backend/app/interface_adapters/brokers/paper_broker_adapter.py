from backend.app.domain.order import Order
from backend.app.domain.value_objects.money import Money
from backend.app.domain.value_objects.order_side import OrderSide
from backend.app.interface_adapters.market_data_providers.market_data_provider_adapter import MarketDataProviderAdapter


class PaperBrokerAdapter:
    def __init__(self, provider: MarketDataProviderAdapter):
        self.provider = provider

    def evaluate(self, order: Order) -> Money | None:
        quote = self.provider.get_live_quote(order.symbol)
        if quote is None or quote.symbol.upper() != order.symbol:
            raise ValueError(f"No paper quote available for {order.symbol}")
        buy = order.order_side == OrderSide.BUY
        price = quote.ask if buy else quote.bid
        if price is None:
            price = quote.last
        for value in (quote.last, price):
            if not value.to_decimal().is_finite() or value <= 0:
                raise ValueError("Invalid quote price")

        if order.stop_price is not None and not order.stop_triggered:
            order.stop_triggered = quote.last >= order.stop_price if buy else quote.last <= order.stop_price
            if not order.stop_triggered:
                return None
        if order.limit_price is not None:
            crosses = price <= order.limit_price if buy else price >= order.limit_price
            if not crosses:
                return None
        order.execution_quote_time = quote.timestamp
        return price
