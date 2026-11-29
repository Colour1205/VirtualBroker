"""Archive, aggregation, backfiller and archive-backed IBKR history. Everything is fake; no socket is opened."""
import sqlite3
import tempfile
import threading
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

from backend.app.data_access.sqlite_bar_archive import SqliteBarArchive
from backend.app.interface_adapters.market_data_providers.ibkr_market_feed import IbkrFeed
from backend.app.use_cases.candle_aggregation import aggregate
from backend.app.use_cases.history_backfiller import HistoryBackfiller
from test_ibkr import NOW, Base, FakeBar

DAY = 86_400
T = 1_800_000_000


def bar(stamp, price=100.0, volume=10):
    return {"time": stamp, "open": price, "high": price + 1, "low": price - 1, "close": price + .5, "volume": volume}


class ArchiveCase(unittest.TestCase):
    def make_archive(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        archive = SqliteBarArchive(self.folder / "deep" / "bars.sqlite")
        self.addCleanup(archive.close)  # runs before the folder is removed
        return archive


class SqliteBarArchiveTests(ArchiveCase):
    def test_store_is_an_idempotent_upsert(self):
        archive = self.make_archive()
        self.assertEqual(archive.store("AAPL", [bar(60), bar(120)]), 2)
        self.assertEqual(archive.store("AAPL", [bar(60, 50.0), bar(180)]), 2)
        self.assertEqual(archive.count("AAPL"), 3)
        self.assertEqual(archive.bars("AAPL", 0, 61)[0]["open"], 50.0)
        self.assertEqual(archive.store("AAPL", []), 0)

    def test_range_is_half_open_and_ordered(self):
        archive = self.make_archive()
        archive.store("AAPL", [bar(t) for t in (300, 60, 180, 120, 240)])
        self.assertEqual([b["time"] for b in archive.bars("AAPL", 120, 240)], [120, 180])
        self.assertEqual(set(archive.bars("AAPL", 0, 1000)[0]), {"time", "open", "high", "low", "close", "volume"})
        self.assertEqual(archive.bars("AAPL", 1000, 2000), [])
        self.assertEqual(archive.bars("MSFT", 0, 1000), [])

    def test_coverage_count_and_symbols(self):
        archive = self.make_archive()
        self.assertIsNone(archive.coverage("AAPL"))
        self.assertEqual((archive.count("AAPL"), archive.symbols()), (0, []))
        archive.store("MSFT", [bar(60)])
        archive.store("AAPL", [bar(600), bar(60), bar(300)])
        self.assertEqual(archive.coverage("AAPL"), (60, 600))
        self.assertEqual(archive.symbols(), ["AAPL", "MSFT"])

    def test_data_survives_reopening(self):
        archive = self.make_archive()
        archive.store("AAPL", [bar(60), bar(120)])
        archive.store("AAPL", [bar(DAY, 7.0)], "1d")
        archive.close()
        again = SqliteBarArchive(self.folder / "deep" / "bars.sqlite")
        self.addCleanup(again.close)
        self.assertEqual((again.count("AAPL"), again.coverage("AAPL")), (2, (60, 120)))
        self.assertEqual(again.count("AAPL", "1d"), 1)

    def test_one_minute_and_daily_rows_never_mix(self):
        archive = self.make_archive()
        archive.store("AAPL", [bar(60), bar(120)])
        archive.store("AAPL", [bar(60, 9.0), bar(DAY, 8.0)], "1d")
        archive.store("TSLA", [bar(DAY)], "1d")
        self.assertEqual([b["open"] for b in archive.bars("AAPL", 0, 10 * DAY)], [100.0, 100.0])
        self.assertEqual([(b["time"], b["open"]) for b in archive.bars("AAPL", 0, 10 * DAY, "1d")], [(60, 9.0), (DAY, 8.0)])
        self.assertEqual((archive.count("AAPL"), archive.count("AAPL", "1d")), (2, 2))
        self.assertEqual((archive.coverage("AAPL"), archive.coverage("AAPL", "1d")), ((60, 120), (60, DAY)))
        self.assertIsNone(archive.coverage("TSLA"))
        self.assertEqual((archive.symbols(), archive.symbols("1d")), (["AAPL"], ["AAPL", "TSLA"]))

    def test_unknown_interval_is_rejected(self):
        archive = self.make_archive()
        for call in (lambda: archive.store("A", [bar(60)], "7m"), lambda: archive.bars("A", 0, 1, "1w"),
                     lambda: archive.coverage("A", "x"), lambda: archive.count("A", ""), lambda: archive.symbols("1w")):
            with self.assertRaises(ValueError):
                call()

    def test_spans_record_what_was_fetched_even_when_it_held_no_candles(self):
        archive = self.make_archive()
        self.assertEqual(archive.missing("A", "1h", 0, 1000), [(0, 1000)])
        archive.mark("A", "1h", 100, 300)
        archive.mark("A", "1h", 300, 500)  # touching spans merge
        archive.mark("A", "1h", 700, 800)
        self.assertEqual(archive.missing("A", "1h", 0, 1000), [(0, 100), (500, 700), (800, 1000)])
        self.assertEqual(archive.missing("A", "1h", 150, 450), [])
        archive.mark("A", "1h", 0, 1000)
        self.assertEqual(archive.missing("A", "1h", 0, 2000), [(1000, 2000)])
        self.assertEqual(archive.missing("A", "5m", 0, 10), [(0, 10)])  # per interval
        self.assertEqual(archive.missing("B", "1h", 0, 10), [(0, 10)])  # per symbol

    def test_concurrent_writers(self):
        archive = self.make_archive()

        def write(index):
            for chunk in range(5):
                archive.store("AAPL", [bar(60 * (chunk * 100 + i)) for i in range(100)])  # all writers overlap
                archive.store(f"S{index}", [bar(60 * i) for i in range(100)])
                archive.bars("AAPL", 0, 10**6)
        threads = [threading.Thread(target=write, args=(i,)) for i in range(6)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(archive.count("AAPL"), 500)
        self.assertEqual(len(archive.symbols()), 7)
        self.assertEqual(archive.count("S3"), 100)

    def test_invalid_input_is_rejected_and_nothing_is_written(self):
        archive = self.make_archive()
        bad = [bar(60.5), bar(True), bar(60, float("nan")), bar(60, float("inf")), bar(60, -1.0), bar(60, 0.0),
               {"time": 60, "open": 1}, bar(60, volume=-1), bar(60, volume=float("nan")), {"open": 1, "high": 1, "low": 1, "close": 1}]
        for item in bad:
            with self.subTest(item=item), self.assertRaises(ValueError):
                archive.store("AAPL", [bar(120), item])
        self.assertEqual(archive.count("AAPL"), 0)


class AggregateTests(unittest.TestCase):
    def minutes(self, start, count, base=100.0):
        return [{"time": start + 60 * i, "open": base + i, "high": base + i + 2, "low": base + i - 2,
                 "close": base + i + .5, "volume": 10 + i} for i in range(count)]

    def test_step_one_returns_a_copy(self):
        source = self.minutes(T, 3)
        result = aggregate(source, 1)
        self.assertEqual(result, source)
        result[0]["close"] = -1
        self.assertNotEqual(source[0]["close"], -1)

    def test_ohlcv_of_a_five_minute_bucket(self):
        rows = self.minutes(T, 5)
        (candle,) = aggregate(rows, 5)
        self.assertEqual(candle, {"time": T, "open": 100.0, "high": 106.0, "low": 98.0, "close": 104.5, "volume": 60})

    def test_alignment_to_the_epoch_for_each_size(self):
        start = T + 7 * 60  # not aligned to anything
        rows = self.minutes(start, 150)
        for step in (5, 15, 30, 60):
            with self.subTest(step=step):
                result = aggregate(rows, step)
                self.assertTrue(all(c["time"] % (step * 60) == 0 for c in result))
                self.assertEqual(result[0]["time"], start - start % (step * 60))
                self.assertEqual(result[0]["open"], rows[0]["open"])
                self.assertEqual(sum(c["volume"] for c in result), sum(r["volume"] for r in rows))

    def test_until_drops_unfinished_buckets(self):
        rows = self.minutes(T, 12)  # T is aligned: buckets at T, T+300, T+600 (only 2 minutes of the last)
        self.assertEqual([c["time"] for c in aggregate(rows, 5)], [T, T + 300, T + 600])
        self.assertEqual([c["time"] for c in aggregate(rows, 5, until=T + 900)], [T, T + 300, T + 600])
        self.assertEqual([c["time"] for c in aggregate(rows, 5, until=T + 899)], [T, T + 300])
        self.assertEqual([c["time"] for c in aggregate(rows, 1, until=T + 60 * 5)], [T + 60 * i for i in range(5)])

    def test_gaps_simply_skip_buckets_and_unsorted_input_is_fine(self):
        rows = self.minutes(T, 2) + self.minutes(T + 3600, 2)
        result = aggregate(list(reversed(rows)), 15)
        self.assertEqual([c["time"] for c in result], [T, T + 3600])
        self.assertEqual(result[0]["close"], rows[1]["close"])
        self.assertEqual(aggregate([], 5), [])
        with self.assertRaises(ValueError):
            aggregate(rows, 0)


class FakeSource:
    """Hourly candles inside [data_from, data_to); can fail on demand. Records every request."""

    def __init__(self, data_from, data_to=T, head="same", limit_days=None):
        self.data_from, self.data_to = data_from, data_to
        self.head = data_from if head == "same" else head
        self.limit_days, self.calls, self.fail = limit_days, [], None

    def head_timestamp(self, symbol):
        self.calls.append(("head", symbol))
        if isinstance(self.fail, Exception):
            raise self.fail
        return self.head

    def fetch_minutes(self, symbol, begin, end):
        self.calls.append((symbol, begin, end))
        if isinstance(self.fail, Exception):
            raise self.fail
        if self.limit_days is not None and end - begin > self.limit_days * DAY:
            raise ValueError("too much data requested")
        first = max(begin, self.data_from)
        first += -first % 3600
        return [bar(t) for t in range(first, min(end, self.data_to), 3600)]

    def requests(self):
        return [c for c in self.calls if c[0] != "head"]


class Clock:
    def __init__(self, value=T):
        self.value = value

    def __call__(self):
        return self.value


class HistoryBackfillerTests(ArchiveCase):
    def make(self, source, symbols=("AAPL",), **kwargs):
        archive = self.make_archive()
        self.clock = Clock()
        names = list(symbols)
        self.backfiller = HistoryBackfiller(source, archive, lambda: names, now=self.clock, **kwargs)
        return archive, self.backfiller

    def test_forward_fill_comes_first_then_backward_until_the_head(self):
        source = FakeSource(T - 20 * DAY)
        archive, filler = self.make(source)
        self.assertEqual(filler.status()["AAPL"]["state"], "queued")
        first = filler.step()
        self.assertEqual((first["action"], first["symbol"], source.calls[0]), ("forward", "AAPL", ("AAPL", T - 7 * DAY, T)))
        self.assertEqual(filler.status()["AAPL"]["state"], "running")
        self.assertEqual(filler.step()["action"], "head")  # the head is looked up once and cached
        second = filler.step()
        self.assertEqual((second["action"], source.calls[-1][1:]), ("backward", (T - 14 * DAY, T - 7 * DAY)))
        third = filler.step()
        self.assertEqual((third["action"], source.calls[-1][1:]), ("backward", (T - 20 * DAY, T - 14 * DAY)))
        self.assertEqual(filler.status()["AAPL"]["state"], "complete")
        self.assertEqual(filler.step(), {"action": "idle"})
        self.assertEqual(len(source.requests()), 3)
        self.assertEqual(len([c for c in source.calls if c[0] == "head"]), 1)
        status = filler.status()["AAPL"]
        self.assertEqual((status["first"], status["last"], status["error"]), (T - 20 * DAY, T - 3600, None))
        self.assertEqual(status["bars"], archive.count("AAPL"))
        self.assertEqual(set(status), {"first", "last", "bars", "state", "error"})

    def test_the_forming_minute_is_never_stored(self):
        source = FakeSource(T - DAY)
        source.fetch_minutes = lambda s, b, e: [bar(T - 120), bar(T - 60), bar(T)]
        archive, filler = self.make(source)
        self.clock.value = T + 30
        filler.step()
        self.assertEqual([b["time"] for b in archive.bars("AAPL", 0, 2 * T)], [T - 120, T - 60])

    def test_a_gap_larger_than_a_chunk_is_filled_forward_before_going_back(self):
        archive, filler = self.make(FakeSource(T - 30 * DAY, T + 20 * DAY))
        archive.store("AAPL", [bar(T - 20 * DAY)])
        self.clock.value = T - 20 * DAY + 3600 + 8 * DAY  # a gap of more than 7 days
        step = filler.step()
        self.assertEqual(step["action"], "forward")
        self.assertEqual(filler.step()["action"], "head")  # gap now within one chunk -> backward next
        self.assertEqual(filler.step()["action"], "backward")

    def test_a_refused_request_halves_the_chunk_and_the_size_is_remembered(self):
        source = FakeSource(T - 40 * DAY, limit_days=2)
        _, filler = self.make(source)
        self.assertEqual(filler.step()["action"], "error")
        self.assertEqual(filler.step()["action"], "error")  # 7 -> 3 days -> 1 day
        self.assertEqual([c[2] - c[1] for c in source.requests()], [7 * DAY, 3 * DAY])
        self.assertEqual(filler.step()["action"], "forward")  # 1 day works
        self.assertEqual(source.requests()[-1][2] - source.requests()[-1][1], DAY)
        self.assertIsNone(filler.status()["AAPL"]["error"])
        filler.step()  # head
        filler.step()
        self.assertEqual(source.requests()[-1][2] - source.requests()[-1][1], DAY)  # remembered, not 7 days again

    def test_the_chunk_grows_back_after_successes(self):
        source = FakeSource(T - 400 * DAY, limit_days=2)
        _, filler = self.make(source)
        for _ in range(2):
            filler.step()
        for _ in range(8):
            filler.step()
        spans = [c[2] - c[1] for c in source.requests()]
        self.assertGreater(spans[-1], DAY)
        self.assertIn(DAY, spans)

    def test_a_chunk_refused_at_the_minimum_becomes_an_error_and_is_retried_later(self):
        source = FakeSource(T - 40 * DAY)
        source.fail = ValueError("no permission")
        _, filler = self.make(source, first_chunk_days=2)
        filler.step()
        filler.step()
        status = filler.status()["AAPL"]
        self.assertEqual((status["state"], status["error"]), ("error", "no permission"))
        self.assertEqual(filler.step(), {"action": "idle"})  # backing off, no request
        source.fail = None
        self.clock.value += 600
        self.assertEqual(filler.step()["action"], "forward")
        self.assertEqual(filler.status()["AAPL"]["state"], "running")

    def test_an_unexpected_error_is_recorded_not_raised(self):
        source = FakeSource(T - DAY)
        source.fail = RuntimeError("boom")
        _, filler = self.make(source)
        self.assertEqual(filler.step()["action"], "error")
        self.assertEqual(filler.status()["AAPL"]["error"], "RuntimeError: boom")

    def test_complete_after_three_empty_chunks_when_the_head_is_unknown(self):
        source = FakeSource(T - 8 * DAY, head=None)
        _, filler = self.make(source)
        actions = [filler.step()["action"] for _ in range(6)]
        self.assertEqual(actions, ["forward", "head", "backward", "backward", "backward", "backward"])
        self.assertEqual(filler.status()["AAPL"]["state"], "complete")
        self.assertEqual(filler.step(), {"action": "idle"})
        ends = [c[2] for c in source.requests()]
        self.assertEqual(ends, sorted(ends, reverse=True)[:1] + sorted(ends, reverse=True)[1:])  # always moving back
        self.assertEqual(len(set(source.requests())), len(source.requests()))  # never asks the same window twice

    def test_empty_stretches_before_a_known_head_do_not_end_the_backfill(self):
        source = FakeSource(T - 60 * DAY, data_to=T - 40 * DAY)  # a long closed stretch right before now
        _, filler = self.make(source)
        for _ in range(4):
            filler.step()
        self.assertEqual(filler.status()["AAPL"]["state"], "running")

    def test_a_market_that_was_closed_all_week_does_not_repeat_the_first_window(self):
        source = FakeSource(T - 60 * DAY, data_to=T - 30 * DAY)
        _, filler = self.make(source)
        filler.step()
        filler.step()
        filler.step()
        windows = [c[1:] for c in source.requests()]
        self.assertEqual(windows, [(T - 7 * DAY, T), (T - 14 * DAY, T - 7 * DAY)])

    def test_symbols_take_turns(self):
        source = FakeSource(T - 20 * DAY)
        _, filler = self.make(source, symbols=("AAPL", "MSFT", "NVDA"))
        order = [(filler.step()["symbol"]) for _ in range(6)]
        self.assertEqual(order, ["AAPL", "MSFT", "NVDA", "AAPL", "MSFT", "NVDA"])
        self.assertEqual({s["state"] for s in filler.status().values()}, {"running"})

    def test_a_new_symbol_is_picked_up_and_finished_ones_are_skipped(self):
        source = FakeSource(T - 5 * DAY)
        archive, filler = self.make(source, symbols=("AAPL",))
        while filler.step()["action"] != "idle":
            pass
        self.assertEqual(filler.status()["AAPL"]["state"], "complete")
        filler.symbols = lambda: ["AAPL", "MSFT"]
        self.assertEqual(filler.step()["symbol"], "MSFT")
        self.assertEqual(set(filler.status()), {"AAPL", "MSFT"})

    def test_a_lost_connection_pauses_everything_then_resumes(self):
        source = FakeSource(T - 20 * DAY)
        source.fail = ConnectionError("TWS is not connected")
        _, filler = self.make(source, symbols=("AAPL", "MSFT"))
        self.assertEqual(filler.step()["action"], "wait")
        calls = len(source.calls)
        self.assertEqual(filler.step()["action"], "wait")
        self.assertEqual(len(source.calls), calls)
        self.assertEqual(filler.status()["AAPL"]["state"], "running")
        self.assertIsNone(filler.status()["AAPL"]["error"])
        source.fail = None
        self.clock.value += 61
        self.assertEqual(filler.step()["action"], "forward")

    def test_it_waits_while_the_chart_is_busy(self):
        source = FakeSource(T - 20 * DAY)
        idle = [False]
        _, filler = self.make(source, idle_check=lambda: idle[0])
        self.assertEqual(filler.step(), {"action": "wait", "reason": "busy"})
        self.assertEqual(source.calls, [])
        idle[0] = True
        self.assertEqual(filler.step()["action"], "forward")

    def test_the_thread_runs_and_stops_on_the_stop_event(self):
        source = FakeSource(T - 20 * DAY)
        archive = self.make_archive()
        filler = HistoryBackfiller(source, archive, lambda: ["AAPL"], now=Clock(), request_seconds=0.001)
        self.assertTrue(filler.daemon)
        filler.start()
        deadline = time.time() + 5
        while time.time() < deadline and len(source.requests()) < 3:
            time.sleep(0.005)
        filler.stop_event.set()
        filler.join(5)
        self.assertFalse(filler.is_alive())
        self.assertGreaterEqual(len(source.requests()), 3)
        with self.assertRaises(sqlite3.ProgrammingError):  # the archive is released when the thread ends
            archive.count("AAPL")

    def test_the_thread_survives_a_failing_source(self):
        source = FakeSource(T - 20 * DAY)
        source.fail = RuntimeError("boom")
        archive = self.make_archive()
        filler = HistoryBackfiller(source, archive, lambda: 1 / 0, now=Clock(), request_seconds=0.001)
        filler.start()
        time.sleep(0.05)
        self.assertTrue(filler.is_alive())
        filler.stop_event.set()
        filler.join(5)
        self.assertFalse(filler.is_alive())


def minute_bars(start, count):
    return [FakeBar(start + 60 * i, 100 + i % 7) for i in range(count)]


class ArchivedHistoryRangeTests(Base):
    def setUp(self):
        super().setUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.archive = SqliteBarArchive(Path(folder.name) / "bars.sqlite")
        self.addCleanup(self.archive.close)
        gateway = self.gateway()
        gateway.start()
        self.feed = IbkrFeed(gateway, self.store, self.module, archive=self.archive)
        self.feed.now = lambda: NOW
        self.feed.pause = lambda seconds: None
        self.base = (NOW // 60) * 60  # the minute that is still forming

    def test_first_call_fetches_and_stores_second_call_is_free(self):
        start = (self.base - 3600) // 300 * 300
        self.ib.history_results = [[FakeBar(start + 300 * i, 100 + i) for i in range(13)]]  # the last one is still forming
        first = self.feed.history_range("AAPL", "5m", start, self.base + 60)
        self.assertEqual(len(self.ib.history_calls), 1)
        self.assertEqual(self.ib.history_calls[0][1]["barSizeSetting"], "5 mins")  # IBKR's own 5-minute candles, not 300 minutes
        self.assertTrue(all(b["time"] + 300 <= NOW and b["time"] % 300 == 0 for b in first))
        self.assertEqual(self.archive.count("AAPL", "5m"), len(first))  # saved as they came
        self.assertEqual(self.archive.missing("AAPL", "5m", start, start + 600), [])
        again = self.feed.history_range("AAPL", "5m", start, self.base + 60)
        self.assertEqual(len(self.ib.history_calls), 1)
        self.assertEqual(again, first)

    def test_saved_one_minute_candles_build_larger_sizes_without_asking(self):
        start = self.base - 3600
        self.archive.store("AAPL", [{"time": t, "open": 1.0, "high": 2.0, "low": 0.5, "close": 1.5, "volume": 5}
                                    for t in range(start, self.base, 60)])
        self.feed._probed["AAPL"] = [start, NOW]
        for size in ("5m", "15m", "1h"):
            self.assertTrue(self.feed.history_range("AAPL", size, start, self.base))
        self.assertEqual(self.ib.history_calls, [])

    def test_extending_the_range_fetches_only_the_new_edge(self):
        start = (self.base - 3600) // 300 * 300
        self.ib.history_results = [[FakeBar(start + 300 * i, 100) for i in range(12)]]
        self.feed.history_range("AAPL", "5m", start, self.base)
        earlier = start - 1800
        self.ib.history_results = [[FakeBar(earlier + 300 * i, 100) for i in range(6)]]
        bars = self.feed.history_range("AAPL", "5m", earlier, self.base)
        self.assertEqual(len(self.ib.history_calls), 2)
        end = self.ib.history_calls[1][1]["endDateTime"]
        self.assertEqual(end, datetime.fromtimestamp(start, tz=timezone.utc))  # only up to the first saved candle
        self.assertEqual((bars[0]["time"], len(bars)), (earlier, 18))
        self.feed.now = lambda: NOW + 600
        self.ib.history_results = [[FakeBar(start + 3600 + 300 * i, 100) for i in range(3)]]
        self.feed.history_range("AAPL", "5m", earlier, self.base + 600)
        self.assertEqual(len(self.ib.history_calls), 3)  # only the stretch after the last saved candle was asked for

    def test_every_fetched_chart_candle_is_saved_and_later_loads_ask_only_for_the_tail(self):
        from backend.app.interface_adapters.market_data_providers.ibkr_market_feed import history_duration
        start = (self.base - 7200) // 3600 * 3600
        self.ib.history_results = [[FakeBar(start - 3600 * (5 - i), 100 + i) for i in range(6)]]
        first = self.feed.history("AAPL", "1h", 6)
        self.assertEqual(self.archive.count("AAPL", "1h"), len([b for b in first if b["time"] + 3600 <= NOW]))
        later = IbkrFeed(self.feed.gateway, self.store, self.module, archive=self.archive)  # a restart
        later.now = lambda: NOW
        self.ib.history_calls.clear()
        self.ib.history_results = [[FakeBar(start - 3600, 105), FakeBar(start, 106)]]
        self.assertEqual(len(later.history("AAPL", "1h", 6)), len(first))
        self.assertEqual(len(self.ib.history_calls), 1)
        self.assertEqual(self.ib.history_calls[0][1]["durationStr"], history_duration(3, 60))  # a few candles, not six

    def test_a_range_that_is_already_archived_needs_no_ibkr_at_all(self):
        start = self.base - 1200
        self.archive.store("AAPL", [{"time": t, "open": 1.0, "high": 2.0, "low": 0.5, "close": 1.5, "volume": 5}
                                    for t in range(self.base - 3600, self.base, 60)])
        self.feed._probed["AAPL"] = [self.base - 3600, NOW]
        bars = self.feed.history_range("AAPL", "5m", start, self.base)
        self.assertEqual((self.ib.history_calls, len(bars)), ([], 4))

    def test_an_empty_answer_is_a_plain_error_and_nothing_is_stored(self):
        self.ib.history_results = [[], []]
        with self.assertRaisesRegex(ValueError, "No historical data"):
            self.feed.history_range("AAPL", "5m", self.base - 3600, self.base)
        self.assertIsNone(self.archive.coverage("AAPL"))

    def test_without_an_archive_nothing_changes(self):
        gateway = self.gateway()
        gateway.start()
        plain = IbkrFeed(gateway, self.store, self.module)
        plain.now = lambda: NOW
        self.assertIsNone(plain.archive)
        self.ib.history_results = [minute_bars(self.base - 600, 5)]
        self.assertEqual(len(plain.history_range("AAPL", "1m", self.base - 600, self.base)), 5)
        self.assertEqual(plain.symbols[:2], ["NVDA", "AAPL"])

    def test_head_timestamp_accepts_datetimes_numbers_and_nothing(self):
        seen = []

        def head(contract, **kwargs):
            seen.append((contract.symbol, kwargs))
            return self.answer
        self.ib.reqHeadTimeStamp = head
        cases = [(datetime(2020, 1, 2, 3, 4, 5, tzinfo=timezone.utc), 1577934245), (datetime(2020, 1, 2, 3, 4, 5), 1577934245),
                 (1577934245, 1577934245), ("1577934245", 1577934245), ("", None), (None, None), ([], None),
                 ([datetime(2020, 1, 2, 3, 4, 5, tzinfo=timezone.utc)], 1577934245), ("garbage", None), (0, None)]
        for answer, expected in cases:
            with self.subTest(answer=answer):
                self.answer = answer
                self.assertEqual(self.feed.head_timestamp("aapl"), expected)
        self.assertEqual(seen[0], ("AAPL", {"whatToShow": "TRADES", "useRTH": False, "formatDate": 2}))
        with self.assertRaises(ValueError):
            self.feed.head_timestamp("bad symbol")
        with self.assertRaisesRegex(ValueError, "Unknown symbol"):
            self.feed.head_timestamp("NOPE")

    def test_fetch_minutes_is_one_request_trimmed_to_the_window(self):
        self.ib.history_results = [minute_bars(self.base - 600, 12)]
        rows = self.feed.fetch_minutes("AAPL", self.base - 300, self.base)
        self.assertEqual(len(self.ib.history_calls), 1)
        self.assertEqual([r["time"] for r in rows], [self.base - 300 + 60 * i for i in range(5)])
        self.assertEqual(self.feed.fetch_minutes("AAPL", self.base, self.base), [])
        self.assertEqual(len(self.ib.history_calls), 1)


if __name__ == "__main__":
    unittest.main()
