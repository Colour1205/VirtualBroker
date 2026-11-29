import json
import tempfile
import time
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from threading import Thread

from backend.app.data_access.in_memory_document_store import InMemoryDocumentStore
from backend.app.data_access.sqlite_bar_archive import SqliteBarArchive
from backend.app.interface_adapters.market_data_providers.live_simulation import (
    CALENDAR, CHART_BARS, DAY_SECONDS, LONG_INTERVALS, LiveSimulation)
from backend.app.interface_adapters.market_data_providers.simulation_pregenerator import SimulationPregenerator
from backend.app.interface_adapters.market_data_providers.terminal_simulation import TerminalSimulation
from backend.server import Terminal, make_server
from test_stream_and_modes import SocketClient

START = TerminalSimulation.start_time
MINUTE_MS = 60_000


class Clock:
    def __init__(self, ms):
        self.ms = ms

    def __call__(self):
        return self.ms


class ArchiveCase(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.archive = SqliteBarArchive(Path(self.folder.name) / "bars.sqlite")
        self.clock = Clock(START * 1000 + 40 * 86_400_000 + 5 * 3_600_000 + 23 * MINUTE_MS)  # a mid-morning, 40 days in

    def tearDown(self):
        self.archive.close()
        self.folder.cleanup()

    def sim(self, **kwargs):
        sim = LiveSimulation(now_ms=self.clock, archive=self.archive, model="bridged_noise", **kwargs)
        sim.securities = {"NVDA": sim.securities["NVDA"], "AAPL": sim.securities["AAPL"]}
        sim._closed = {"NVDA": {}, "AAPL": {}}
        return sim

    def generator(self, sim, **kwargs):
        return SimulationPregenerator(sim, self.archive, lambda: list(sim.securities), start_delay=0, **kwargs)

    def drain(self, generator, limit=100_000):
        for _ in range(limit):
            if not generator.step():
                return
        self.fail("the pre-generator never finished")


class PartialHistoryTests(ArchiveCase):
    def test_with_an_archive_a_chart_shows_only_what_is_stored_and_never_waits_to_generate(self):
        sim = self.sim()
        started = time.perf_counter()
        bars = sim.chart("NVDA", "1h", count=300)
        self.assertLess(time.perf_counter() - started, 1.0)  # nothing was estimated on demand
        self.assertEqual(bars, [])  # nothing is stored or live yet

    def test_live_minutes_appear_at_once_and_stored_minutes_fill_in(self):
        sim = self.sim()
        sim.pump()
        now_bars = sim.chart("NVDA", "1m", count=300)
        self.assertEqual(len(now_bars), 1)  # just the minute in progress
        self.drain(self.generator(sim, minute_days=1, daily_days=0))
        self.assertGreater(len(sim.chart("NVDA", "1m", count=300)), 100)

    def test_stored_candles_take_precedence_over_estimates_and_exact_ticks_over_stored(self):
        sim = self.sim()
        minute = sim.tick - 5
        self.archive.store("NVDA", [{"time": START + 60 * minute, "open": 1.0, "high": 9.0, "low": 0.5, "close": 2.0, "volume": 7}], "1m")
        self.assertEqual(sim._minutes("NVDA", minute, minute, estimate=False), [(1.0, 9.0, 0.5, 2.0, 7)])
        sim._closed["NVDA"][minute] = (5.0, 6.0, 4.0, 5.5, 3)
        self.assertEqual(sim._minutes("NVDA", minute, minute, estimate=False), [(5.0, 6.0, 4.0, 5.5, 3)])

    def test_background_jobs_and_strategies_still_get_data_by_estimating(self):
        sim = self.sim()
        rows = sim.history_range("NVDA", "5m", sim.clock - 3600, sim.clock)
        self.assertTrue(rows)
        self.assertTrue(sim.closed_history("NVDA", "5m", 10))

    def test_without_an_archive_gaps_are_estimated_as_before(self):
        sim = LiveSimulation(now_ms=self.clock, model="bridged_noise")
        self.assertEqual(len(sim.chart("NVDA", "1h", count=24)), 24)


class PregeneratorTests(ArchiveCase):
    def test_it_fills_the_recent_minutes_and_days_and_is_idempotent(self):
        sim = self.sim()
        generator = self.generator(sim, minute_days=2, daily_days=30)
        self.drain(generator)
        completed = sim.completed_tick
        expected_today = completed - ((sim.clock // DAY_SECONDS) * DAY_SECONDS - START) // 60 + 1
        today_start = START + 60 * (((sim.clock // DAY_SECONDS) * DAY_SECONDS - START) // 60)
        self.assertEqual(self.archive.count("NVDA", "1m"), expected_today + 2 * 1440)
        self.assertEqual(len(self.archive.bars("NVDA", today_start, today_start + 86_400, "1m")), expected_today)
        self.assertEqual(self.archive.count("NVDA", "1d"), 30)
        self.assertEqual(self.archive.count("AAPL", "1m"), expected_today + 2 * 1440)
        self.assertEqual(generator.step(), 0)  # nothing left to do
        revision = sim.revision
        self.assertEqual(generator.step(), 0)
        self.assertEqual(sim.revision, revision)

    def test_a_new_minute_is_picked_up_on_the_next_pass(self):
        sim = self.sim()
        generator = self.generator(sim, minute_days=0, daily_days=0)
        self.drain(generator)
        before = self.archive.count("NVDA", "1m")
        self.clock.ms += 3 * MINUTE_MS
        self.drain(generator)
        self.assertEqual(self.archive.count("NVDA", "1m"), before + 3)

    def test_what_the_user_is_viewing_is_filled_first(self):
        sim = self.sim()
        generator = self.generator(sim, minute_days=3, daily_days=0)
        sim.chart("AAPL", "5m")  # the user switches to AAPL
        generator.step()
        self.assertGreater(self.archive.count("AAPL", "1m"), 0)
        self.assertEqual(self.archive.count("NVDA", "1m"), 0)
        sim.chart("NVDA", "1w")  # then asks for a long view of NVDA
        self.assertEqual(sim.interest["NVDA"][1], "1d")
        self.drain(self.generator(sim, minute_days=0, daily_days=10))
        self.assertGreater(self.archive.count("NVDA", "1d"), 0)

    def test_revision_moves_when_history_grows_so_open_charts_know_to_refresh(self):
        sim = self.sim()
        before = sim.revision
        self.generator(sim, minute_days=0, daily_days=0).step()
        self.assertGreater(sim.revision, before)

    def test_exact_live_minutes_are_stored_over_the_estimates(self):
        sim = self.sim()
        sim.pump()
        for _ in range(130):
            self.clock.ms += 500
            sim.pump()
        minute = sim.tick - 1
        stored = self.archive.bars("NVDA", START + 60 * minute, START + 60 * (minute + 1), "1m")
        self.assertEqual(len(stored), 1)
        self.assertEqual((stored[0]["open"], stored[0]["close"]), (sim._closed["NVDA"][minute][0], sim._closed["NVDA"][minute][3]))

    def test_the_thread_runs_and_stops(self):
        sim = self.sim()
        generator = self.generator(sim, minute_days=0, daily_days=0, idle_seconds=0.05)
        generator.start()
        deadline = time.time() + 5
        while self.archive.count("NVDA", "1m") == 0 and time.time() < deadline:
            time.sleep(0.02)
        generator.stop_event.set()
        generator.join(2)
        self.assertFalse(generator.is_alive())
        self.assertGreater(self.archive.count("NVDA", "1m"), 0)


class CandleSizeTests(ArchiveCase):
    def test_every_size_is_offered_with_a_sensible_default_span(self):
        sim = self.sim()
        for name in LONG_INTERVALS:
            self.assertIn(name, sim.intervals)
        self.assertEqual(set(CHART_BARS), set(sim.intervals))

    def test_four_hour_candles_open_on_the_utc_grid(self):
        sim = LiveSimulation(now_ms=self.clock, model="bridged_noise")
        bars = sim.chart("NVDA", "4h", count=20)
        self.assertTrue(all(b["time"] % 14_400 == 0 for b in bars))
        self.assertEqual(bars[-1]["time"], self.clock() // 1000 // 14_400 * 14_400)

    def test_calendar_candles_open_on_days_mondays_month_starts_and_year_starts(self):
        sim = LiveSimulation(now_ms=self.clock, model="bridged_noise")
        stamp = lambda b: datetime.fromtimestamp(b["time"], tz=timezone.utc)
        days = sim.chart("NVDA", "1d", count=10)
        self.assertTrue(all(b["time"] % DAY_SECONDS == 0 for b in days))
        self.assertEqual([b["time"] for b in days], sorted({b["time"] for b in days}))
        self.assertTrue(all(stamp(b).weekday() == 0 for b in sim.chart("NVDA", "1w", count=8)))
        self.assertTrue(all(stamp(b).day == 1 for b in sim.chart("NVDA", "1mo", count=8)))
        self.assertTrue(all((stamp(b).month, stamp(b).day) == (1, 1) for b in sim.chart("NVDA", "1y", count=3)))

    def test_a_longer_candle_covers_exactly_the_shorter_ones_inside_it(self):
        sim = LiveSimulation(now_ms=self.clock, model="bridged_noise")
        week = sim.chart("NVDA", "1w", count=3)[1]  # a finished week
        days = [d for d in sim.chart("NVDA", "1d", count=60) if week["time"] <= d["time"] < week["time"] + 7 * DAY_SECONDS]
        self.assertEqual(len(days), 7)
        self.assertEqual((week["open"], week["close"]), (days[0]["open"], days[-1]["close"]))
        self.assertEqual((week["high"], week["low"]), (max(d["high"] for d in days), min(d["low"] for d in days)))
        self.assertEqual(week["volume"], sum(d["volume"] for d in days))

    def test_the_newest_calendar_candle_matches_the_intraday_chart_for_today(self):
        sim = LiveSimulation(now_ms=self.clock, model="bridged_noise")
        today = sim.chart("NVDA", "1d", count=2)[-1]
        midnight = sim.clock // DAY_SECONDS * DAY_SECONDS
        minutes = sim.history_range("NVDA", "1m", midnight, sim.clock + 60)
        self.assertEqual(today["open"], minutes[0]["open"])
        self.assertEqual(today["high"], max(m["high"] for m in minutes))

    def test_closed_history_drops_the_forming_calendar_candle_and_long_ranges_are_refused(self):
        sim = LiveSimulation(now_ms=self.clock, model="bridged_noise")
        closed = sim.closed_history("NVDA", "1d", 5)
        self.assertEqual(len(closed), 5)
        self.assertLess(closed[-1]["time"], sim.chart("NVDA", "1d", count=1)[-1]["time"])
        with self.assertRaises(ValueError):
            sim.history_range("NVDA", "1d", 0, 10)


class StreamRefreshTests(unittest.TestCase):
    def test_an_open_chart_receives_history_again_as_it_is_generated(self):
        folder = tempfile.TemporaryDirectory()
        archive = SqliteBarArchive(Path(folder.name) / "bars.sqlite")
        clock = Clock(START * 1000 + 40 * 86_400_000 + 5 * 3_600_000 + 23 * MINUTE_MS)
        sim = LiveSimulation(now_ms=clock, archive=archive, model="bridged_noise")
        sim.securities = {"NVDA": sim.securities["NVDA"]}
        sim._closed = {"NVDA": {}}
        server = make_server(0, Terminal(InMemoryDocumentStore(), feed=sim))
        Thread(target=server.serve_forever, daemon=True).start()
        client = SocketClient(server.server_port)
        try:
            client.send({"type": "subscribe", "symbol": "NVDA", "interval": "5m"})
            first = client.until("snapshot")
            self.assertEqual(first["bars"], [])  # nothing yet, and that is fine
            generator = SimulationPregenerator(sim, archive, lambda: ["NVDA"], minute_days=1, daily_days=0, start_delay=0)
            while generator.step():
                pass
            second = client.until("snapshot")
            self.assertGreater(len(second["bars"]), 50)  # the history arrived without the user doing anything
        finally:
            client.close()
            server.shutdown()
            server.server_close()
            archive.close()
            folder.cleanup()


if __name__ == "__main__":
    unittest.main()
