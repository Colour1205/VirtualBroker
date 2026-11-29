import unittest

from backend.app.backtesting.engine import OrderContext, run_backtest
from backend.app.sdk.base_strategy import BaseStrategy
from backend.app.sdk.strategy_loader import StrategyRegistry

DAY = 86400
REGISTRY = StrategyRegistry()


def candle(i, o, h, l, c):
    return {"time": 1_700_000_000 + i * DAY, "open": o, "high": h, "low": l, "close": c, "volume": 1000}


def base_history():
    """130 quiet candles above 106 (no swing lows) with three dips to about 100: a support with three touches."""
    bars = []
    for i in range(101):
        low, close = 106 + 0.01 * i, 108 + 0.01 * i
        if i in (20, 45, 70):
            low = {20: 100.2, 45: 100.0, 70: 100.4}[i]
        bars.append(candle(i, 108, 110, low, close))
    return bars


def scenario(l_close=98.0, tail=None, red=None):
    """Candle L at 101 closes under the support; R (red) at 102, G (green) at 103 closes in R's upper half."""
    bars = base_history()
    bars.append(candle(101, 105, 105.5, 95, l_close))
    bars.append(candle(102, *(red or (96, 96.5, 91, 92))))
    bars.append(candle(103, 92, 95, 91.5, 94.5))  # entry at 94.5; stop capped at 94.5 * 0.98 = 92.61
    bars += tail or [candle(104, 94.8, 98.5, 94.5, 97)]
    bars += [candle(104 + len(tail or [1]) + k, 97, 97.5, 96.8, 97) for k in range(6)]
    return bars


def strategy(**params):
    return REGISTRY.create("short_term_rebound", {"support_lookback": 100, **params})  # the three dips are 81 candles before L


def run(bars, **params):
    return run_backtest(strategy(**params), bars, commission_bps=0, slippage_bps=0)


class ReboundStrategyTests(unittest.TestCase):
    def test_enters_at_the_green_close_and_takes_profit_at_l_close(self):
        result = run(scenario())
        trade = result["trades"][0]
        self.assertEqual(len(result["trades"]), 1)
        self.assertEqual(trade["entry_time"], scenario()[103]["time"])  # the green candle itself, not the next one
        self.assertAlmostEqual(trade["entry_price"], 94.5)
        self.assertAlmostEqual(trade["exit_price"], 98.0)  # L's closing price, filled at that level
        self.assertEqual(trade["exit_time"], scenario()[104]["time"])
        self.assertFalse(trade["open"])

    def test_stop_is_the_red_low_capped_at_two_percent(self):
        hit = [candle(104, 94.4, 95, 92, 93)]
        trade = run(scenario(tail=hit))["trades"][0]
        self.assertAlmostEqual(trade["exit_price"], 94.5 * 0.98)  # red low 91 is further than 2%, so the cap applies
        close_low = run(scenario(red=(96, 96.5, 93.5, 94)), stop_cap_pct=5.0, green_close_frac=0.3)  # the red low is nearer than the cap
        again = scenario(red=(96, 96.5, 93.5, 94), tail=hit)
        self.assertAlmostEqual(run(again, stop_cap_pct=5.0, green_close_frac=0.3)["trades"][0]["exit_price"], 93.5)
        self.assertEqual(len(close_low["trades"]), 1)

    def test_a_gap_below_the_stop_fills_at_the_open(self):
        trade = run(scenario(tail=[candle(104, 90, 91, 89, 90.5)]))["trades"][0]
        self.assertAlmostEqual(trade["exit_price"], 90)

    def test_ema_can_be_the_earlier_target(self):
        # a short EMA that price has not yet reached sits above the entry and below L's close
        bars = scenario(tail=[candle(104, 94.8, 96.0, 94.5, 95.5)])
        result = run(bars, ema_period=3)
        trade = result["trades"][0]
        self.assertLess(trade["exit_price"], 98.0)
        self.assertGreater(trade["exit_price"], 94.5)

    def test_time_stop_closes_at_the_end_of_day_five(self):
        quiet = [candle(104 + k, 94.6, 95.5, 93, 94.5) for k in range(6)]
        bars = scenario(tail=quiet)
        trade = run(bars)["trades"][0]
        self.assertEqual(trade["exit_time"], bars[103 + 5]["time"])
        self.assertAlmostEqual(trade["exit_price"], 94.5)
        longer = run(bars, max_hold_days=7)["trades"]
        self.assertEqual(longer[0]["exit_time"], bars[103 + 7]["time"] if len(bars) > 110 else longer[0]["exit_time"])

    def test_target_too_close_to_the_entry_makes_the_setup_invalid(self):
        self.assertEqual(run(scenario(l_close=96.0))["trades"], [])  # 96 is under 2% above 94.5

    def test_price_back_at_the_support_cancels_the_setup(self):
        back = (96, 101, 95, 100.5)  # a green close above the support right after L
        self.assertEqual(run(scenario(red=back))["trades"], [])

    def test_the_red_candle_must_close_below_the_previous_candles_low(self):
        # R closes at 95.5, above L's low of 95: not a continuation lower, so no setup (and G still closes in R's upper half)
        weak_red = (96, 96.5, 94.5, 95.5)
        self.assertEqual(run(scenario(red=weak_red, tail=[candle(104, 95, 99, 94.8, 98)]), green_close_frac=0.3)["trades"], [])
        ok_red = (96, 96.5, 91, 94.9)  # closes at 94.9, below L's low of 95
        self.assertEqual(len(run(scenario(red=ok_red), green_close_frac=0.3)["trades"]), 1)

    def test_no_break_no_trade(self):
        self.assertEqual(run(base_history() + [candle(101, 108, 109, 107, 108.5)] * 6)["trades"], [])

    def test_each_l_is_traded_once(self):
        again = scenario(tail=[candle(104, 94.4, 95, 92, 93)])
        result = run(again + [candle(120 + k, 92, 93, 91, 92.5 if k % 2 else 91.5) for k in range(10)])
        self.assertEqual(len(result["trades"]), 1)


class ExitOrderTests(unittest.TestCase):
    class Buyer(BaseStrategy):
        warmup = 0
        entry_at = 1
        stop = target = None

        def on_bar(self, ctx):
            if ctx.index == self.entry_at and ctx.position == 0:
                ctx.buy(1.0, at_close=True)
                ctx.set_exit(stop=self.stop, target=self.target)

    @staticmethod
    def flat(n=6):
        return [candle(i, 100, 101, 99, 100) for i in range(n)]

    def go(self, bars, stop=None, target=None):
        strat = self.Buyer()
        strat.stop, strat.target = stop, target
        return run_backtest(strat, bars, commission_bps=0, slippage_bps=0)

    def test_at_close_fills_at_this_candles_close_not_the_next_open(self):
        bars = self.flat()
        bars[1] = candle(1, 100, 103, 99, 102)
        bars[2] = candle(2, 120, 121, 119, 120)
        trade = self.go(bars)["trades"][0]
        self.assertAlmostEqual(trade["entry_price"], 102)

    def test_target_fills_at_its_price_and_stop_at_its_price(self):
        bars = self.flat()
        bars[3] = candle(3, 100, 106, 99, 104)
        self.assertAlmostEqual(self.go(bars, target=105)["trades"][0]["exit_price"], 105)
        bars[3] = candle(3, 100, 101, 94, 96)
        self.assertAlmostEqual(self.go(bars, stop=95)["trades"][0]["exit_price"], 95)

    def test_both_touched_in_one_candle_the_stop_wins(self):
        bars = self.flat()
        bars[3] = candle(3, 100, 110, 90, 100)
        self.assertAlmostEqual(self.go(bars, stop=95, target=105)["trades"][0]["exit_price"], 95)

    def test_a_gap_up_through_the_target_fills_at_the_open(self):
        bars = self.flat()
        bars[3] = candle(3, 110, 112, 109, 111)
        self.assertAlmostEqual(self.go(bars, target=105)["trades"][0]["exit_price"], 110)

    def test_exits_are_not_checked_on_the_candle_that_set_them(self):
        bars = self.flat()
        bars[1] = candle(1, 100, 120, 80, 100)  # the entry candle's own range cannot trigger its exits
        result = self.go(bars, stop=95, target=105)
        self.assertEqual(result["trades"][0]["entry_time"], bars[1]["time"])
        self.assertGreater(result["trades"][0]["exit_time"], bars[1]["time"])

    def test_exit_prices_must_be_positive_numbers(self):
        ctx = OrderContext(self.flat())
        for bad in (0, -1, "5", True):
            with self.assertRaises(ValueError):
                ctx.set_exit(stop=bad)
        with self.assertRaises(ValueError):
            ctx.buy(1.0, at_close="yes")
        ctx.set_exit(stop=5)
        ctx.clear_exit()
        self.assertIsNone(ctx.exits)


if __name__ == "__main__":
    unittest.main()
