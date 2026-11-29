import unittest
from datetime import date, datetime, timezone
from types import SimpleNamespace

from backend.app.interface_adapters.market_data_providers.ibkr_market_feed import (
    CHART_BARS, history_duration, long_duration, to_years)
from test_ibkr import Base


class DayBar:
    """IBKR returns a plain date, not a datetime, for daily and longer bars."""

    def __init__(self, day, price, **extra):
        self.date = day
        self.open, self.high, self.low, self.close, self.volume = price, price + 2, price - 2, price + 1, 1000
        self.__dict__.update(extra)


def midnight(day):
    return int(datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp())


class LongDurationTests(unittest.TestCase):
    def test_durations_cover_the_requested_candles(self):
        self.assertEqual(long_duration("1d", 100), "143 D")
        self.assertEqual(long_duration("1d", 365), "2 Y")
        self.assertEqual(long_duration("1w", 20), "22 W")
        self.assertEqual(long_duration("1w", 260), "6 Y")
        self.assertEqual(long_duration("1mo", 6), "8 M")
        self.assertEqual(long_duration("1mo", 120), "11 Y")
        self.assertEqual(long_duration("1y", 10), "11 Y")

    def test_yearly_candles_are_built_from_months(self):
        months = [{"time": midnight(date(y, m, 1)), "open": 10 * y + m, "high": 100 + m + y, "low": m, "close": 5 * y + m, "volume": 10}
                  for y in (2024, 2025) for m in range(1, 13)]
        years = to_years(months)
        self.assertEqual([datetime.fromtimestamp(b["time"], tz=timezone.utc).year for b in years], [2024, 2025])
        self.assertEqual(years[1]["time"], midnight(date(2025, 1, 1)))
        self.assertEqual((years[1]["open"], years[1]["close"]), (10 * 2025 + 1, 5 * 2025 + 12))
        self.assertEqual((years[1]["high"], years[1]["low"], years[1]["volume"]), (100 + 12 + 2025, 1, 120))


class IbkrLongTests(Base):
    def test_daily_bars_are_asked_for_in_regular_hours_and_parsed_from_dates(self):
        _, feed = self.feed()
        self.ib.history_results = [[DayBar(date(2026, 11, 20 + i), 100 + i) for i in range(5)]]
        bars = feed.history("AAPL", "1d", 5)
        _, kwargs = self.ib.history_calls[0]
        self.assertEqual((kwargs["barSizeSetting"], kwargs["useRTH"], kwargs["durationStr"]), ("1 day", True, long_duration("1d", 5)))
        self.assertEqual([b["time"] for b in bars], [midnight(date(2026, 11, 20 + i)) for i in range(5)])
        self.assertEqual(bars[0]["open"], 100.0)

    def test_weekly_and_monthly_use_their_own_bar_sizes(self):
        _, feed = self.feed()
        for interval, size in (("1w", "1 week"), ("1mo", "1 month")):
            self.ib.history_results = [[DayBar(date(2026, 1 + i, 1), 50 + i) for i in range(6)]]
            self.assertEqual(len(feed.history("MSFT", interval, 6)), 6)
            self.assertEqual(self.ib.history_calls[-1][1]["barSizeSetting"], size)

    def test_yearly_candles_ask_for_months_and_return_years(self):
        _, feed = self.feed()
        self.ib.history_results = [[DayBar(date(y, m, 1), 10 * (y - 2020) + m) for y in (2024, 2025, 2026) for m in range(1, 13)]]
        bars = feed.history("NVDA", "1y", 3)
        self.assertEqual(self.ib.history_calls[-1][1]["barSizeSetting"], "1 month")
        self.assertEqual([datetime.fromtimestamp(b["time"], tz=timezone.utc).year for b in bars], [2024, 2025, 2026])

    def test_four_hour_candles_are_intraday_and_use_extended_hours(self):
        _, feed = self.feed()
        feed.history("AAPL", "4h", 31)
        _, kwargs = self.ib.history_calls[0]
        self.assertEqual((kwargs["barSizeSetting"], kwargs["useRTH"], kwargs["durationStr"]), ("4 hours", False, history_duration(31, 240)))

    def test_chart_defaults_and_stream_expectations_per_size(self):
        _, feed = self.feed()
        self.assertEqual(feed.chart_bars("1y"), CHART_BARS["1y"])
        self.assertEqual(set(CHART_BARS), set(feed.intervals))
        self.ib.history_results = [[DayBar(date(2026, 1, 1 + i), 10 + i) for i in range(10)]]
        self.assertLessEqual(len(feed.chart("AAPL", "1d", count=999)), CHART_BARS["1d"])

    def test_long_candles_are_not_offered_for_date_ranges(self):
        _, feed = self.feed()
        with self.assertRaisesRegex(ValueError, "up to 4 hours"):
            feed.history_range("AAPL", "1d", 0, 10)

    def test_the_forming_calendar_candle_is_excluded_from_closed_history(self):
        _, feed = self.feed()
        today = datetime.fromtimestamp(feed.clock, tz=timezone.utc).date()
        self.ib.history_results = [[DayBar(date(today.year, today.month, max(1, today.day - 1)), 100), DayBar(today, 101)]]
        closed = feed.closed_history("AAPL", "1d", 2)
        self.assertTrue(all(b["time"] + 86_400 <= feed.clock for b in closed))
        self.assertLessEqual(len(closed), 1)


if __name__ == "__main__":
    unittest.main()
