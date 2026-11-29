# Writing strategies

A strategy is one Python file in the `strategies/` folder. It reads candles, decides, and asks for market orders.
It never touches a broker, a database or the network. The same file runs in the backtest, the training search and
paper/live strategy runs.

## 1. Minimal strategy

```python
from backend.app.sdk.base_strategy import BaseStrategy, Param
from backend.app.sdk.indicators import ema


class EmaTrend(BaseStrategy):
    name = "EMA trend"                       # shown in the app
    description = "Long while price is above its EMA."
    params = {
        "period": Param(20, 5, 200, 1, "EMA period"),   # default, min, max, step, label
        "size":   Param(0.5, 0.1, 1.0, 0.1, "Position size (fraction of cash)"),
    }

    def prepare(self, bars):                 # called once with all candles: compute indicator series here
        self.line = ema([b["close"] for b in bars], self.p["period"])
        self.warmup = self.p["period"]       # on_bar is not called before this candle index

    def on_bar(self, ctx):                   # called once per candle
        if ctx.position == 0 and ctx.bar["close"] > self.line[ctx.index]:
            ctx.buy(self.p["size"])
        elif ctx.position > 0 and ctx.bar["close"] < self.line[ctx.index]:
            ctx.close()
```

## 2. How the file is found

| Rule | Detail |
|---|---|
| Location | `strategies/<id>.py`. The file name (without `.py`) is the strategy id. |
| File name | Lowercase letters, digits and underscores, starting with a letter, at most 41 characters. Files starting with `_` are ignored. |
| Class | The first `BaseStrategy` subclass **defined in that file** is used. Classes you import from elsewhere do not count. |
| Size | At most 100 KB. |
| Loading | Edited files are picked up by `POST /api/strategies/reload` (or the app's reload/import). Training and backtest worker processes notice changed files by themselves. |
| Import over HTTP | `POST /api/strategies/import` with `{"filename": "my_strat.py", "source": "<python text>", "overwrite": true}`. The file is kept only if it compiles and defines a strategy; otherwise the folder is left as it was. |
| List / read | `GET /api/strategies` (includes load errors), `GET /api/strategies/<id>/source`. |

The file is ordinary Python run on your machine. Only keep code you trust in `strategies/`.

## 3. Class attributes

| Attribute | Meaning |
|---|---|
| `name` | Display name. |
| `description` | One line shown in the app. |
| `params` | `dict[str, Param]`. Keys are the parameter names. May be empty. |
| `warmup` | Index of the first candle `on_bar` sees (default `0`). Usually set inside `prepare` because it depends on parameters. A class-level value is what the strategy list shows. |

### `Param(default, min, max, step=1, label="")`

- `default`, `min`, `max` bound the value; anything outside `[min, max]` is rejected ("Parameter x must be between ...").
- The default must lie inside the range, or the strategy cannot be created.
- If `default`, `min` and `step` are all whole numbers, the value you read in `self.p` is an `int`; otherwise a `float`.
- `step` is the grid spacing used by training. `label` is the text next to the input.
- Read chosen values with `self.p["name"]`, never from `params` (those are the specs, not the values).
- Every `Param` is **editable in the app and tunable by training**. A constant you do not want tuned should be a plain
  class attribute instead. Position size is tuned only if you declare it as a `Param` (as in the example above).

## 4. Candles

`prepare(bars)` receives, and `ctx.bars` is, a list of dicts, oldest first:

```python
{"time": 1795816740,   # open time, epoch seconds UTC
 "open": 149.83, "high": 149.84, "low": 149.80, "close": 149.80,
 "volume": 23946}      # integer
```

## 5. The context (`ctx`) passed to `on_bar`

| Name | Type | Meaning |
|---|---|---|
| `ctx.index` | int | Index of the current candle in `ctx.bars`. Read indicator series as `series[ctx.index]`. |
| `ctx.bar` | dict | The current (just closed) candle. |
| `ctx.bars` | list | All candles. **Only look at indexes `<= ctx.index`.** |
| `ctx.cash` | float | Cash the strategy can still spend. |
| `ctx.position` | float | Shares held (`0` when flat). Fractional shares are allowed. |
| `ctx.entry_price` | float or None | Average price of the shares held; `None` when flat. |
| `ctx.equity` | float | Cash plus the position valued at the current close. |
| `ctx.exits` | dict or None | The stop/target currently kept for the open position: `{"stop": price or None, "target": price or None}`. |

Orders (market orders, long-only):

| Call | Effect |
|---|---|
| `ctx.buy(fraction=1.0, at_close=False)` | Spend `fraction` of the cash on shares. |
| `ctx.sell(fraction=1.0, at_close=False)` | Sell `fraction` of the shares held. |
| `ctx.close(at_close=False)` | Sell everything (same as `sell(1.0)`). |
| `ctx.set_exit(stop=None, target=None)` | Protect the open position with a stop price (sell if price falls to it) and/or a take-profit price (sell if price rises to it). Replaces earlier exits. |
| `ctx.clear_exit()` | Remove the stop and target. |

- **When an order fills.** By default an order fills at the **next** candle's open. With `at_close=True` it fills at **this** candle's
  close (the price you just saw), which is how you enter "at the end of the green candle". `at_close` must be `True` or `False`.
- **Stop and target.** `set_exit` can be called while flat, in the same `on_bar` as the `buy`; the exits then guard the position once it exists.
  They are checked from the **next** candle on, never on the candle that set them, and stay until the position is closed. Call
  `set_exit` again each candle to move them (for example a target that follows an EMA); values from the previous candle's close apply.
  Prices must be numbers above zero.
- **How an exit fills.** Stop: if the candle opens at or below the stop, the fill is at the open (a gap), otherwise at the stop price
  (slippage applies). Target: if the candle opens at or above the target, the fill is at the open, otherwise at the target price
  (no slippage). If one candle touches both, the **stop is assumed to come first**. Exits always sell the whole position.

- `fraction` must be a number greater than 0 and at most 1, otherwise `ValueError`.
- There is no shorting and no leverage. Selling with no position, or buying with no cash, does nothing.
- You may place several orders in one `on_bar`; they are filled in order.
- Order size is a fraction, not a share or dollar count. To size by risk, convert in your code, e.g.
  `fraction = min(1.0, risk_dollars / (stop_distance * ctx.equity))`.

## 6. Indicators (`backend.app.sdk.indicators`)

All take plain lists and return a list of the **same length**. Positions without enough history are `None`
(check before comparing). The value at index `i` uses only candles `<= i`, so reading `series[ctx.index]` never looks ahead.

| Function | Returns |
|---|---|
| `sma(values, period)` | Simple moving average. |
| `ema(values, period)` | Exponential average, seeded with the simple average of the first `period` values. Accepts `None` entries. |
| `rsi(values, period=14)` | Wilder RSI, 0 to 100. |
| `macd(values, fast=12, slow=26, signal=9)` | `(macd_line, signal_line, histogram)`. |
| `bollinger(values, period=20, deviations=2.0)` | `(middle, upper, lower)`. |
| `highest(values, period)` / `lowest(values, period)` | Rolling max / min **including the current candle**. |
| `atr(bars, period=14)` | Wilder average true range from candle dicts. |

Pass the series you want, e.g. `[b["close"] for b in bars]` or `[b["high"] for b in bars]`. Any other installed Python
library can be used too, but the result must be causal (section 8).

`self.warmup = max(periods)` normally makes `None` checks unnecessary, because `on_bar` is skipped until the series exist.
If you want a guard anyway: `if self.fast[i] is None or self.slow[i] is None: return`.

## 7. Lifecycle and fills

**Backtest / training / lab**

1. A fresh instance is created with the chosen parameters.
2. `prepare(bars)` runs once on all candles (including the warm-up candles before the tested period).
3. `on_bar(ctx)` runs for every candle from `max(warmup, first tested candle)` up to the second-to-last one.
4. An order requested on candle `i` fills at the **open of candle `i+1`** (or at the close of candle `i` with `at_close=True`),
   with slippage and commission applied (price moved by `slippage_bps/10000` against you, fee of `commission_bps/10000` of the
   traded value). Orders requested on the final candle never fill, except `at_close` orders, which fill on it.
   Stops and targets set with `set_exit` fill as described in section 5.
5. The lab sizes the warm-up by running `prepare` at the corner values of every parameter range, capped at 1000 candles
   (plus 5). Keep the warm-up at or below 1000 candles.

**Paper / live strategy run**

1. When a candle closes, a **new instance** is created, the last 300 closed candles are loaded, `prepare` runs on them,
   and `on_bar` is called once with `ctx.index` = the newest closed candle.
2. It is skipped while there are not more than `warmup + 1` candles.
3. Orders fill immediately at the current market quote (ask for buys, bid for sells), not at the next open. `at_close` makes no
   difference live: the candle has just closed, so both kinds fill now. `ctx.cash` is the run's own cash (its allocation) and
   `ctx.position` its own shares.
   A stop or target set with `set_exit` is remembered by the run and checked on every price update; when the bid reaches it,
   the whole position is sold at the market (so the real fill can be a little worse than the level).
4. An exception in `on_bar` stops that run (with a note in its log); other runs continue.

Consequences you must design for:

- **No memory between candles in a live run.** Instance attributes set in `on_bar` do not survive to the next candle.
  Derive state from `ctx.position`, `ctx.entry_price`, `ctx.cash` and the candles (for example "candles since entry" from
  the candles themselves). Attributes set in `prepare` are fine, since it runs every time.
- **Only 300 candles are available live.** Indicator periods plus warm-up must fit inside that, or the strategy will never
  act live.
- Backtest and live fills differ (next open vs live quote). Expect small differences.

## 8. Rules for a correct, tunable strategy

1. **Never use the future.** Use only `bars[j]` with `j <= ctx.index`. In `prepare` you can see every candle, so do not
   shift series backwards or compute anything from the whole period (for example `max` of all closes).
2. **Deterministic.** No `random`, no clocks, no network or file access. The same candles and parameters must give the same
   orders, otherwise training results cannot be reproduced.
3. **Fast.** Do O(n) work in `prepare` and O(1) (or a small fixed window) in `on_bar`. Training runs hundreds to thousands of
   backtests across all CPU cores, so a slow strategy slows everything.
4. **Comparisons with the previous candle** use `series[i-1]`, which needs `warmup >= 1` and a non-`None` value there.
5. **Keep params meaningful.** Each parameter should change behavior, have a sensible range, and avoid impossible
   combinations (for example a fast period above the slow one: `slow = max(fast + 1, self.p["slow"])`).
6. **Fail loudly.** Raise `ValueError` for impossible setups; the lab reports it as "Strategy error: ...".

## 9. Trying it out

1. Save the file in `strategies/`, then reload (or import it on the Strategies page).
2. **Strategy lab, Backtest**: pick the strategy, symbol, candle size and period. Metrics, trades and the equity curve appear.
3. **Train / Auto train** tunes every `Param` across `min`..`max` in `step` increments on an earlier part of the period, then
   checks the best sets on the later part. Fix or narrow parameters in the Train tab to keep them out of the search.
4. **Strategies, Run** starts a paper/live run; it first acts when the next candle closes.

## 10. Common mistakes

| Mistake | Fix |
|---|---|
| Using `self.p["x"]` in the class body | `self.p` exists only after `__init__`; use it in `prepare` and `on_bar`. |
| Setting `self.warmup` in `on_bar` | Set it in `prepare`; `on_bar` runs only after warm-up. |
| Comparing a `None` indicator value | Warm-up should skip it; otherwise check `is None`. |
| `ctx.buy(2)` or `ctx.buy(0)` | Fraction must be in `(0, 1]`. |
| Keeping a counter with `self.n += 1` in `on_bar` | It does not persist in live runs; recompute from candles and position. |
| Param default outside its range | The strategy cannot be created ("Parameter ... must be between ..."). |
| Two strategy classes in one file | Only the first one defined there is used. |
| Expecting `set_exit` to fire on the entry candle | Exits are checked from the next candle on. |
| Tracking "which trade am I in" with `self` fields | Derive it from the candles (see `strategies/short_term_rebound.py`, which finds all setups in `prepare` and looks the current one up by candle index). |

## 11. A complete example with entry at the close and exits

`strategies/short_term_rebound.py` trades daily candles. It finds a strong support (clustered swing lows), a red candle that closes
below it (candle L), and then the first red-then-green reversal after L (the red candle must also close below the previous candle's low). It enters with `ctx.buy(size, at_close=True)` at the green
close, sets the stop at the red candle's low (capped at a maximum distance) and the target at L's close or the EMA, whichever is
nearer, and closes on a time stop. It has 11 tunable parameters (`support_lookback`, `support_touches`, `support_zone_pct`,
`break_pct`, `setup_window`, `green_close_frac`, `ema_period`, `stop_cap_pct`, `max_hold_days`, `min_target_pct`, `size`).
