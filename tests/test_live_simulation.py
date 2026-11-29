import math
import tempfile
import unittest

from backend.app.data_access.in_memory_document_store import InMemoryDocumentStore
from backend.app.interface_adapters.market_data_providers.live_simulation import LiveSimulation, MINUTE_MS
from backend.app.interface_adapters.market_data_providers.price_models import PRICE_MODELS, PriceModel, resolve_price_model
from backend.app.interface_adapters.market_data_providers.terminal_simulation import TerminalSimulation
from backend.app.session_builders import build_hub


class Clock:
    """A manual wall clock so tests control exactly how many milliseconds pass."""

    def __init__(self, ms):
        self.ms = ms

    def __call__(self):
        return self.ms


def make(minutes_in=10, extra_ms=0, store=None, only=None, model="bridged_noise"):
    clock = Clock(TerminalSimulation.start_time * 1000 + minutes_in * MINUTE_MS + extra_ms)
    sim = LiveSimulation(now_ms=clock, store=store, model=model)
    if only:  # pumping every millisecond of all 12 symbols is slow in a test; one is enough
        sim.securities = {only: sim.securities[only]}
        sim._closed = {only: sim._closed[only]}
    return sim, clock


class LiveSimulationTests(unittest.TestCase):
    def test_time_is_the_wall_clock_one_minute_per_minute(self):
        sim, clock = make(10)
        self.assertEqual(sim.tick, 10)
        clock.ms += 59_999
        self.assertEqual(sim.tick, 10)
        clock.ms += 1
        self.assertEqual(sim.tick, 11)
        self.assertEqual(sim.clock, clock.ms // 1000)

    def test_streaming_ticks_equal_the_pure_price_function(self):
        sim, _ = make(10)
        start = sim.start_time * 1000 + 10 * MINUTE_MS
        for t, minute, price in sim.model.ticks("NVDA", start + 59_000, start + MINUTE_MS + 800):  # crosses a minute edge
            self.assertEqual(price, sim.model.price("NVDA", t), t)
            self.assertEqual(minute, (t - sim.start_time * 1000) // MINUTE_MS)

    def test_each_minute_starts_exactly_where_the_last_ended(self):
        sim, _ = make(10)
        origin = sim.start_time * 1000
        for minute in (3, 10, 400):
            self.assertEqual(sim.model.price("AAPL", origin + minute * MINUTE_MS), sim.model.minute_anchor("AAPL", minute))
            self.assertAlmostEqual(sim.model.price("AAPL", origin + (minute + 1) * MINUTE_MS - 1), sim.model.minute_anchor("AAPL", minute + 1), delta=0.03)

    def test_prices_change_every_few_milliseconds(self):
        sim, _ = make(10)
        start = sim.start_time * 1000 + 10 * MINUTE_MS + 20_000
        prices = [p for _, _, p in sim.model.ticks("NVDA", start, start + 2000)]
        self.assertEqual(len(prices), 2001)
        self.assertGreater(len(set(prices)), 5)  # a real stream, not one price per second

    def test_one_minute_candle_is_built_from_ms_ticks_and_5m_groups_five_of_them(self):
        sim, clock = make(10, only="NVDA")
        origin = sim.start_time * 1000
        clock.ms = origin + 10 * MINUTE_MS
        sim.pump()
        for minute_end in range(11, 16):  # watch minutes 10 to 14 completely, in 200 ms steps
            while clock.ms < origin + minute_end * MINUTE_MS + 50:
                clock.ms += 200
                sim.pump()
        ticks = [p for _, _, p in sim.model.ticks("NVDA", origin + 10 * MINUTE_MS, origin + 11 * MINUTE_MS - 1)]
        minute = sim._minute("NVDA", 10)
        self.assertEqual((minute[0], minute[1], minute[2], minute[3]), (ticks[0], max(ticks), min(ticks), ticks[-1]))
        five = next(b for b in sim.history("NVDA", "5m", 3) if b["time"] == sim.start_time + 600)
        rows = [sim._minute("NVDA", m) for m in range(10, 15)]
        self.assertEqual((five["open"], five["close"]), (rows[0][0], rows[-1][3]))
        self.assertEqual((five["high"], five["low"]), (max(r[1] for r in rows), min(r[2] for r in rows)))
        self.assertEqual(five["volume"], sum(r[4] for r in rows))

    def test_a_five_minute_candle_needs_five_real_minutes(self):
        sim, clock = make(10)
        origin = sim.start_time * 1000
        before = sim.history("NVDA", "5m", 2)
        clock.ms = origin + 12 * MINUTE_MS  # two minutes later
        after = sim.history("NVDA", "5m", 2)
        self.assertEqual(before[-1]["time"], after[-1]["time"])  # still the same forming candle
        clock.ms = origin + 15 * MINUTE_MS
        self.assertEqual(sim.history("NVDA", "5m", 2)[-1]["time"], before[-1]["time"] + 300)

    def test_closed_history_hides_the_forming_candle_and_range_returns_only_finished_ones(self):
        sim, _ = make(12)
        closed = sim.closed_history("NVDA", "5m", 4)
        self.assertEqual(len(closed), 4)
        self.assertLess(closed[-1]["time"], sim.history("NVDA", "5m", 1)[-1]["time"])
        start = sim.start_time
        rows = sim.history_range("NVDA", "5m", start, sim.start_time + 60 * 12)
        self.assertTrue(rows and all(start <= r["time"] < sim.start_time + 720 for r in rows))
        self.assertTrue(all(r["time"] + 300 <= sim.clock for r in rows))

    def test_quote_matches_the_last_tick_and_history_is_stable_across_calls(self):
        sim, clock = make(10, only="NVDA")
        origin = sim.start_time * 1000
        clock.ms = origin + 10 * MINUTE_MS + 5000
        sim.pump()
        self.assertEqual(float(sim.get_live_quote("NVDA").last.to_decimal()), sim.history("NVDA", "1m", 1)[-1]["close"])
        self.assertEqual(sim.history("NVDA", "5m", 20)[:-1], sim.history("NVDA", "5m", 20)[:-1])

    def test_closed_minutes_persist_and_survive_a_restart(self):
        store = InMemoryDocumentStore()
        sim, clock = make(10, store=store, only="NVDA")
        origin = sim.start_time * 1000
        sim.pump()
        while clock.ms < origin + 12 * MINUTE_MS + 100:
            clock.ms += 250
            sim.pump()
        saved = sim._minute("NVDA", 10)
        again = LiveSimulation(now_ms=clock, store=store, model="bridged_noise")  # a new process reading the same store
        self.assertEqual(again._minute("NVDA", 10), saved)

    def test_long_pause_resyncs_instead_of_replaying_every_millisecond(self):
        sim, clock = make(10, only="NVDA")
        sim.pump()
        clock.ms += 600_000  # ten minutes pass, as when a laptop sleeps
        sim.pump()
        self.assertEqual(sim._forming["NVDA"][0], sim.tick)
        self.assertEqual(sim.history("NVDA", "1m", 5)[-1]["time"], sim.start_time + 60 * sim.tick)

    def test_stepped_simulation_is_unchanged(self):
        stepped = TerminalSimulation(5)
        self.assertEqual((stepped.tick, stepped.realtime, stepped.completed_tick), (5, False, 5))
        self.assertEqual(stepped.closed_history("NVDA", "1m", 3), stepped.history("NVDA", "1m", 3))
        self.assertEqual(stepped.find("nvd")[0].symbol, "NVDA")


class SineModel(PriceModel):
    """A trivially different generator, to prove the simulation does not depend on the default one."""
    name = "sine_test"

    def price(self, symbol, abs_ms):
        return round(self.bases[symbol] * (1 + 0.01 * math.sin(2 * math.pi * abs_ms / 600_000)), 2)


class PriceModelTests(unittest.TestCase):
    def test_default_model_is_registered_and_unknown_names_list_the_choices(self):
        self.assertIs(resolve_price_model(None), PRICE_MODELS["market_like"])  # the default
        self.assertIs(resolve_price_model("bridged_noise"), PRICE_MODELS["bridged_noise"])
        with self.assertRaisesRegex(ValueError, "bridged_noise"):
            resolve_price_model("nope")
        with self.assertRaises(ValueError):
            resolve_price_model(42)

    def test_another_model_drives_ticks_quotes_and_candles_without_other_changes(self):
        clock = Clock(TerminalSimulation.start_time * 1000 + 10 * MINUTE_MS)
        sim = LiveSimulation(now_ms=clock, model=SineModel)
        sim.securities = {"NVDA": sim.securities["NVDA"]}
        sim._closed = {"NVDA": {}}
        origin = sim.start_time * 1000
        self.assertIsInstance(sim.model, SineModel)
        sim.pump()
        while clock.ms < origin + 12 * MINUTE_MS:
            clock.ms += 500
            sim.pump()
        minute = sim._minute("NVDA", 10)
        prices = [SineModel.price(sim.model, "NVDA", origin + 10 * MINUTE_MS + o) for o in range(MINUTE_MS)]
        self.assertEqual(minute[:4], (prices[0], max(prices), min(prices), prices[-1]))
        self.assertEqual(float(sim.get_live_quote("NVDA").last.to_decimal()), sim.model.price("NVDA", clock.ms) if sim._forming["NVDA"][0] != sim.tick else sim._forming["NVDA"][4])
        self.assertEqual(sim.price_at("NVDA", 3), sim.model.price("NVDA", origin + 3 * MINUTE_MS))
        self.assertTrue(sim.closed_history("NVDA", "5m", 2))

    def test_the_hub_passes_a_developer_choice_through_and_rejects_a_bad_one(self):
        with tempfile.TemporaryDirectory() as folder:
            hub = build_hub(folder, price_model="bridged_noise", strategies_dir=folder + "/s")
            hub.start()
            try:  # close inside the folder's lifetime: Windows will not delete a file that is still open
                self.assertEqual(hub.terminal.feed.model.name, "bridged_noise")
                with self.assertRaisesRegex(ValueError, "Unknown price model"):
                    build_hub(folder + "/other", price_model="nope", strategies_dir=folder + "/s").start()
            finally:
                hub.close()


class MarketLikeModelTests(unittest.TestCase):
    START = TerminalSimulation.start_time

    def model(self):
        return PRICE_MODELS["market_like"]({"NVDA": 140.0, "AAPL": 230.0}, self.START, lambda s, m: 140.0)

    def test_it_is_registered_and_selectable(self):
        self.assertIn("market_like", PRICE_MODELS)
        self.assertIs(resolve_price_model("market_like"), PRICE_MODELS["market_like"])

    def test_price_is_a_pure_function_of_symbol_and_time(self):
        a, b = self.model(), self.model()
        times = [self.START * 1000 + n for n in (0, 1, 999, 250_000, 3_600_000, 86_399_999, 86_400_000, 5 * 86_400_000 + 17)]
        first = [a.price("NVDA", t) for t in times]
        self.assertEqual(first, [b.price("NVDA", t) for t in reversed(times)][::-1])  # another instance, another order
        self.assertEqual(first, [a.price("NVDA", t) for t in times])  # cached or not, never different
        self.assertNotEqual(a.price("NVDA", times[3]), a.price("AAPL", times[3]) * 140 / 230 + 0.123)

    def test_ticks_match_price_and_prices_are_positive_cents(self):
        model = self.model()
        start = self.START * 1000 + 61_000
        for t, minute, price in model.ticks("NVDA", start, start + 3000):
            self.assertEqual(price, model.price("NVDA", t))
            self.assertEqual(minute, (t - self.START * 1000) // MINUTE_MS)
            self.assertGreater(price, 0)
            self.assertAlmostEqual(price, round(price, 2))

    def test_prices_stay_within_fifteen_percent_of_the_base_over_days(self):
        model = self.model()
        samples = [model.price("NVDA", self.START * 1000 + n * 600_000) for n in range(0, 6 * 144)]
        self.assertTrue(all(140 * 0.85 <= p <= 140 * 1.15 for p in samples), (min(samples), max(samples)))
        self.assertGreater(max(samples) - min(samples), 1.0)  # and it actually moves

    def test_it_has_the_statistical_marks_of_real_returns(self):
        model = self.model()
        prices = [model.price("NVDA", self.START * 1000 + 1000 * n) for n in range(4 * 3600)]
        returns = [math.log(b / a) for a, b in zip(prices, prices[1:])]
        mean = sum(returns) / len(returns)
        var = sum((r - mean) ** 2 for r in returns) / len(returns)
        kurtosis = sum((r - mean) ** 4 for r in returns) / len(returns) / var ** 2
        self.assertGreater(kurtosis, 3.5)  # fat tails: a normal random walk has 3

        def autocorrelation(x, lag=1):
            m = sum(x) / len(x)
            den = sum((v - m) ** 2 for v in x)
            return sum((x[i] - m) * (x[i + lag] - m) for i in range(len(x) - lag)) / den
        self.assertLess(autocorrelation(returns), -0.1)  # bid-ask bounce and short-horizon mean reversion
        self.assertGreater(autocorrelation([abs(r) for r in returns]), 0.05)  # volatility clusters

    def test_there_are_no_huge_gaps_between_neighbouring_milliseconds(self):
        model = self.model()
        start = self.START * 1000 + 7 * 3_600_000
        previous = model.price("NVDA", start)
        for t in range(start + 1, start + 20_000):
            price = model.price("NVDA", t)
            self.assertLess(abs(price - previous), 0.12, t)
            previous = price

    def test_volume_stays_in_range_and_is_busier_at_the_open_than_midsession(self):
        model = self.model()
        self.assertTrue(all(1600 <= model.minute_volume("NVDA", m) <= 30000 for m in range(0, 3000, 7)))
        session = 390
        opening = [model.minute_volume("NVDA", d * session + 1 + k) for d in range(0, 8) for k in range(5)]
        middle = [model.minute_volume("NVDA", d * session + 190 + k) for d in range(0, 8) for k in range(5)]
        self.assertGreater(sum(opening), sum(middle))

    def test_the_live_simulation_runs_on_it_end_to_end(self):
        clock = Clock(self.START * 1000 + 30 * MINUTE_MS)
        sim = LiveSimulation(now_ms=clock, model="market_like")
        sim.securities = {"NVDA": sim.securities["NVDA"]}
        sim._closed = {"NVDA": {}}
        sim.pump()
        for _ in range(130):
            clock.ms += 500
            sim.pump()
        self.assertEqual(sim.model.name, "market_like")
        self.assertTrue(sim.closed_history("NVDA", "5m", 3))
        bar = sim.bar_now("NVDA", "1m")
        self.assertTrue(bar["low"] <= bar["open"] <= bar["high"] and bar["low"] <= bar["close"] <= bar["high"])


class RecordedCandleTests(unittest.TestCase):
    def record(self, store, model):
        sim, clock = make(10, store=store, only="NVDA", model=model)
        origin = sim.start_time * 1000
        sim.pump()
        while clock.ms < origin + 12 * MINUTE_MS + 100:
            clock.ms += 250
            sim.pump()
        return sim._minute("NVDA", 10), clock

    def test_candles_recorded_by_one_model_are_not_reused_by_another(self):
        store = InMemoryDocumentStore()
        recorded, clock = self.record(store, "bridged_noise")
        other = LiveSimulation(now_ms=clock, store=store, model="market_like")
        self.assertNotIn(10, other._closed["NVDA"])
        self.assertEqual(other._minute("NVDA", 10), other._analytic("NVDA", 10))  # its own estimate, not the old candle
        same = LiveSimulation(now_ms=clock, store=store, model="bridged_noise")
        self.assertEqual(same._minute("NVDA", 10), recorded)

    def test_untagged_candles_from_before_models_were_tagged_belong_to_the_original_generator(self):
        store = InMemoryDocumentStore()
        store.insert_one("sim_bars", {"_id": "NVDA:10", "symbol": "NVDA", "minute": 10, "o": 1.0, "h": 2.0, "l": 0.5, "c": 1.5, "v": 7})
        clock = Clock(TerminalSimulation.start_time * 1000 + 20 * MINUTE_MS)
        self.assertEqual(LiveSimulation(now_ms=clock, store=store, model="bridged_noise")._minute("NVDA", 10), (1.0, 2.0, 0.5, 1.5, 7))
        self.assertNotIn(10, LiveSimulation(now_ms=clock, store=store, model="market_like")._closed["NVDA"])


if __name__ == "__main__":
    unittest.main()
