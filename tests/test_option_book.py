import unittest
from decimal import Decimal
from types import SimpleNamespace

from backend.app.data_access.in_memory_document_store import InMemoryDocumentStore
from backend.app.use_cases.option_book import FEE_PER_CONTRACT, OptionBook

NOW = 1_800_000_000  # 2027-01-15 08:00 UTC
EXPIRY = "20270122"


class FakeBroker:
    def __init__(self, cash="100000"):
        self.cash = Decimal(cash)
        self.moves = []

    @property
    def balance(self):
        return SimpleNamespace(to_decimal=lambda: self.cash)

    def deposit_funds(self, amount, request_id=None):
        self.cash += Decimal(amount)
        self.moves.append(("in", amount, request_id))

    def withdraw_funds(self, amount, request_id=None):
        if Decimal(amount) > self.cash:
            raise ValueError("Insufficient paper cash")
        self.cash -= Decimal(amount)
        self.moves.append(("out", amount, request_id))


class FakeProvider:
    """Quotes by (right, strike); the underlying is 100."""
    def __init__(self):
        self.spot_price = 100.0
        self.table = {("C", 95.0): (6.0, 6.2), ("C", 100.0): (2.9, 3.1), ("C", 105.0): (0.9, 1.1),
                      ("P", 95.0): (0.7, 0.9), ("P", 100.0): (2.4, 2.6), ("P", 105.0): (6.4, 6.6)}
        self.close = 107.0

    def spot(self, symbol):
        return self.spot_price

    def quotes(self, wanted):
        found = {}
        for symbol, expiry, strike, right in wanted:
            bid, ask = self.table[(right, strike)]
            found[f"{symbol} {expiry} {right}{strike:g}"] = {"bid": bid, "ask": ask, "last": (bid + ask) / 2, "close": None, "iv": 0.3}
        return found

    def underlying_close(self, symbol, expiry):
        return self.close


def leg(right, strike, side):
    return {"right": right, "strike": strike, "side": side}


class OptionBookTests(unittest.TestCase):
    def setUp(self):
        self.store = InMemoryDocumentStore()
        self.broker, self.provider, self.clock = FakeBroker(), FakeProvider(), [float(NOW)]
        self.book = OptionBook(self.store, self.broker, self.provider, now=lambda: self.clock[0])
        self.count = 0

    def order(self, legs, quantity=1, **extra):
        self.count += 1
        return self.book.place({"symbol": "NVDA", "expiry": EXPIRY, "legs": legs, "quantity": quantity,
                                "request_id": f"r{self.count}", **extra})

    def cash(self):
        return float(self.broker.cash)

    def test_buying_a_call_pays_the_ask_and_the_fee_and_selling_it_gets_the_bid(self):
        filled = self.order([leg("C", 100.0, "buy")], 2)
        self.assertEqual((filled["status"], filled["net_price"]), ("filled", 3.1))
        self.assertAlmostEqual(self.cash(), 100000 - 3.1 * 200 - 2 * FEE_PER_CONTRACT)
        position = self.book.positions[0]
        self.assertEqual((position["qty"], position["entry"], position["structure"]["kind"]), (2, 3.1, "single"))
        self.assertAlmostEqual(self.book.value(), 3.0 * 200)  # worth the mid
        closing = self.order([leg("C", 100.0, "sell")], 2)
        self.assertEqual(closing["net_price"], -2.9)
        self.assertEqual(self.book.positions, [])
        self.assertAlmostEqual(closing["realized"], (2.9 - 3.1) * 200 - 2 * FEE_PER_CONTRACT, places=2)
        self.assertAlmostEqual(self.cash(), 100000 - 0.2 * 200 - 4 * FEE_PER_CONTRACT)

    def test_a_bull_call_spread_is_one_position_and_one_reverse_order_closes_it(self):
        spread = self.order([leg("C", 100.0, "buy"), leg("C", 105.0, "sell")], 3)
        self.assertAlmostEqual(spread["net_price"], 3.1 - 0.9)  # the long leg's ask less the short leg's bid
        self.assertEqual(len(self.book.positions), 1)
        structure = self.book.positions[0]["structure"]
        self.assertEqual((structure["kind"], structure["long"], structure["short"]), ("vertical", 100.0, 105.0))
        self.assertAlmostEqual(self.cash(), 100000 - 2.2 * 300 - 6 * FEE_PER_CONTRACT)
        self.assertEqual(self.book.view()["reserved"], 0)  # a debit spread's loss is what was paid
        self.order([leg("C", 100.0, "sell"), leg("C", 105.0, "buy")], 1)  # the exact reverse closes one of the three
        self.assertEqual(self.book.positions[0]["qty"], 2)
        with self.assertRaisesRegex(ValueError, "at most"):
            self.order([leg("C", 100.0, "sell"), leg("C", 105.0, "buy")], 5)

    def test_a_credit_spread_reserves_its_maximum_loss(self):
        self.order([leg("P", 100.0, "sell"), leg("P", 95.0, "buy")], 2)  # sell the 100 put, buy the 95 put
        credit = 2.4 - 0.9
        position = self.book.positions[0]
        self.assertAlmostEqual(position["entry"], -credit)
        self.assertAlmostEqual(self.book.view()["reserved"], (5 - credit) * 100 * 2)

    def test_a_naked_short_reserves_margin_and_is_refused_without_the_cash(self):
        self.order([leg("C", 105.0, "sell")], 1)
        reserve = self.book.view()["reserved"]
        self.assertAlmostEqual(reserve, max(0.2 * 100 - 5 + 0.9, 0.1 * 100 + 0.9) * 100)  # the premium received was the 0.90 bid
        poor = OptionBook(InMemoryDocumentStore(), FakeBroker("500"), self.provider, now=lambda: float(NOW))
        with self.assertRaisesRegex(ValueError, "Not enough cash"):
            poor.place({"symbol": "NVDA", "expiry": EXPIRY, "legs": [leg("C", 105.0, "sell")], "quantity": 1, "request_id": "p1"})
        self.assertEqual(poor.positions, [])
        self.assertEqual(poor.orders[-1]["status"], "rejected")

    def test_a_limit_order_waits_until_the_price_comes_to_it_and_can_be_cancelled(self):
        waiting = self.order([leg("C", 100.0, "buy")], 1, type="limit", limit_price=2.5)
        self.assertEqual((waiting["status"], self.book.positions), ("working", []))
        self.assertEqual(self.cash(), 100000)
        self.provider.table[("C", 100.0)] = (2.3, 2.45)
        self.clock[0] += 20
        self.book.work()
        self.assertEqual(waiting["status"], "filled")
        self.assertEqual(waiting["net_price"], 2.45)
        second = self.order([leg("C", 95.0, "buy")], 1, type="limit", limit_price=1.0)
        self.assertEqual(self.book.cancel(second["id"])["status"], "cancelled")
        with self.assertRaisesRegex(ValueError, "working"):
            self.book.cancel(second["id"])

    def test_the_same_request_id_is_the_same_order(self):
        first = self.book.place({"symbol": "NVDA", "expiry": EXPIRY, "legs": [leg("C", 100.0, "buy")], "quantity": 1, "request_id": "same"})
        again = self.book.place({"symbol": "NVDA", "expiry": EXPIRY, "legs": [leg("C", 100.0, "buy")], "quantity": 1, "request_id": "same"})
        self.assertIs(first, again)
        self.assertEqual(self.book.positions[0]["qty"], 1)

    def test_bad_orders_are_plain_errors(self):
        bad = [([leg("C", 100.0, "buy"), leg("P", 100.0, "sell")], "vertical"),
               ([leg("C", 100.0, "buy"), leg("C", 100.0, "sell")], "vertical"),
               ([leg("C", 100.0, "buy"), leg("C", 105.0, "buy")], "vertical"),
               ([leg("C", 100.0, "buy")] * 3, "one leg"),
               ([leg("X", 100.0, "buy")], "right"),
               ([leg("C", -1.0, "buy")], "right")]
        for legs, message in bad:
            with self.assertRaisesRegex(ValueError, message):
                self.order(legs)
        with self.assertRaisesRegex(ValueError, "whole number"):
            self.order([leg("C", 100.0, "buy")], 1.5)
        with self.assertRaisesRegex(ValueError, "request_id"):
            self.book.place({"symbol": "NVDA", "expiry": EXPIRY, "legs": [leg("C", 100.0, "buy")], "quantity": 1})
        with self.assertRaisesRegex(ValueError, "limit"):
            self.order([leg("C", 100.0, "buy")], 1, type="limit")

    def test_close_position_sends_the_reverse_order(self):
        self.order([leg("C", 100.0, "buy"), leg("C", 105.0, "sell")], 2)
        self.book.close_position(self.book.positions[0]["id"], "close-1")
        self.assertEqual(self.book.positions, [])
        self.order([leg("C", 105.0, "sell")], 1)
        self.book.close_position(self.book.positions[0]["id"], "close-2")  # a short single closes by buying it back
        self.assertEqual(self.book.positions, [])

    def test_expiry_pays_the_intrinsic_value_and_ends_the_position(self):
        self.order([leg("C", 100.0, "buy")], 1)
        self.order([leg("P", 105.0, "buy"), leg("P", 100.0, "sell")], 1)
        before = self.cash()
        self.clock[0] = float(1_800_000_000 + 8 * 86400)  # a week later, past the close of the expiry day
        self.book.work()
        self.assertEqual(self.book.positions, [])
        # the underlying closed at 107: the call is worth 7, the put spread (105/100) expired worthless
        self.assertAlmostEqual(self.cash() - before, 7.0 * 100)
        self.assertEqual([o["status"] for o in self.book.orders[-2:]], ["expired", "expired"])

    def test_a_restart_restores_positions_orders_and_realized_profit(self):
        self.order([leg("C", 100.0, "buy")], 1)
        self.order([leg("C", 105.0, "buy")], 1, type="limit", limit_price=0.5)
        again = OptionBook(self.store, self.broker, self.provider, now=lambda: float(NOW))
        self.assertEqual((len(again.positions), len(again.orders)), (1, 2))
        self.assertEqual(again.positions[0]["entry"], 3.1)
        self.assertEqual(again.fees, self.book.fees)


if __name__ == "__main__":
    unittest.main()
