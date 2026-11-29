import unittest

from backend.app.backtesting.windows import interval_minutes
from backend.app.use_cases.lab_candles import MONDAY, lab_candles

DAY = 86400
MON = MONDAY + 2800 * 7 * DAY  # a Monday, midnight UTC


class Feed:
    """Serves 1-minute-grid intraday ranges and daily bars the way the real feeds do."""
    def __init__(self):
        self.clock = MON + 40 * DAY
        self.calls = []

    def history_range(self, symbol, interval, start, end):
        self.calls.append(interval)
        step = {"1m": 60, "5m": 300, "15m": 900, "30m": 1800, "1h": 3600}[interval]
        return [{"time": t, "open": 1, "high": 2, "low": 0.5, "close": 1.5, "volume": 10} for t in range(start - start % step, end, step)]

    def history(self, symbol, interval, count):
        assert interval == "1d"
        return [{"time": MON + i * DAY, "open": i, "high": i + 1, "low": i - 1, "close": i + 0.5, "volume": 1} for i in range(40)]


class CandleSizeTests(unittest.TestCase):
    def test_sizes_parse_and_junk_is_rejected(self):
        self.assertEqual([interval_minutes(s) for s in ("1m", "90m", "4h", "1d", "2w")], [1, 90, 240, 1440, 20160])
        for bad in ("", "x", "0m", "5", "1mo", "-3h", None):
            with self.assertRaises(ValueError):
                interval_minutes(bad)

    def test_custom_intraday_sizes_are_built_from_the_largest_size_that_divides_them(self):
        feed = Feed()
        start = MON - MON % 420 + 420  # the lab snaps a window to the candle grid before asking
        bars = lab_candles(feed, "NVDA", "7m", start, start + 3600)
        self.assertEqual(feed.calls, ["1m"])
        self.assertEqual({b["time"] % 420 for b in bars}, {0})
        self.assertEqual(bars[0]["volume"], 70)
        feed = Feed()
        lab_candles(feed, "NVDA", "4h", MON, MON + DAY)
        self.assertEqual(feed.calls, ["1h"])

    def test_days_and_weeks_come_from_daily_candles(self):
        feed = Feed()
        daily = lab_candles(feed, "NVDA", "1d", MON, MON + 10 * DAY)
        self.assertEqual(len(daily), 10)
        first = MON - MON % (3 * DAY) + 3 * DAY
        three = lab_candles(feed, "NVDA", "3d", first, first + 12 * DAY)
        self.assertEqual([b["volume"] for b in three], [3, 3, 3, 3] if first + 12 * DAY <= MON + 40 * DAY else [3, 3, 3])
        weeks = lab_candles(feed, "NVDA", "1w", MON, MON + 21 * DAY)
        self.assertEqual(len(weeks), 3)
        self.assertEqual(weeks[0]["time"], MON)  # weeks start on Monday
        self.assertEqual((weeks[0]["open"], weeks[0]["close"], weeks[0]["volume"]), (0, 6.5, 7))


if __name__ == "__main__":
    unittest.main()
