"""What the account is worth right now. One small class so risk checks and the session share the same answer."""
from __future__ import annotations

from backend.app.use_cases.market_feed_interface import MarketFeedInterface
from backend.app.use_cases.trading_broker_interface import TradingBrokerInterface


class AccountValuation:
    def __init__(self, broker: TradingBrokerInterface, feed: MarketFeedInterface):
        self.broker, self.feed = broker, feed
        self.options = None  # an OptionBook, once the session has one

    def equity(self) -> float:
        """Cash plus the market value of every position, in dollars."""
        total = float(self.broker.balance.to_decimal())
        for symbol, position in self.broker.portfolio.positions.items():
            if not position.is_closed():
                total += float(position.quantity.to_decimal()) * float(self.feed.get_live_quote(symbol).last.amount())
        if self.options is not None:
            try:
                total += self.options.value()
            except Exception:  # option marks are unavailable for a moment: count the cash and stocks
                pass
        return total
