"""Option chains from Interactive Brokers: expirations and strikes, prices, open interest, implied volatility and Greeks.

Streams a snapshot for the strikes around the current price (a few seconds), builds the call and put walls and the volatility
figures, and keeps every snapshot in the option archive so the history builds up over time. IBKR's own volatility and Greeks
are used when they arrive; otherwise they are computed from the option's price (see ``option_math``)."""
from __future__ import annotations

import math
import re
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable, Optional

from backend.app.use_cases import option_math
from backend.app.use_cases.option_levels import build_levels

MAX_STRIKES = 30  # strikes around the money; each has a call and a put, so 30 strikes is 60 market data lines for a moment
BATCH = 45  # lines streamed at once; IBKR allows about 100 in all, and the watchlist uses some
WAIT_STEPS = 40  # x 0.1 s for a batch to answer
CACHE_SECONDS = 120
SAVE_EVERY = 300  # seconds between snapshots written to the archive, per symbol and expiry
PARAMETERS_TTL = 6 * 3600
QUOTE_SECONDS = 20


def _good(value: Any, allow_zero: bool = False) -> Optional[float]:
    """A price or size from a ticker field; None for missing (NaN) and for IBKR's -1 'no quote'."""
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and (value > 0 or (allow_zero and value == 0)):
        return float(value)
    return None


class IbkrOptions:
    def __init__(self, gateway, feed, archive=None, now: Callable[[], float] = time.time):
        self.gateway, self.feed, self.archive, self.now = gateway, feed, archive, now
        self._cache: dict[tuple, tuple[float, dict]] = {}
        self._parameters: dict[str, tuple[float, Any]] = {}
        self._contracts: dict[tuple, dict] = {}  # (symbol, expiry) -> {(strike, right): contract or None}
        self._saved: dict[tuple, float] = {}
        self._quote_cache: dict[str, tuple[float, dict]] = {}
        self._lock = threading.Lock()

    # --- public ---

    def chain(self, symbol: str, expiry: Optional[str] = None, width: float = 0.12, fresh: bool = False) -> dict:
        symbol = self.feed._normalize(symbol)
        if expiry is not None and not re.fullmatch(r"\d{8}", str(expiry)):
            raise ValueError("The expiry must look like 20261218")
        width = min(max(float(width), 0.02), 0.5)
        key = (symbol, expiry, round(width, 3))
        with self._lock:
            cached = self._cache.get(key)
        if cached is not None and not fresh and self.now() - cached[0] < CACHE_SECONDS:
            return cached[1]
        result = self.gateway.call(lambda ib: self._build(ib, symbol, expiry, width), timeout=90)
        with self._lock:
            self._cache[key] = (self.now(), result)
        self._save(result)
        return result

    def spot(self, symbol: str) -> float:
        return self._spot(self.feed._normalize(symbol))

    def quotes(self, wanted: list[tuple]) -> dict[str, dict]:
        """Quotes for (symbol, expiry, strike, right) tuples: the exchange's bid, ask and last when they arrive, the price
        the model gives from the last trade when they do not. Kept for 20 seconds."""
        found, missing = {}, []
        for symbol, expiry, strike, right in wanted:
            key = f"{symbol} {expiry} {right}{strike:g}"
            cached = self._quote_cache.get(key)
            if cached is not None and self.now() - cached[0] < QUOTE_SECONDS:
                found[key] = cached[1]
            else:
                missing.append((symbol, expiry, strike, right))
        if missing:
            fresh = self.gateway.call(lambda ib: self._quote_on_thread(ib, missing), timeout=60)
            for key, quote in fresh.items():
                self._quote_cache[key] = (self.now(), quote)
            found.update(fresh)
        return found

    def underlying_close(self, symbol: str, expiry: str) -> float:
        stamp = int(datetime.strptime(expiry, "%Y%m%d").replace(tzinfo=timezone.utc).timestamp())
        for bar in self.feed.history(self.feed._normalize(symbol), "1d", 60):
            if bar["time"] == stamp:
                return float(bar["close"])
        raise ValueError(f"The close of {symbol} on {expiry} is not known yet")

    def _quote_on_thread(self, ib: Any, wanted: list[tuple]) -> dict[str, dict]:
        found: dict[str, dict] = {}
        groups: dict[tuple, list] = {}
        for symbol, expiry, strike, right in wanted:
            groups.setdefault((symbol, expiry), []).append((strike, right))
        for (symbol, expiry), items in groups.items():
            stock = self.feed._lookup(ib, symbol)
            if stock is None:
                continue
            chain = self._chain_parameters(ib, symbol, stock)
            known = self._contracts.setdefault((symbol, expiry), {})
            todo = [(k, r) for k, r in items if (k, r) not in known]
            if todo:
                options = [self.gateway.module.Option(symbol, expiry, k, r, "SMART", tradingClass=chain.tradingClass) for k, r in todo]
                for (k, r), contract in zip(todo, ib.qualifyContracts(*options)):
                    known[(k, r)] = contract if contract is not None and getattr(contract, "conId", 0) else None
            contracts = [known[(k, r)] for k, r in items if known.get((k, r)) is not None]
            rows = self._read(ib, contracts, need_interest=False)
            spot = self._spot(symbol)
            years = option_math.years_to(expiry, option_math.session_anchor(self.now()))
            ordered = [rows[k] for k in sorted(rows)]
            option_math.fill_greeks(ordered, spot, years)
            for row in ordered:
                for right, side_name in (("C", "call"), ("P", "put")):
                    side = row.get(side_name)
                    if side:
                        quote = {k: side.get(k) for k in ("bid", "ask", "last", "close", "iv")}
                        quote["model"] = option_math.price(spot, row["strike"], years, side["iv"], right) if side.get("iv") else None
                        found[f"{symbol} {expiry} {right}{row['strike']:g}"] = quote
        return found


    def levels(self, symbol: str, count: int = 4, width: float = 0.12, fresh: bool = False) -> dict:
        """Strike levels combined over the nearest ``count`` expiries: OI, volume, GEX, notional, walls and the gamma flip."""
        first = self.chain(symbol, None, width, fresh)
        expiries = first["expirations"][:max(1, min(int(count), 8))]
        chains = [first if e == first["expiry"] else self.chain(symbol, e, width, fresh) for e in expiries]
        return build_levels(chains, self._previous(first["symbol"]))

    def _previous(self, symbol: str):
        """Open interest from an earlier day (the newest snapshot at least 20 hours old), for the change since then."""
        if self.archive is None:
            return None
        return lambda expiry: self.archive.oi_before(symbol, expiry, int(self.now()) - 20 * 3600, 4 * 86400)

    def history(self, symbol: str, start_ts: int, end_ts: int) -> list[dict]:
        if self.archive is None:
            return []
        return self.archive.summaries(self.feed._normalize(symbol), start_ts, end_ts)

    # --- on the IB thread ---

    def _spot(self, symbol: str) -> float:
        price = self.feed._live_price(symbol)
        if price is None:
            price = self.feed._last_close(symbol, max_age=300.0)  # market closed or no live subscription: the last candle
        if price is None:
            raise ValueError(f"No price for {symbol} yet, so no strikes can be chosen")
        return float(price)

    def _chain_parameters(self, ib: Any, symbol: str, stock: Any) -> Any:
        cached = self._parameters.get(symbol)
        if cached is not None and self.now() - cached[0] < PARAMETERS_TTL:
            return cached[1]
        found = ib.reqSecDefOptParams(stock.symbol, "", stock.secType, stock.conId)
        usable = [c for c in found if c.multiplier == "100" and c.expirations and c.strikes] or list(found)
        if not usable:
            raise ValueError(f"{symbol} has no listed options")
        smart = [c for c in usable if c.exchange == "SMART"] or usable
        chosen = max(smart, key=lambda c: len(c.strikes))
        self._parameters[symbol] = (self.now(), chosen)
        return chosen

    def _qualified(self, ib: Any, symbol: str, expiry: str, chain: Any, strikes: list[float]) -> list[Any]:
        known = self._contracts.setdefault((symbol, expiry), {})
        wanted = [(k, r) for k in strikes for r in ("C", "P") if (k, r) not in known]
        if wanted:
            options = [self.gateway.module.Option(symbol, expiry, k, r, "SMART", tradingClass=chain.tradingClass) for k, r in wanted]
            for (k, r), contract in zip(wanted, ib.qualifyContracts(*options)):
                known[(k, r)] = contract if contract is not None and getattr(contract, "conId", 0) else None  # None: no such contract
        return [known[(k, r)] for k in strikes for r in ("C", "P") if known.get((k, r)) is not None]

    def _read(self, ib: Any, contracts: list[Any], need_interest: bool = True) -> dict[float, dict]:
        rows: dict[float, dict] = {}
        for first in range(0, len(contracts), BATCH):
            batch = contracts[first:first + BATCH]
            tickers = [ib.reqMktData(c, "101", False, False) for c in batch]  # 101 adds open interest
            for _ in range(WAIT_STEPS):
                if all(self._answered(t, need_interest) for t in tickers):
                    break
                ib.sleep(0.1)
            for ticker in tickers:
                self._add(rows, ticker)
                ib.cancelMktData(ticker.contract)
        return rows

    @staticmethod
    def _answered(ticker: Any, need_interest: bool = True) -> bool:
        right = ticker.contract.right
        size = ticker.callOpenInterest if right == "C" else ticker.putOpenInterest
        priced = any(_good(v) is not None for v in (ticker.bid, ticker.last, ticker.close))
        return priced and (not need_interest or _good(size, True) is not None)

    @staticmethod
    def _add(rows: dict, ticker: Any) -> None:
        contract = ticker.contract
        side_name = "call" if contract.right == "C" else "put"
        greeks = ticker.modelGreeks or ticker.lastGreeks or ticker.askGreeks or ticker.bidGreeks
        size = ticker.callOpenInterest if contract.right == "C" else ticker.putOpenInterest
        delta = getattr(greeks, "delta", None)
        side = {"bid": _good(ticker.bid), "ask": _good(ticker.ask), "last": _good(ticker.last), "close": _good(ticker.close),
                "volume": _good(ticker.volume, True), "oi": _good(size, True),
                "iv": _good(getattr(greeks, "impliedVol", None)), "delta": delta if isinstance(delta, float) and math.isfinite(delta) else None,
                "gamma": _good(getattr(greeks, "gamma", None))}
        rows.setdefault(float(contract.strike), {"strike": float(contract.strike)})[side_name] = side

    def _build(self, ib: Any, symbol: str, expiry: Optional[str], width: float) -> dict:
        stock = self.feed._lookup(ib, symbol)
        if stock is None:
            raise ValueError(f"Unknown symbol {symbol}")
        spot = self._spot(symbol)
        chain = self._chain_parameters(ib, symbol, stock)
        today = datetime.fromtimestamp(self.now(), timezone.utc).strftime("%Y%m%d")
        expirations = sorted(e for e in chain.expirations if e >= today)
        if not expirations:
            raise ValueError(f"{symbol} has no upcoming option expirations")
        if expiry not in expirations:
            expiry = expirations[0]
        near = sorted((k for k in chain.strikes if spot * (1 - width) <= k <= spot * (1 + width)), key=lambda k: abs(k - spot))[:MAX_STRIKES]
        if not near:
            raise ValueError(f"No strikes within {width:.0%} of {spot:.2f}")
        contracts = self._qualified(ib, symbol, expiry, chain, sorted(near))
        rows = self._read(ib, contracts)
        ordered = [rows[k] for k in sorted(rows)]
        years = option_math.years_to(expiry, option_math.session_anchor(self.now()))  # prices are as of the last session
        option_math.fill_greeks(ordered, spot, years)
        return {"symbol": symbol, "spot": spot, "expiry": expiry, "expirations": expirations[:24], "years": years,
                "asof": int(self.now()), "source": "ibkr", "rows": ordered, "summary": option_math.summarize(ordered, spot, years)}

    def _save(self, result: dict) -> None:
        if self.archive is None or not result["rows"]:
            return
        key = (result["symbol"], result["expiry"])
        if self.now() - self._saved.get(key, 0) < SAVE_EVERY:
            return
        self._saved[key] = self.now()
        self.archive.store(result["symbol"], result["expiry"], result["asof"], result["rows"], result["summary"], result["spot"])
