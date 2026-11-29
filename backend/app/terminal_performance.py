"""Rebuild paper-account returns from the fill ledger and the repeatable price tape."""
from collections import defaultdict
from decimal import Decimal

RANGES = {"1D": 1440, "1W": 10080, "1M": 43200, "3M": 129600, "1Y": 525600, "ALL": None}
CENT = Decimal("0.01")


def legacy_timeline(store, feed, orders):
    """Freeze uniquely recoverable execution minutes before the simulation advances."""
    previous = store.get_document("terminal_history", "legacy")
    if previous:
        return previous
    legacy = [o for o in orders if o.filled() and o.execution_quote_time is None]
    if not legacy:
        return {"ticks": {}, "start": 0}
    by_symbol = defaultdict(set)
    for order in legacy:
        spread = Decimal("0.02") if order.order_side.value == "buy" else Decimal("-0.02")
        by_symbol[order.symbol].add(order.filled_price.to_decimal() - spread)
    matches = defaultdict(list)
    for symbol, targets in by_symbol.items():
        for tick in range(feed.tick + 1):
            price = Decimal(str(feed.price_at(symbol, tick)))
            if price in targets:
                matches[symbol, price].append(tick)
    ticks = {}
    for order in legacy:
        spread = Decimal("0.02") if order.order_side.value == "buy" else Decimal("-0.02")
        candidates = matches[order.symbol, order.filled_price.to_decimal() - spread]
        if len(candidates) == 1:
            ticks[order.order_id] = candidates[0]
    doc = {"_id": "legacy", "version": 1, "ticks": ticks,
           "start": 0 if len(ticks) == len(legacy) else feed.tick}
    if store.compare_and_swap("terminal_history", doc, 0):
        return doc
    return store.get_document("terminal_history", "legacy")


def performance(feed, orders, start_tick, period, cash):
    if period not in RANGES:
        raise ValueError("Unknown portfolio period")
    window = RANGES[period]
    start = max(start_tick, feed.tick - window) if window else start_tick
    step = max(1, (feed.tick - start + 239) // 240)
    sample_ticks = list(range(start, feed.tick, step)) + [feed.tick]

    # Mark all lots, including sold quantities. Signed sale proceeds preserve realized P&L.
    fills = []
    principal = Decimal(cash)
    for order in orders:
        if order["status"] != "filled":
            continue
        quantity = Decimal(order["quantity"])
        if order["side"] == "sell":
            quantity = -quantity
        cost = quantity * Decimal(order["filled_price"])
        principal += cost
        time = order["execution_time"]
        tick = start_tick if time is None else (time - feed.start_time) // 60
        fills.append((tick, order["symbol"], quantity, cost))
    fills.sort(key=lambda row: row[0])
    shares = defaultdict(Decimal)
    total_cost = Decimal(0)
    cursor = 0
    points = []
    baseline = None
    for tick in sample_ticks:
        while cursor < len(fills) and fills[cursor][0] <= tick:
            _, symbol, units, cost = fills[cursor]
            shares[symbol] += units
            total_cost += cost
            cursor += 1
        value = sum(units * Decimal(str(feed.price_at(symbol, tick))) for symbol, units in shares.items() if units)
        pnl = value - total_cost
        if baseline is None:
            baseline = Decimal(0) if start == 0 or period == "ALL" else pnl
        points.append({"time": feed.start_time + tick * 60, "pnl": float((pnl - baseline).quantize(CENT))})
    return {"period": period, "points": points, "change": points[-1]["pnl"],
            "equity": float((principal + pnl).quantize(CENT)),
            "percent": float((pnl - baseline) / (principal + baseline) * 100) if principal + baseline else None}
