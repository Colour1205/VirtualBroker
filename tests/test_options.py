import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from backend.app.data_access.sqlite_option_archive import SqliteOptionArchive
from backend.app.interface_adapters.market_data_providers.ibkr_options import IbkrOptions
from backend.app.interface_adapters.market_data_providers.sim_options import SimOptions
from backend.app.use_cases import option_math
from backend.app.use_cases.options_provider_interface import OptionsProviderInterface

NOW = 1_800_000_000  # 2027-01-15 08:00 UTC, a Friday


class OptionMathTests(unittest.TestCase):
    def test_implied_vol_recovers_the_volatility_that_made_the_price(self):
        for right in ("C", "P"):
            for vol in (0.12, 0.35, 0.9):
                fair = option_math.price(100, 105, 0.2, vol, right)
                self.assertAlmostEqual(option_math.implied_vol(fair, 100, 105, 0.2, right), vol, places=3)

    def test_no_volatility_for_a_price_below_intrinsic_value(self):
        self.assertIsNone(option_math.implied_vol(1.0, 150, 100, 0.1, "C"))  # a call 50 in the money cannot cost 1
        self.assertIsNone(option_math.implied_vol(0, 100, 100, 0.1, "C"))
        self.assertIsNone(option_math.implied_vol(5, 100, 100, 0, "C"))

    def test_greeks_have_the_right_signs(self):
        call, put = option_math.greeks(100, 100, 0.25, 0.3, "C"), option_math.greeks(100, 100, 0.25, 0.3, "P")
        self.assertTrue(0 < call["delta"] < 1 and -1 < put["delta"] < 0)
        self.assertAlmostEqual(call["delta"] - put["delta"], 1.0, places=6)
        self.assertGreater(call["gamma"], 0)

    def test_prices_are_dated_to_the_last_session_when_the_market_is_closed(self):
        from datetime import datetime, timezone
        stamp = lambda text: datetime.strptime(text, "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc).timestamp()
        friday_close = stamp("2027-01-15 21:00")
        self.assertEqual(option_math.session_anchor(stamp("2027-01-16 12:00")), friday_close)  # Saturday
        self.assertEqual(option_math.session_anchor(stamp("2027-01-18 09:00")), friday_close)  # Monday before the open
        self.assertEqual(option_math.session_anchor(stamp("2027-01-19 15:00")), stamp("2027-01-19 15:00"))  # during the session
        self.assertEqual(option_math.session_anchor(stamp("2027-01-19 23:00")), stamp("2027-01-19 21:00"))  # after the close

    def test_years_to_has_a_floor(self):
        self.assertAlmostEqual(option_math.years_to("20270116", NOW), (86400 + 13 * 3600) / (365 * 86400), places=6)  # to 21:00 UTC the next day
        self.assertEqual(option_math.years_to("20200101", NOW), option_math.MIN_YEARS)

    def test_walls_are_the_largest_open_interest_beyond_the_price(self):
        rows = [{"strike": k, "call": {"oi": c, "iv": 0.3}, "put": {"oi": p, "iv": 0.32}}
                for k, c, p in ((90, 50, 4000), (95, 80, 900), (100, 700, 600), (105, 3000, 100), (110, 9000, 40))]
        summary = option_math.summarize(rows, 99.0, 0.1)
        self.assertEqual((summary["call_wall"], summary["put_wall"]), (110, 90))  # calls from 99 up, puts from 99 down
        self.assertEqual(summary["call_wall_oi"], 9000)
        self.assertAlmostEqual(summary["atm_iv"], 0.31)  # the nearest strike's call and put
        self.assertGreater(summary["expected_move"], 0)
        self.assertAlmostEqual(summary["put_call_oi"], 5640 / 12830)
        self.assertIn(summary["max_pain"], (90, 95, 100, 105, 110))

    def test_an_empty_chain_summarizes_to_nothing(self):
        summary = option_math.summarize([], 100.0, 0.1)
        self.assertIsNone(summary["call_wall"])
        self.assertIsNone(summary["atm_iv"])

    def test_fill_greeks_computes_what_the_exchange_did_not_send(self):
        rows = [{"strike": 100, "call": {"last": option_math.price(100, 100, 0.1, 0.4, "C"), "iv": None},
                 "put": {"bid": 0, "ask": 0, "close": option_math.price(100, 100, 0.1, 0.4, "P"), "iv": 0.5}}]
        option_math.fill_greeks(rows, 100.0, 0.1)
        self.assertAlmostEqual(rows[0]["call"]["iv"], 0.4, places=3)
        self.assertIsNotNone(rows[0]["call"]["delta"])
        self.assertEqual(rows[0]["put"]["iv"], 0.5)  # a volatility from the exchange is kept


def make_chain(expiry, rows, spot=100.0, years=0.05):
    ordered = [{"strike": k, "call": {"oi": c, "gamma": cg, "volume": 10.0, "iv": 0.3}, "put": {"oi": p, "gamma": pg, "volume": 5.0, "iv": 0.32}}
               for k, c, cg, p, pg in rows]
    return {"symbol": "NVDA", "spot": spot, "expiry": expiry, "expirations": [expiry], "years": years, "asof": NOW, "source": "ibkr",
            "rows": ordered, "summary": option_math.summarize(ordered, spot, years)}


class LevelTests(unittest.TestCase):
    def test_gex_is_gamma_times_open_interest_times_price_squared(self):
        from backend.app.use_cases.option_levels import gex
        self.assertAlmostEqual(gex(0.02, 1000, 100.0), 0.02 * 1000 * 100 * 100 * 100 * 0.01)
        self.assertEqual(gex(None, 1000, 100.0), 0.0)
        self.assertEqual(gex(0.02, None, 100.0), 0.0)

    def test_levels_add_up_over_expiries_and_walls_follow_the_chosen_ranking(self):
        from backend.app.use_cases.option_levels import build_levels
        near = make_chain("20270122", [(105, 500, 0.01, 0, 0.0), (110, 2000, 0.002, 0, 0.0), (95, 0, 0.0, 900, 0.01), (90, 0, 0.0, 3000, 0.001)])
        far = make_chain("20270219", [(105, 600, 0.01, 0, 0.0), (110, 1000, 0.002, 0, 0.0), (95, 0, 0.0, 800, 0.01), (90, 0, 0.0, 1000, 0.001)], years=0.1)
        result = build_levels([near, far], previous=lambda expiry: {(105.0, "C"): 400.0} if expiry == "20270122" else {})
        by_strike = {l["strike"]: l for l in result["strikes"]}
        self.assertEqual(by_strike[105]["call"]["oi"], 1100)  # both expiries added
        self.assertEqual(by_strike[110]["call"]["oi"], 3000)
        self.assertEqual(sorted(by_strike[105]["by_expiry"]), ["20270122", "20270219"])
        self.assertAlmostEqual(by_strike[105]["call"]["gex"], 0.01 * 1100 * 100 * 100 * 100 * 0.01)
        self.assertEqual(by_strike[105]["call"]["oi_change"], 100.0)  # 500 now against 400 before; the far expiry had no earlier snapshot
        self.assertIsNone(by_strike[110]["call"]["oi_change"])
        walls = result["summary"]["walls"]
        self.assertEqual((walls["oi"]["call"], walls["oi"]["put"]), (110, 90))  # the most contracts
        self.assertEqual((walls["gex"]["call"], walls["gex"]["put"]), (105, 95))  # the most gamma: nearer strikes weigh more
        self.assertAlmostEqual(by_strike[105]["distance_pct"], 5.0)
        self.assertAlmostEqual(by_strike[110]["call"]["share"], 3000 / 4100)
        self.assertAlmostEqual(by_strike[110]["call"]["notional"], 3000 * 100 * 100.0)
        self.assertAlmostEqual(result["summary"]["net_gex"], result["summary"]["call_gex"] - result["summary"]["put_gex"])
        self.assertEqual(result["expiries"], ["20270122", "20270219"])

    def test_gamma_flip_is_where_net_exposure_changes_sign(self):
        from backend.app.use_cases.option_levels import gamma_flip
        # calls (positive) concentrated at 110, puts (negative) at 100: net exposure is negative near 100 and positive near 110
        contracts = [(1, 110.0, 0.05, 0.3, 5000.0), (-1, 100.0, 0.05, 0.3, 5000.0)]
        flip = gamma_flip(contracts, 105.0)
        self.assertIsNotNone(flip)
        self.assertTrue(100 < flip < 110)
        self.assertIsNone(gamma_flip([(1, 110.0, 0.05, 0.3, 5000.0)], 105.0))  # calls alone never change sign
        self.assertIsNone(gamma_flip([], 105.0))

    def test_the_archive_returns_the_open_interest_of_an_earlier_snapshot(self):
        archive = SqliteOptionArchive(Path(tempfile.mkdtemp()) / "options.sqlite")
        self.addCleanup(archive.close)
        rows = lambda oi: [{"strike": 100.0, "call": {"oi": oi}, "put": {"oi": oi + 1}}]
        archive.store("NVDA", "20270122", NOW - 30 * 3600, rows(100.0), {}, 99.0)
        archive.store("NVDA", "20270122", NOW - 2 * 3600, rows(150.0), {}, 99.0)
        self.assertEqual(archive.oi_before("NVDA", "20270122", NOW - 20 * 3600, 4 * 86400), {(100.0, "C"): 100.0, (100.0, "P"): 101.0})
        self.assertEqual(archive.oi_before("NVDA", "20270122", NOW - 40 * 3600, 3600), {})
        self.assertEqual(archive.oi_before("TSLA", "20270122", NOW, 86400), {})


class ArchiveTests(unittest.TestCase):
    def test_snapshots_and_summaries_round_trip(self):
        archive = SqliteOptionArchive(Path(tempfile.mkdtemp()) / "options.sqlite")
        self.addCleanup(archive.close)
        rows = [{"strike": 100.0, "call": {"bid": 1.0, "ask": 1.2, "oi": 500.0, "iv": 0.3}, "put": {"last": 0.9, "oi": 800.0}}]
        summary = {"atm_iv": 0.31, "call_wall": 100.0, "put_wall": 95.0}
        self.assertEqual(archive.store("NVDA", "20270122", NOW, rows, summary, 99.5), 2)
        archive.store("NVDA", "20270122", NOW, rows, summary, 99.5)  # the same snapshot again changes nothing
        archive.store("NVDA", "20270122", NOW + 300, rows, {**summary, "atm_iv": 0.35}, 99.9)
        points = archive.summaries("NVDA", 0, NOW + 1000)
        self.assertEqual([(p["asof"], p["atm_iv"], p["spot"]) for p in points], [(NOW, 0.31, 99.5), (NOW + 300, 0.35, 99.9)])
        self.assertEqual(archive.summaries("NVDA", NOW + 100, NOW + 1000)[0]["asof"], NOW + 300)
        self.assertEqual(archive.summaries("TSLA", 0, NOW + 1000), [])
        self.assertEqual(archive.summaries("NVDA", 0, NOW + 1000, expiry="20270129"), [])


class SimOptionsTests(unittest.TestCase):
    def provider(self):
        feed = SimpleNamespace(securities={"NVDA": 1}, get_live_quote=lambda s: SimpleNamespace(last=SimpleNamespace(amount=lambda: 150.0)))
        return SimOptions(feed, now=lambda: NOW)

    def test_chain_is_complete_deterministic_and_labelled(self):
        first, second = self.provider().chain("NVDA"), self.provider().chain("NVDA")
        self.assertEqual(first, second)
        self.assertEqual(first["source"], "simulated")
        self.assertEqual(first["expiry"], "20270115")
        self.assertGreater(len(first["rows"]), 10)
        summary = first["summary"]
        self.assertGreaterEqual(summary["call_wall"], 150)
        self.assertLessEqual(summary["put_wall"], 150)
        self.assertTrue(0.1 < summary["atm_iv"] < 1.0)
        self.assertEqual(self.provider().chain("NVDA", "20270129")["expiry"], "20270129")
        self.assertEqual(self.provider().chain("NVDA", "20991231")["expiry"], "20270115")  # an unknown expiry falls back
        with self.assertRaises(ValueError):
            self.provider().chain("ZZZZ")

    def test_levels_merge_the_nearest_expiries(self):
        result = self.provider().levels("NVDA", count=3)
        self.assertEqual(len(result["expiries"]), 3)
        self.assertEqual(result["source"], "simulated")
        self.assertIn("gamma_flip", result["summary"])
        self.assertTrue(result["summary"]["walls"]["gex"]["call"] >= 150)
        self.assertEqual(len(self.provider().levels("NVDA", count=99)["expiries"]), 8)  # capped

    def test_satisfies_the_interface(self):
        self.assertIsInstance(self.provider(), OptionsProviderInterface)


class FakeTicker:
    def __init__(self, contract, quote):
        self.contract = contract
        nan = float("nan")
        self.bid, self.ask = quote.get("bid", -1.0), quote.get("ask", -1.0)
        self.last, self.close, self.volume = quote.get("last", nan), quote.get("close", nan), quote.get("volume", nan)
        self.callOpenInterest = quote.get("oi", nan) if contract.right == "C" else nan
        self.putOpenInterest = quote.get("oi", nan) if contract.right == "P" else nan
        self.modelGreeks = self.lastGreeks = self.askGreeks = self.bidGreeks = None


class FakeIB:
    def __init__(self):
        self.sub_calls, self.cancelled, self.qualify_calls = [], [], 0

    def reqSecDefOptParams(self, symbol, exchange, sec_type, con_id):
        chain = SimpleNamespace(exchange="SMART", tradingClass="NVDA", multiplier="100", strikes=[140.0, 145.0, 150.0, 155.0, 160.0, 400.0],
                                expirations=["20261231", "20270115", "20270122"])
        other = SimpleNamespace(exchange="PSE", tradingClass="2NVDA", multiplier="100", strikes=[150.0], expirations=["20270108"])
        return [other, chain]

    def qualifyContracts(self, *contracts):
        self.qualify_calls += 1
        for i, c in enumerate(contracts):
            c.conId = 100 + i if c.strike != 145.0 else 0  # no 145 strike listed for this expiry
        return [c if c.conId else None for c in contracts]

    def reqMktData(self, contract, ticks, snapshot, regulatory):
        self.sub_calls.append((contract.strike, contract.right, ticks))
        oi = {150.0: 9000.0, 155.0: 4000.0, 160.0: 12000.0, 140.0: 7000.0}[contract.strike]
        quote = {"last": 3.0 if contract.right == "C" else 2.5, "close": 3.2, "oi": oi, "volume": 100.0}
        return FakeTicker(contract, quote)

    def cancelMktData(self, contract):
        self.cancelled.append((contract.strike, contract.right))

    def sleep(self, seconds):
        pass


class IbkrOptionsTests(unittest.TestCase):
    def setUp(self):
        self.ib = FakeIB()
        gateway = SimpleNamespace(call=lambda fn, timeout=15: fn(self.ib),
                                  module=SimpleNamespace(Option=lambda symbol, expiry, strike, right, exchange, **kw: SimpleNamespace(
                                      symbol=symbol, lastTradeDateOrContractMonth=expiry, strike=strike, right=right, conId=0)))
        feed = SimpleNamespace(_normalize=lambda s: s.upper(), _lookup=lambda ib, s: SimpleNamespace(symbol=s, secType="STK", conId=1),
                               _live_price=lambda s: None, _last_close=lambda s, max_age=0: 150.0)
        self.archive = SqliteOptionArchive(Path(tempfile.mkdtemp()) / "options.sqlite")
        self.addCleanup(self.archive.close)
        self.clock = [float(NOW)]
        self.provider = IbkrOptions(gateway, feed, archive=self.archive, now=lambda: self.clock[0])

    def test_builds_the_chain_around_the_price_with_walls_and_computed_volatility(self):
        result = self.provider.chain("nvda", width=0.1)
        self.assertEqual((result["symbol"], result["expiry"], result["source"]), ("NVDA", "20270115", "ibkr"))
        self.assertEqual(result["expirations"], ["20270115", "20270122"])  # past expirations are dropped
        self.assertEqual([r["strike"] for r in result["rows"]], [140.0, 150.0, 155.0, 160.0])  # 145 is not listed, 400 is far away
        self.assertEqual(result["summary"]["call_wall"], 160.0)  # most call open interest at or above 150
        self.assertEqual(result["summary"]["put_wall"], 150.0)  # puts at or below the price: 150 beats 140's 7000 with 9000
        self.assertIsNotNone(result["summary"]["atm_iv"])
        row = result["rows"][1]
        self.assertEqual((row["call"]["oi"], row["put"]["oi"]), (9000.0, 9000.0))
        self.assertIsNotNone(row["call"]["iv"])  # computed from the last price
        self.assertTrue(all(call[2] == "101" for call in self.ib.sub_calls))  # open interest requested
        self.assertEqual(len(self.ib.cancelled), len(self.ib.sub_calls))  # every line was released

    def test_a_repeat_asks_nobody_and_a_later_one_reuses_the_contracts(self):
        first = self.provider.chain("NVDA", width=0.1)
        lines = len(self.ib.sub_calls)
        self.assertIs(self.provider.chain("NVDA", width=0.1), first)
        self.assertEqual(len(self.ib.sub_calls), lines)
        self.clock[0] += 500
        self.provider.chain("NVDA", width=0.1)
        self.assertGreater(len(self.ib.sub_calls), lines)
        self.assertEqual(self.ib.qualify_calls, 1)  # the contracts were looked up once

    def test_every_snapshot_is_kept_but_not_more_often_than_every_five_minutes(self):
        self.provider.chain("NVDA", width=0.1)
        self.clock[0] += 150
        self.provider.chain("NVDA", width=0.1)
        self.clock[0] += 200
        self.provider.chain("NVDA", width=0.1)
        points = self.provider.history("NVDA", 0, int(self.clock[0]) + 10)
        self.assertEqual([p["asof"] for p in points], [NOW, NOW + 350])
        self.assertEqual(points[0]["call_wall"], 160.0)

    def test_bad_input_is_a_plain_error(self):
        with self.assertRaisesRegex(ValueError, "expiry"):
            self.provider.chain("NVDA", expiry="soon")
        self.assertIsInstance(self.provider, OptionsProviderInterface)

    def test_an_unknown_expiry_falls_back_to_the_nearest(self):
        self.assertEqual(self.provider.chain("NVDA", expiry="20990101", width=0.1)["expiry"], "20270115")
        self.assertEqual(self.provider.chain("NVDA", expiry="20270122", width=0.1)["expiry"], "20270122")


if __name__ == "__main__":
    unittest.main()
