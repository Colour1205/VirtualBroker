import unittest

from test_ibkr import NOW, Base


class NoDataTests(Base):
    """A closed market or a missing subscription must cost one wait, not one wait per page refresh."""

    def count_quote_waits(self):
        """Count the 0.1 s waits the quote code makes. The connection thread's own idle loop sleeps for other lengths."""
        waits = []
        real = self.ib.sleep

        def spy(secs=0):
            if secs == 0.1:
                waits.append(1)
            return real(secs)
        self.ib.sleep = spy
        return waits

    def test_a_symbol_without_data_fails_fast_after_the_first_wait_and_retries_later(self):
        _, feed = self.feed()
        waits = self.count_quote_waits()
        clock = [NOW]
        feed.now = lambda: clock[0]
        with self.assertRaisesRegex(ValueError, "No market data for AAPL"):
            feed.get_live_quote("AAPL")  # waits the full time once
        first = len(waits)
        self.assertGreater(first, 10)
        for _ in range(5):
            with self.assertRaisesRegex(ValueError, "No market data for AAPL"):
                feed.get_live_quote("AAPL")
        self.assertEqual(len(waits), first)  # no more waiting
        clock[0] += 31
        self.ib.tickers["AAPL"].last = 190.0  # the market opened
        self.assertEqual(float(feed.get_live_quote("AAPL").last.to_decimal()), 190.0)
        self.assertNotIn("AAPL", feed._no_data)

    def test_the_watchlist_waits_only_for_symbols_it_has_just_subscribed(self):
        _, feed = self.feed()
        waits = self.count_quote_waits()
        feed.watchlist()  # subscribes everything and waits once for the new tickers
        self.assertGreater(len(waits), 10)
        first = len(waits)
        feed.watchlist()
        feed.watchlist()
        self.assertEqual(len(waits), first)  # existing tickers are not waited on a second time

    def test_a_non_waiting_read_does_not_mark_a_symbol_as_dead(self):
        _, feed = self.feed()
        with self.assertRaises(ValueError):
            feed.get_live_quote("MSFT", wait=False)
        self.assertNotIn("MSFT", feed._no_data)

    def test_paper_prices_off_the_last_candle_when_no_tick_arrives_and_does_not_wait_long(self):
        _, feed = self.feed()
        feed.last_close_fallback = True
        waits = self.count_quote_waits()
        feed.history = lambda symbol, interval, count, *a, **k: [{"time": 1, "open": 1, "high": 2, "low": 1, "close": 187.5, "volume": 1}]
        quote = feed.get_live_quote("AAPL")
        self.assertEqual(float(quote.last.to_decimal()), 187.5)
        self.assertLessEqual(len(waits), 6)  # far less than the full wait
        feed.last_close_fallback = False
        feed._closes.clear(); feed._no_data.clear()
        with self.assertRaisesRegex(ValueError, "No market data"):
            feed.get_live_quote("MSFT")  # live trading never invents a price


if __name__ == "__main__":
    unittest.main()
