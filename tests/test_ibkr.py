"""IBKR adapter tests. Everything runs against a hand-written fake ib module; no socket is ever opened."""
import threading
import time
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace

from backend.app.data_access.in_memory_document_store import InMemoryDocumentStore
from backend.app.domain.value_objects.money import Money
from backend.app.domain.value_objects.order_status import OrderStatus
from backend.app.interface_adapters.brokers.ibkr_gateway import IbkrGateway
from backend.app.interface_adapters.brokers.ibkr_live_broker import LiveBroker
from backend.app.interface_adapters.market_data_providers.ibkr_market_feed import IbkrFeed, history_duration

NAN = float("nan")
NOW = 1_800_000_000 + 30  # 30 s into a minute


class Contract(SimpleNamespace):
    pass


class FakeTicker:
    def __init__(self, contract):
        self.contract, self.last, self.bid, self.ask, self.close = contract, NAN, NAN, NAN, NAN


class FakeStatus:
    def __init__(self):
        self.status, self.filled, self.remaining, self.avgFillPrice = "PendingSubmit", 0, 0, 0.0


class FakeTrade:
    def __init__(self, contract, order):
        self.contract, self.order, self.orderStatus = contract, order, FakeStatus()
        self.fills, self.log = [], []


class FakeBar:
    def __init__(self, stamp, price):
        self.date = datetime.fromtimestamp(stamp, tz=timezone.utc)
        self.open, self.high, self.low, self.close, self.volume = price, price + 1, price - 1, price + .5, 100


def fake_order(kind):
    def build(*args):
        return SimpleNamespace(kind=kind, args=args, orderId=0, permId=0, account="", clientId=17)
    return build


class FakeIB:
    def __init__(self):
        self.connect_error = None
        self.connect_args = None
        self.connected = False
        self.accounts = ["DU123"]
        self.known = {"AAPL", "NVDA", "MSFT", "AMD", "AMZN", "GOOGL", "META", "TSLA", "JPM", "DIS", "SPY", "ZZZ"}
        self.tickers = {}
        self.tick_values = {}
        self.history_calls = []
        self.history_results = []
        self.history_step = 300
        self.matches = []
        self.qualify_calls = 0
        self.placed = []
        self.on_place = None
        self.on_cancel = None
        self.cancelled = []
        self.trade_list = []
        self.position_rows = []
        self.account_rows = []
        self.req_id = 100
        self.sleeps = 0
        self.client = SimpleNamespace(getReqId=self._req_id, clientId=17)

    def _req_id(self):
        self.req_id += 1
        return self.req_id

    def connect(self, host, port, clientId=0, readonly=False, timeout=4):
        self.connect_args = (host, port, clientId, readonly, timeout)
        if self.connect_error:
            raise self.connect_error
        self.connected = True

    def disconnect(self):
        self.connected = False

    def isConnected(self):
        return self.connected

    def sleep(self, secs=0):
        self.sleeps += 1
        time.sleep(0.0005)  # yield to other threads without waiting for real
        return True

    def reqMarketDataType(self, kind):
        self.market_data_type = kind

    def managedAccounts(self):
        return list(self.accounts)

    def qualifyContracts(self, *contracts):
        self.qualify_calls += 1
        out = []
        for contract in contracts:
            if contract.symbol in self.known:
                contract.conId = 1000 + len(contract.symbol)
                contract.primaryExchange = "NASDAQ"
                out.append(contract)
        return out

    def reqMktData(self, contract, generic="", snapshot=False, regulatory=False):
        ticker = FakeTicker(contract)
        for key, value in self.tick_values.get(contract.symbol, {}).items():
            setattr(ticker, key, value)
        self.tickers[contract.symbol] = ticker
        return ticker

    def reqHistoricalData(self, contract, **kwargs):
        self.history_calls.append((contract.symbol, kwargs))
        if self.history_results:
            result = self.history_results.pop(0)
            if isinstance(result, Exception):
                raise result
            return result
        base = (NOW // 60) * 60
        return [FakeBar(base - self.history_step * i, 100 + i) for i in range(31, -1, -1)]

    def reqMatchingSymbols(self, pattern):
        return self.matches

    def placeOrder(self, contract, order):
        self.placed.append((contract, order))
        trade = FakeTrade(contract, order)
        trade.orderStatus.status = "Submitted"
        self.trade_list.append(trade)
        if self.on_place:
            self.on_place(trade)
        return trade

    def cancelOrder(self, order):
        self.cancelled.append(order)
        if self.on_cancel:
            self.on_cancel(next(t for t in self.trade_list if t.order is order))

    def trades(self):
        return list(self.trade_list)

    def positions(self):
        return list(self.position_rows)

    def accountValues(self, account=""):
        return list(self.account_rows)


def make_module(ib):
    return SimpleNamespace(
        IB=lambda: ib,
        Stock=lambda symbol, exchange, currency: Contract(symbol=symbol, exchange=exchange, currency=currency,
                                                          secType="STK", conId=0, primaryExchange=""),
        MarketOrder=fake_order("market"), LimitOrder=fake_order("limit"),
        StopOrder=fake_order("stop"), StopLimitOrder=fake_order("stop_limit"),
    )


def fill(price):
    def run(trade):
        trade.orderStatus.status, trade.orderStatus.filled = "Filled", trade.order.args[1]
        trade.orderStatus.avgFillPrice = price
        trade.fills.append(SimpleNamespace(time=datetime.fromtimestamp(1_800_000_001, tz=timezone.utc)))
    return run


def reject(message):
    def run(trade):
        trade.orderStatus.status = "Cancelled"
        trade.log.append(SimpleNamespace(message=message))
    return run


class Base(unittest.TestCase):
    def setUp(self):
        self.ib = FakeIB()
        self.module = make_module(self.ib)
        self.store = InMemoryDocumentStore()
        self.gateways = []

    def tearDown(self):
        for gateway in self.gateways:
            gateway.stop()

    def gateway(self, **kwargs):
        gateway = IbkrGateway(module=self.module, **kwargs)
        self.gateways.append(gateway)
        return gateway

    def feed(self, readonly=True):
        gateway = self.gateway(readonly=readonly)
        gateway.start()
        feed = IbkrFeed(gateway, self.store, self.module)
        feed.now = lambda: NOW
        return gateway, feed


class GatewayTests(Base):
    def test_start_connects_with_settings_and_exposes_account(self):
        gateway = self.gateway(port=7497, client_id=5, readonly=False, market_data_type=1, connect_timeout=3)
        self.assertFalse(gateway.connected)
        gateway.start()
        self.assertTrue(gateway.connected)
        self.assertEqual(self.ib.connect_args, ("127.0.0.1", 7497, 5, False, 3))
        self.assertEqual(self.ib.market_data_type, 1)
        self.assertEqual(gateway.account_id, "DU123")
        self.assertFalse(gateway.readonly)

    def test_connection_failures_explain_the_likely_cause(self):
        cases = [(ConnectionRefusedError(), "running and logged in"), (TimeoutError(), "client id 17"),
                 (ConnectionError("Peer closed connection"), "already be in use"), (OSError("boom"), "boom")]
        for error, hint in cases:
            with self.subTest(error=error):
                self.ib.connect_error = error
                gateway = self.gateway()
                with self.assertRaises(ConnectionError) as caught:
                    gateway.start()
                self.assertIn(hint, str(caught.exception))
                self.assertFalse(gateway.connected)

    def test_call_runs_on_one_ib_thread_and_returns_or_raises(self):
        gateway = self.gateway()
        gateway.start()
        names = {gateway.call(lambda ib: threading.current_thread().name) for _ in range(3)}
        self.assertEqual(names, {"ibkr-gateway"})
        self.assertEqual(gateway.call(lambda ib: ib.managedAccounts()), ["DU123"])
        with self.assertRaises(KeyError):
            gateway.call(lambda ib: {}["missing"])

    def test_call_requires_a_connection(self):
        gateway = self.gateway()
        with self.assertRaisesRegex(ConnectionError, "TWS is not connected"):
            gateway.call(lambda ib: 1)
        gateway.start()
        gateway.stop()
        with self.assertRaisesRegex(ConnectionError, "TWS is not connected"):
            gateway.call(lambda ib: 1)

    def test_call_times_out_and_skips_abandoned_work(self):
        gateway = self.gateway()
        gateway.start()
        release, ran = threading.Event(), []
        blocker = threading.Thread(target=lambda: gateway.call(lambda ib: release.wait(5), timeout=5))
        blocker.start()
        time.sleep(0.05)
        with self.assertRaisesRegex(ConnectionError, "did not answer"):
            gateway.call(lambda ib: ran.append(1), timeout=0.05)
        release.set()
        blocker.join()
        gateway.call(lambda ib: None)
        self.assertEqual(ran, [])

    def test_losing_the_connection_fails_calls_and_marks_disconnected(self):
        gateway = self.gateway()
        gateway.start()
        self.ib.connected = False
        for _ in range(200):
            if not gateway.connected:
                break
            time.sleep(0.005)
        self.assertFalse(gateway.connected)
        for _ in range(200):  # the thread is on its way out; the next request then connects again by itself
            if gateway._thread is None or not gateway._thread.is_alive():
                break
            time.sleep(0.005)
        self.assertEqual(gateway.call(lambda ib: 1), 1)
        self.assertTrue(gateway.connected)

    def test_a_stopped_gateway_does_not_reconnect(self):
        gateway = self.gateway()
        gateway.start()
        gateway.stop()
        with self.assertRaises(ConnectionError):
            gateway.call(lambda ib: 1)

    def test_stop_disconnects_and_ends_the_thread(self):
        gateway = self.gateway()
        gateway.start()
        thread = gateway._thread
        gateway.stop()
        self.assertFalse(self.ib.connected)
        self.assertFalse(thread.is_alive())


class FeedTests(Base):
    def test_junk_symbols_are_rejected_before_any_ib_call(self):
        gateway, feed = self.feed()
        before = self.ib.qualify_calls
        for junk in ("", "aapl; drop", "1ABC", "A" * 11, "BRK B", None, 5, "../x"):
            self.assertNotIn(junk, feed.securities)
            with self.assertRaises(ValueError):
                feed.get_live_quote(junk)
        self.assertEqual(self.ib.qualify_calls, before)
        self.assertEqual(self.ib.history_calls, [])

    def test_securities_qualify_lazily_and_cache_both_ways(self):
        gateway, feed = self.feed()
        self.assertIn("AAPL", feed.securities)
        self.assertIn("AAPL", feed.securities)
        self.assertEqual(self.ib.qualify_calls, 1)
        security = feed.securities["AAPL"]
        self.assertEqual((security.symbol, security.name, security.exchange, security.asset_class,
                          security.currency, security.tradable, security.source),
                         ("AAPL", "Apple", "NASDAQ", "equity", "USD", True, "ibkr"))
        self.assertNotIn("NOPE", feed.securities)
        self.assertNotIn("NOPE", feed.securities)
        self.assertEqual(self.ib.qualify_calls, 2)
        with self.assertRaises(KeyError):
            feed.securities["NOPE"]
        feed.now = lambda: NOW + 61
        self.ib.known.add("NOPE")
        self.assertIn("NOPE", feed.securities)
        self.assertEqual({s.symbol for s in feed.securities.values()}, {"AAPL", "NOPE"})

    def test_clock_and_tick_follow_wall_time(self):
        _, feed = self.feed()
        self.assertEqual(feed.clock, NOW)
        self.assertEqual(feed.tick, NOW // 60 - 1)
        self.assertLess(abs(feed.start_time - time.time()), 5)
        self.assertEqual(feed.intervals["1h"], 60)

    def test_quote_prefers_last_and_ignores_nan(self):
        _, feed = self.feed()
        self.ib.tick_values["AAPL"] = {"last": 101.5, "bid": 101.4, "ask": 101.6}
        quote = feed.get_live_quote("AAPL")
        self.assertEqual((quote.last, quote.bid, quote.ask, quote.source), (Money("101.5"), Money("101.4"),
                                                                            Money("101.6"), "ibkr"))
        self.ib.tick_values["NVDA"] = {"last": NAN, "bid": 10.0, "ask": 10.2}
        self.assertEqual(feed.get_live_quote("NVDA").last, Money("10.1"))
        self.ib.tick_values["MSFT"] = {"last": NAN, "bid": -1.0, "ask": NAN, "close": 300.0}
        quote = feed.get_live_quote("MSFT")
        self.assertEqual(quote.last, Money(300))
        self.assertIsNone(quote.bid)

    def test_crossed_book_is_not_used_for_bid_ask(self):
        _, feed = self.feed()
        self.ib.tick_values["AAPL"] = {"last": 50.0, "bid": 51.0, "ask": 50.0}
        quote = feed.get_live_quote("AAPL")
        self.assertEqual(quote.last, Money(50))
        self.assertIsNone(quote.bid)
        self.assertIsNone(quote.ask)

    def test_missing_data_and_unknown_symbol_raise_value_error(self):
        _, feed = self.feed()
        with self.assertRaisesRegex(ValueError, "No market data for AAPL. Check your IBKR market data subscriptions."):
            feed.get_live_quote("AAPL")
        with self.assertRaisesRegex(ValueError, "Unknown symbol"):
            feed.get_live_quote("NOPE")
        self.assertEqual(list(self.ib.tickers), ["AAPL"])

    def test_ticker_is_subscribed_once_per_symbol(self):
        _, feed = self.feed()
        self.ib.tick_values["AAPL"] = {"last": 10.0}
        feed.get_live_quote("AAPL")
        self.ib.tickers["AAPL"].last = 11.0
        self.assertEqual(feed.get_live_quote("AAPL").last, Money(11))
        self.assertEqual(len(self.ib.tickers), 1)
        self.assertEqual(feed.quotes(), {"AAPL": {"price": 11.0, "bid": None, "ask": None}})

    def test_history_duration_strings(self):
        self.assertEqual(history_duration(300, 1), "3 D")
        self.assertEqual(history_duration(960, 1), "3 D")
        self.assertEqual(history_duration(31, 5), "3 D")
        self.assertEqual(history_duration(4000, 5), "2 M")
        self.assertEqual(history_duration(250_000, 1), "1 Y")

    def test_history_requests_ibkr_with_expected_arguments(self):
        _, feed = self.feed()
        bars = feed.history("AAPL", "5m", 31)
        symbol, kwargs = self.ib.history_calls[0]
        self.assertEqual(symbol, "AAPL")
        self.assertEqual((kwargs["barSizeSetting"], kwargs["whatToShow"], kwargs["useRTH"], kwargs["formatDate"],
                          kwargs["keepUpToDate"], kwargs["endDateTime"]), ("5 mins", "TRADES", False, 2, False, ""))
        self.assertEqual(kwargs["durationStr"], history_duration(31, 5))
        self.assertEqual(len(bars), 31)
        self.assertEqual(set(bars[0]), {"time", "open", "high", "low", "close", "volume"})
        self.assertEqual([b["time"] for b in bars], sorted(b["time"] for b in bars))

    def test_history_is_cached_for_twenty_seconds_and_returns_copies(self):
        _, feed = self.feed()
        first = feed.history("AAPL", "5m", 31)
        first[0]["close"] = -1
        first.pop()
        again = feed.history("AAPL", "5m", 31)
        self.assertEqual(len(self.ib.history_calls), 1)
        self.assertEqual(len(again), 31)
        self.assertNotEqual(again[0]["close"], -1)
        feed.now = lambda: NOW + 19
        feed.history("AAPL", "5m", 31)
        self.assertEqual(len(self.ib.history_calls), 1)
        feed.now = lambda: NOW + 21
        feed.history("AAPL", "5m", 31)
        self.assertEqual(len(self.ib.history_calls), 2)
        feed.history("AAPL", "5m", 30)
        self.assertEqual(len(self.ib.history_calls), 3)

    def test_daily_candles_are_saved_and_later_asks_only_cover_the_tail(self):
        import tempfile
        from pathlib import Path
        from backend.app.data_access.sqlite_bar_archive import SqliteBarArchive
        from backend.app.interface_adapters.market_data_providers.ibkr_market_feed import long_duration
        archive = SqliteBarArchive(Path(tempfile.mkdtemp()) / "bars.sqlite")
        self.addCleanup(archive.close)
        day = 86400
        today = NOW // day * day
        gateway = self.gateway()
        gateway.start()
        first = IbkrFeed(gateway, self.store, self.module, archive=archive)
        first.now = lambda: NOW
        self.ib.history_results = [[FakeBar(today - n * day, 100 + n) for n in range(6, -1, -1)]]
        bars = first.history("AAPL", "1d", 7)
        self.assertEqual(len(bars), 7)
        self.assertEqual(archive.count("AAPL", "1d"), 6)  # the day still forming is never stored
        again = IbkrFeed(gateway, self.store, self.module, archive=archive)  # a restart: nothing in memory
        again.now = lambda: NOW
        self.ib.history_calls.clear()
        self.ib.history_results = [[FakeBar(today - day, 101), FakeBar(today, 99)]]
        self.assertEqual(len(again.history("AAPL", "1d", 7)), 7)
        self.assertEqual(len(self.ib.history_calls), 1)
        self.assertEqual(self.ib.history_calls[0][1]["durationStr"], long_duration("1d", 4))  # the tail, not the whole range

    def test_history_retries_once_with_half_the_duration(self):
        _, feed = self.feed()
        self.ib.history_results = [[], [FakeBar(NOW - 300, 50)]]
        bars = feed.history("AAPL", "1m", 960)
        self.assertEqual(len(bars), 1)
        first, second = (call[1]["durationStr"] for call in self.ib.history_calls)
        self.assertEqual(first, history_duration(960, 1))
        self.assertEqual(second, history_duration(480, 1))
        self.ib.history_results = [RuntimeError("pacing"), [FakeBar(NOW - 600, 60)]]
        self.assertEqual(len(feed.history("AAPL", "1m", 100)), 1)

    def test_history_failure_after_retry_is_a_clear_value_error(self):
        _, feed = self.feed()
        self.ib.history_results = [[], []]
        with self.assertRaisesRegex(ValueError, "No historical data for AAPL"):
            feed.history("AAPL", "5m", 31)
        self.assertEqual(len(self.ib.history_calls), 2)
        with self.assertRaises(ValueError):
            feed.history("AAPL", "2m", 5)

    def test_history_count_is_capped(self):
        _, feed = self.feed()
        feed.history("AAPL", "1h", 10**6)
        self.assertEqual(self.ib.history_calls[0][1]["durationStr"], history_duration(2500, 60))

    def test_forming_bar_takes_the_live_price(self):
        _, feed = self.feed()
        stamp = (NOW // 60) * 60
        self.ib.history_results = [[FakeBar(stamp - 300, 100), FakeBar(stamp - 30, 100)]]
        self.ib.tick_values["AAPL"] = {"last": 120.0}
        feed.get_live_quote("AAPL")
        bars = feed.history("AAPL", "5m", 2)
        self.assertEqual((bars[0]["close"], bars[0]["high"]), (100.5, 101))
        self.assertEqual((bars[1]["close"], bars[1]["high"], bars[1]["low"]), (120.0, 120.0, 99))
        self.assertEqual(feed.bar_now("AAPL", "5m")["close"], 120.0)
        self.ib.tickers["AAPL"].last = 80.0
        bars = feed.history("AAPL", "5m", 2)
        self.assertEqual((bars[1]["close"], bars[1]["low"]), (80.0, 80.0))
        self.assertEqual(feed.chart("AAPL", "5m", count=2), bars)

    def test_closed_bar_is_left_alone_and_bar_now_is_none(self):
        _, feed = self.feed()
        stamp = (NOW // 60) * 60
        self.ib.history_results = [[FakeBar(stamp - 900, 100), FakeBar(stamp - 600, 100)]]
        self.ib.tick_values["AAPL"] = {"last": 150.0}
        feed.get_live_quote("AAPL")
        bars = feed.history("AAPL", "5m", 2)
        self.assertEqual(bars[1]["close"], 100.5)
        self.assertIsNone(feed.bar_now("AAPL", "5m"))

    def test_end_tick_trims_later_bars(self):
        _, feed = self.feed()
        bars = feed.history("AAPL", "5m", 31)
        cutoff = bars[10]["time"] // 60
        self.assertEqual(feed.history("AAPL", "5m", 31, end_tick=cutoff)[-1]["time"], bars[10]["time"])

    def test_price_at_uses_live_price_now_and_history_before(self):
        _, feed = self.feed()
        self.ib.tick_values["AAPL"] = {"last": 77.0}
        self.assertEqual(feed.price_at("AAPL", feed.tick), 77.0)
        bars = feed.history("AAPL", "1m", 5)
        target = bars[0]["time"] // 60
        self.assertEqual(feed.price_at("AAPL", target), bars[0]["close"])

    def test_watchlist_matches_simulation_shape_and_skips_symbols_without_data(self):
        _, feed = self.feed()
        for symbol in ("NVDA", "AAPL", "SPY"):
            self.ib.tick_values[symbol] = {"last": 200.0, "bid": 199.9, "ask": 200.1}
        feed.watchlist()  # the first call answers at once; change and sparkline data fill in the background
        feed._warming.join(5)
        rows = feed.watchlist()
        self.assertEqual([r["symbol"] for r in rows], ["NVDA", "AAPL", "SPY"])
        row = rows[1]
        self.assertEqual(set(row), {"symbol", "name", "exchange", "currency", "price", "bid", "ask", "change",
                                    "percent", "spark"})
        self.assertEqual((row["name"], row["price"], row["bid"], row["ask"]), ("Apple", 200.0, 199.9, 200.1))
        closes = [b["close"] for b in feed.history("AAPL", "5m", 31)]
        self.assertEqual(row["spark"][:-1], closes[::2][:-1])
        self.assertAlmostEqual(row["change"], round(200.0 - closes[-13], 2))
        self.assertAlmostEqual(row["percent"], 100 * (200.0 / closes[-13] - 1))
        self.assertEqual(feed.instrument_quote("AAPL")["symbol"], "AAPL")
        with self.assertRaises(ValueError):
            feed.instrument_quote("MSFT")

    def test_watchlist_survives_history_failure(self):
        _, feed = self.feed()
        self.ib.tick_values["AAPL"] = {"last": 200.0}
        self.ib.tick_values["NVDA"] = {"last": 300.0}
        self.ib.history_results = [[], []]
        feed.watchlist()
        feed._warming.join(5)
        rows = {r["symbol"]: r for r in feed.watchlist()}
        self.assertEqual(set(rows), {"NVDA", "AAPL"})
        self.assertEqual((rows["NVDA"]["spark"], rows["NVDA"]["change"], rows["NVDA"]["percent"]),
                         ([300.0, 300.0], 0.0, 0.0))
        self.assertEqual(len(rows["AAPL"]["spark"]), 16)

    def test_watchlist_extra_symbol_is_appended_and_persisted(self):
        _, feed = self.feed()
        self.ib.tick_values["ZZZ"] = {"last": 5.0}
        symbols = [r["symbol"] for r in feed.watchlist(extra="zzz")]
        self.assertEqual(symbols, ["ZZZ"])
        doc = self.store.get_document("watchlist", "watchlist")
        self.assertEqual((doc["version"], doc["symbols"][-1]), (1, "ZZZ"))
        self.assertEqual(len(doc["symbols"]), 12)
        feed.watchlist(extra="ZZZ")
        self.assertEqual(self.store.get_document("watchlist", "watchlist")["version"], 1)
        feed.watchlist(extra="NOPE")
        self.assertEqual(self.store.get_document("watchlist", "watchlist")["version"], 1)
        again = IbkrFeed(self.gateways[0], self.store, self.module)
        self.assertEqual(again._symbols[-1], "ZZZ")

    def test_watchlist_cap_keeps_defaults(self):
        _, feed = self.feed()
        self.store.upsert_many("watchlist", [{"_id": "watchlist", "version": 4,
                                              "symbols": ["X%d" % i for i in range(50)] + ["AAPL"]}])
        reloaded = IbkrFeed(self.gateways[0], self.store, self.module)
        self.assertEqual(len(reloaded._symbols), 30)
        self.assertEqual(reloaded._symbols[:11], ["NVDA", "AAPL", "MSFT", "AMD", "AMZN", "GOOGL", "META", "TSLA",
                                                  "JPM", "DIS", "SPY"])

    def test_find_merges_local_and_ibkr_matches(self):
        _, feed = self.feed()
        match = lambda sym, sec="STK", cur="USD": SimpleNamespace(contract=Contract(
            symbol=sym, secType=sec, currency=cur, primaryExchange="NYSE"))
        self.ib.matches = [match("APLE"), match("AAPL"), match("AAPL"), match("APLY", "OPT"), match("APL", "STK", "EUR"),
                           match("bad symbol"), match("AP")]
        found = feed.find("aapl")
        self.assertEqual([s.symbol for s in found], ["AAPL", "APLE", "AP"])
        self.assertEqual(found[1].exchange, "NYSE")
        self.assertEqual([s.symbol for s in feed.find("apple")][:1], ["AAPL"])
        self.ib.matches = [match("Q%d" % i) for i in range(40)]
        self.assertEqual(len(feed.find("Q")), 20)

    def test_find_falls_back_to_local_when_search_fails(self):
        gateway, feed = self.feed()
        self.ib.reqMatchingSymbols = lambda pattern: (_ for _ in ()).throw(RuntimeError("down"))
        self.assertEqual([s.symbol for s in feed.find("tsla")], ["TSLA"])


class LiveBrokerTests(Base):
    def broker(self, store=None):
        gateway = self.gateway(readonly=False)
        gateway.start()
        feed = IbkrFeed(gateway, self.store, self.module)
        feed.now = lambda: NOW
        return LiveBroker(gateway, feed, store or self.store, module=self.module)

    def stored(self, order_id):
        return self.store.get_document("live_orders", order_id)

    def test_readonly_gateway_is_rejected(self):
        gateway = self.gateway(readonly=True)
        with self.assertRaisesRegex(ValueError, "readonly"):
            LiveBroker(gateway, object(), self.store)

    def test_place_order_only_records_locally_and_is_idempotent(self):
        broker = self.broker()
        order = broker.place_order("aapl", "buy", 3, request_id="r1")
        self.assertEqual((order.symbol, order.order_status, self.ib.placed), ("AAPL", OrderStatus.NEW, []))
        doc = self.stored(order.order_id)
        self.assertEqual((doc["request_id"], doc["ib_order_id"], doc["ib_perm_id"], doc["status"]),
                         ("r1", None, None, "new"))
        self.assertEqual(doc["terms"]["quantity"], "3")
        self.assertIs(broker.place_order("AAPL", "buy", "3", request_id="r1"), order)
        with self.assertRaisesRegex(ValueError, "different terms"):
            broker.place_order("AAPL", "buy", 4, request_id="r1")
        with self.assertRaises(ValueError):
            broker.place_order("AAPL", "buy", 1, request_id=" ")
        self.assertEqual(len(broker.get_order_history()), 1)

    def test_orders_need_whole_shares_and_valid_terms(self):
        broker = self.broker()
        for quantity in ("1.5", 0.25):
            with self.assertRaisesRegex(ValueError, "Live orders must be whole shares"):
                broker.place_order("AAPL", "buy", quantity)
        with self.assertRaises(ValueError):
            broker.place_order("AAPL", "buy", 1, order_type="limit")
        with self.assertRaises(ValueError):
            broker.place_order("AAPL", "buy", -1)
        with self.assertRaises(ValueError):
            broker.place_order("bad symbol", "buy", 1)
        self.assertEqual(self.store.find("live_orders"), [])

    def test_order_is_persisted_with_broker_id_before_it_is_sent(self):
        broker = self.broker()
        order = broker.place_order("AAPL", "buy", 2)
        seen = []

        def on_place(trade):
            doc = self.stored(order.order_id)
            seen.append((doc["ib_order_id"], doc["broker_order_id"], doc["status"]))
            fill(190.25)(trade)

        self.ib.on_place = on_place
        broker.execute_order(order.order_id)
        self.assertEqual(seen, [(101, "ibkr-101", "new")])
        contract, ib_order = self.ib.placed[0]
        self.assertEqual((contract.symbol, ib_order.kind, ib_order.args, ib_order.orderId, ib_order.account),
                         ("AAPL", "market", ("BUY", 2), 101, "DU123"))

    def test_market_order_fills_and_records_price_and_fill_time(self):
        broker = self.broker()
        order = broker.place_order("AAPL", "sell", 2)
        self.ib.on_place = fill(190.25)
        result = broker.execute_order(order.order_id)
        self.assertIs(result, order)
        self.assertEqual((order.order_status, order.filled_price, order.broker_order_id),
                         (OrderStatus.FILLED, Money("190.25"), "ibkr-101"))
        self.assertEqual(order.execution_quote_time.get(), 1_800_000_001 * 1_000_000_000)
        self.assertEqual(self.stored(order.order_id)["status"], "filled")
        self.assertEqual(self.ib.placed[0][1].args, ("SELL", 2))
        self.assertIs(broker.execute_order(order.order_id), order)
        self.assertEqual(len(self.ib.placed), 1)
        self.assertIs(broker.get_order_details(order.order_id), order)
        with self.assertRaisesRegex(ValueError, "not found"):
            broker.get_order_details("nope")

    def test_each_order_type_builds_the_matching_ib_order(self):
        broker = self.broker()
        cases = [("limit", {"limit_price": 10}, ("BUY", 1, 10.0)), ("stop", {"stop_price": 9}, ("BUY", 1, 9.0)),
                 ("stop_limit", {"limit_price": 10, "stop_price": 9}, ("BUY", 1, 10.0, 9.0))]
        for kind, prices, args in cases:
            order = broker.place_order("AAPL", "buy", 1, order_type=kind, **prices)
            broker.execute_order(order.order_id)
            self.assertEqual((self.ib.placed[-1][1].kind, self.ib.placed[-1][1].args), (kind, args))

    def test_unfilled_order_stays_open_and_resubmission_is_prevented(self):
        broker = self.broker()
        order = broker.place_order("AAPL", "buy", 1, order_type="limit", limit_price=100)
        broker.execute_order(order.order_id)
        self.assertEqual(order.order_status, OrderStatus.NEW)
        self.assertEqual(self.stored(order.order_id)["ib_order_id"], 101)
        broker.execute_order(order.order_id)
        self.assertEqual(len(self.ib.placed), 1)

    def test_later_sync_marks_filled_and_stores_perm_id(self):
        broker = self.broker()
        order = broker.place_order("AAPL", "buy", 1, order_type="limit", limit_price=100)
        broker.execute_order(order.order_id)
        trade = self.ib.trade_list[0]
        trade.order.permId = 555
        broker.execute_order(order.order_id)
        self.assertEqual(self.stored(order.order_id)["ib_perm_id"], 555)
        fill(99.5)(trade)
        broker.execute_order(order.order_id)
        self.assertEqual((order.order_status, order.filled_price), (OrderStatus.FILLED, Money("99.5")))
        self.assertEqual(len(self.ib.placed), 1)

    def test_sync_without_a_matching_trade_leaves_the_order_alone(self):
        broker = self.broker()
        order = broker.place_order("AAPL", "buy", 1, order_type="limit", limit_price=100)
        broker.execute_order(order.order_id)
        self.ib.trade_list.clear()
        self.assertIs(broker.execute_order(order.order_id), order)
        self.assertEqual(order.order_status, OrderStatus.NEW)

    def test_rejection_raises_and_cancels_the_order(self):
        broker = self.broker()
        order = broker.place_order("AAPL", "buy", 1)
        self.ib.on_place = reject("Insufficient buying power")
        with self.assertRaisesRegex(ValueError, "IBKR rejected or cancelled the order: Insufficient buying power"):
            broker.execute_order(order.order_id)
        self.assertEqual(order.order_status, OrderStatus.CANCELLED)
        self.assertEqual(self.stored(order.order_id)["status"], "cancelled")
        with self.assertRaisesRegex(ValueError, "Only an open order can execute"):
            broker.execute_order(order.order_id)

    def test_rejection_found_on_later_sync_is_applied(self):
        broker = self.broker()
        order = broker.place_order("AAPL", "buy", 1, order_type="limit", limit_price=100)
        broker.execute_order(order.order_id)
        trade = self.ib.trade_list[0]
        trade.orderStatus.status = "Inactive"
        with self.assertRaisesRegex(ValueError, "IBKR rejected or cancelled the order: Inactive"):
            broker.execute_order(order.order_id)
        self.assertEqual(order.order_status, OrderStatus.CANCELLED)

    def test_unknown_symbol_is_never_sent(self):
        broker = self.broker()
        order = broker.place_order("NOPE", "buy", 1)
        with self.assertRaisesRegex(ValueError, "Unknown symbol"):
            broker.execute_order(order.order_id)
        self.assertEqual((self.ib.placed, order.order_status, self.stored(order.order_id)["ib_order_id"]),
                         ([], OrderStatus.NEW, None))

    def test_cancel_before_sending_is_local_and_repeatable(self):
        broker = self.broker()
        order = broker.place_order("AAPL", "buy", 1)
        broker.cancel_order(order.order_id)
        broker.cancel_order(order.order_id)
        self.assertEqual((order.order_status, self.ib.cancelled, self.ib.placed), (OrderStatus.CANCELLED, [], []))
        self.assertEqual(self.stored(order.order_id)["status"], "cancelled")
        with self.assertRaises(ValueError):
            broker.cancel_order("nope")

    def sent(self, broker):
        order = broker.place_order("AAPL", "buy", 1, order_type="limit", limit_price=100)
        broker.execute_order(order.order_id)
        return order

    def test_cancel_sent_order_confirmed(self):
        broker = self.broker()
        order = self.sent(broker)
        self.ib.on_cancel = lambda trade: setattr(trade.orderStatus, "status", "Cancelled")
        broker.cancel_order(order.order_id)
        self.assertEqual(order.order_status, OrderStatus.CANCELLED)
        self.assertEqual(len(self.ib.cancelled), 1)
        broker.cancel_order(order.order_id)
        self.assertEqual(len(self.ib.cancelled), 1)

    def test_cancel_that_loses_the_race_to_a_fill(self):
        broker = self.broker()
        order = self.sent(broker)
        self.ib.on_cancel = fill(99.0)
        with self.assertRaisesRegex(ValueError, "Order already filled"):
            broker.cancel_order(order.order_id)
        self.assertEqual((order.order_status, order.filled_price), (OrderStatus.FILLED, Money(99)))
        with self.assertRaisesRegex(ValueError, "Order already filled"):
            broker.cancel_order(order.order_id)

    def test_cancel_still_pending_asks_to_wait(self):
        broker = self.broker()
        order = self.sent(broker)
        with self.assertRaisesRegex(ValueError, "Cancel requested; waiting for IBKR to confirm"):
            broker.cancel_order(order.order_id)
        self.assertEqual(order.order_status, OrderStatus.NEW)
        self.ib.trade_list[0].orderStatus.status = "Cancelled"
        broker.cancel_order(order.order_id)
        self.assertEqual(order.order_status, OrderStatus.CANCELLED)

    def test_balance_is_the_lower_of_cash_and_available_funds(self):
        broker = self.broker()
        row = lambda tag, value, cur="USD": SimpleNamespace(account="DU123", tag=tag, value=value, currency=cur)
        with self.assertRaisesRegex(ValueError, "Account data not available yet"):
            broker.balance
        self.ib.account_rows = [row("TotalCashValue", "5000.50"), row("AvailableFunds", "4200.25"),
                                row("TotalCashValue", "1", "EUR"), row("NetLiquidation", "9")]
        self.assertEqual(broker.balance, Money("4200.25"))
        self.ib.account_rows = [row("TotalCashValue", "100", "BASE"), row("AvailableFunds", "300", "BASE")]
        self.assertEqual(broker.balance, Money(100))

    def test_portfolio_maps_stock_positions_only(self):
        broker = self.broker()
        row = lambda sym, qty, avg, sec="STK", acct="DU123": SimpleNamespace(
            account=acct, contract=Contract(symbol=sym, secType=sec), position=qty, avgCost=avg)
        self.ib.position_rows = [row("AAPL", 10, 150.5), row("ES", 1, 5000, "FUT"), row("MSFT", 0, 300),
                                 row("NVDA", 2, 100, acct="DU999")]
        positions = broker.portfolio.positions
        self.assertEqual(list(positions), ["AAPL"])
        position = positions["AAPL"]
        self.assertEqual((position.quantity.to_decimal(), position.book_cost, position.realized_pnl),
                         (10, Money("1505.0"), Money(0)))
        self.assertEqual(position.get_average_price(), Money("150.5"))

    def test_funds_are_managed_at_ibkr(self):
        broker = self.broker()
        for call in (broker.deposit_funds, broker.withdraw_funds):
            with self.assertRaisesRegex(ValueError, "Funds are managed in your IBKR account"):
                call(10)
        self.assertEqual(broker.account_id, "DU123")

    def test_history_is_newest_first(self):
        broker = self.broker()
        first = broker.place_order("AAPL", "buy", 1)
        second = broker.place_order("MSFT", "buy", 1)
        self.assertEqual([o.order_id for o in broker.get_order_history()], [second.order_id, first.order_id])

    def test_restart_reloads_orders_and_does_not_resubmit(self):
        broker = self.broker()
        order = self.sent(broker)
        self.gateways[0].stop()
        restarted = self.broker()
        loaded = restarted.get_order_details(order.order_id)
        self.assertEqual((loaded.order_status, loaded.broker_order_id, loaded.symbol), (OrderStatus.NEW, "ibkr-101", "AAPL"))
        restarted.execute_order(order.order_id)
        self.assertEqual(len(self.ib.placed), 1)
        self.assertIs(restarted.place_order("AAPL", "buy", 1, order_type="limit", limit_price=100,
                                            request_id=None) is not None, True)
        retry = restarted.place_order("AAPL", "buy", 1, order_type="limit", limit_price=100, request_id="k")
        again = self.broker().place_order("AAPL", "buy", 1, order_type="limit", limit_price=100, request_id="k")
        self.assertEqual(again.order_id, retry.order_id)

    def test_edit_is_not_supported(self):
        with self.assertRaisesRegex(ValueError, "cannot be edited"):
            self.broker().edit_order("x", quantity=1)


if __name__ == "__main__":
    unittest.main()
