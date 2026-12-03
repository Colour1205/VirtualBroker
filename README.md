# VirtualBroker

VirtualBroker is a local paper-trading terminal with a Python backend. From the repository root, run:

```powershell
py -3 -m backend.server
```

Open [the browser terminal](http://127.0.0.1:8765/). It starts a dedicated account with $100,000 in simulated USD. Select a symbol to link the chart and order ticket. **Next tick** advances the simulated clock by one minute and evaluates open orders in submission order. The chart, bid/ask, and portfolio valuation use the same simulated prices.

The server binds to loopback. Account state and the simulation clock persist in `data/terminal/`. Use `--port` or `--data-dir` to change the listener port or open a separate session. Python 3.10+ is required.

### Local HTTP API

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/api/workspace?symbol=NVDA&interval=5m` | Quotes, 60 candles, account, positions, and order history. Intervals are 1m, 5m, and 15m. |
| POST | `/api/orders` | Submit a paper order. Send a unique request ID and reuse it when retrying. |
| POST | `/api/orders/{order_id}/cancel` | Cancel an open order. Send an empty JSON object. |
| POST | `/api/ticks` | Advance the simulation. Send an empty JSON object. |

Send POST bodies as `application/json`. An example limit order:

```json
{"symbol":"NVDA","side":"buy","quantity":"2","type":"limit","limit_price":"135.00","request_id":"demo-entry-1"}
```

### Offline demo and tests

```shell
python -m examples.paper_session
python -m unittest discover -s tests -v
```

On Windows, `py -3` can be used in place of `python`. The example starts with 1,000 paper dollars in memory, changes the simulated AAPL price, and prints both fills and ending cash. It uses only the Python standard library.

### Use from a strategy

```python
from backend.app.app_factory import build_paper_broker

broker = build_paper_broker("my-paper-account")
broker.deposit_funds("1000", request_id="initial-funding")
order = broker.place_order("AAPL", "buy", "1.5", request_id="first-purchase")
fill = broker.execute_order(order.order_id)
print(fill.order_status.value, fill.filled_price, broker.balance)
```

The default paper broker uses mock quotes and saves account state under `data/nosql/`. Pass `store_backend="memory"` for a disposable session. A request ID makes a deposit, withdrawal, or order submission safe to retry within its account.

Call `execute_order` to evaluate an open order against the current simulated quote. Buys use the ask and sells use the bid, with the last trade as a fallback. Stops trigger on the last trade. Limit orders can stay open across price changes. The simulator fills the whole quantity at once, checks available cash or shares at execution, and uses a single paper currency without fees or FX conversion.

## Strategies and backtesting

Run the web app with `python -m backend.server`, then open the **Strategies** and **Backtest** tabs.

Full authoring reference: [docs/STRATEGY_API.md](docs/STRATEGY_API.md).

A strategy is a standalone `.py` file in `strategies/` that subclasses `BaseStrategy`
(`backend/app/sdk/base_strategy.py`). It never imports a broker or database: it reads bars through a
context and asks for market orders. Use **Reload files** on the Strategies page after editing a file.

```python
from backend.app.sdk.base_strategy import BaseStrategy, Param
from backend.app.sdk.indicators import sma

class MyStrategy(BaseStrategy):
    name = "My strategy"
    params = {"period": Param(20, 2, 200, 1, "Average period")}

    def prepare(self, bars):  # compute indicator series once
        self.avg = sma([b["close"] for b in bars], self.p["period"])
        self.warmup = self.p["period"]

    def on_bar(self, ctx):    # ctx.bar, ctx.index, ctx.position, ctx.cash, ctx.buy(), ctx.close()
        above = ctx.bar["close"] > self.avg[ctx.index]
        if above and ctx.position == 0:
            ctx.buy()
        elif not above and ctx.position > 0:
            ctx.close()
```

The backtester (`backend/app/backtesting/engine.py`) is long-only. Orders fill at the next bar's open
with configurable commission and slippage, so a strategy cannot trade at a price it has already seen.
Backtests run on the simulated price tape and do not touch the paper account. Strategy files are
ordinary Python executed by the server, so only keep code you trust in `strategies/`.

API: `GET /api/strategies`, `GET /api/strategies/<id>/source`, `POST /api/strategies/reload`,
`POST /api/backtests`.

The price chart supports wheel zoom, drag pan, price-axis scaling, a crosshair, candle/bar/line/area
types, indicators (volume, SMA, EMA, Bollinger Bands, VWAP, RSI, MACD), trend-line, horizontal-line
and measure tools, and a light or dark theme. Indicator choices and drawings persist in the browser.

## Developer notes

### Architecture

Dependencies point inward: `domain` <- `use_cases` <- `interface_adapters` / `data_access` <- `server.py`.
`tests/test_architecture.py` enforces this and checks that every implementation satisfies its interface.

| Interface (`use_cases/`) | Implementations |
|---|---|
| `MarketFeedInterface` (+ `StreamingMarketFeedInterface`, `RangeHistoryInterface`) | `TerminalSimulation` (stepped), `LiveSimulation` (real time), `IbkrFeed` |
| `TradingBrokerInterface` | `BrokerAPI` (simulated ledger), `LiveBroker` (Interactive Brokers) |
| `PriceModelInterface` | `MarketLikeModel` (default), `BridgedNoiseModel` |
| `PerformanceSourceInterface` | `SimulatedTapePerformance`, `EquityLogPerformance` |
| `SessionBuilderInterface` | `DebugSessionBuilder`, `PaperSessionBuilder`, `LiveSessionBuilder` |
| `StrategyRegistryInterface`, `SteppedClockInterface` | `StrategyRegistry`, `ClockStepper` |

`app_factory.build_trading_session` and `session_builders.py` are the composition roots. Adding a trading mode means
adding a builder; the hub does not change.

### Simulated price generators (developers only)

The debug market is generated by a pluggable `PriceModel` (`interface_adapters/market_data_providers/price_models.py`).
A model answers one question: the price of a symbol at an epoch millisecond. It must be a pure function of its
arguments, so candles never change after they are drawn. The simulation turns that function into millisecond ticks,
groups ticks into 1-minute candles, and groups those into longer candles. Simulated time is the wall clock.

- `market_like` (default): volatility clustering, fat-tailed moves, jumps that fade, momentum bursts, bid-ask bounce on a
  0.01 tick, U-shaped intraday activity and volume. About 15 microseconds per streamed tick. Generating history nobody
  watched is about twice as slow as `bridged_noise` (a default 1,500-candle backtest takes about 6 s cold, a 1-hour chart
  about 13 s), and a 90-day pool takes about a minute with either model.
- `bridged_noise`: per-minute anchors joined by multi-scale noise. Smoother and cheaper.

Recorded candles are tagged with the model that produced them and are only reused by that model, so switching never
leaves old candles beside new prices.

Select one with `VB_PRICE_MODEL=bridged_noise` or `python -m backend.server --price-model bridged_noise`. To add one,
subclass `PriceModel`, give it a `name`, and decorate it with `@register_price_model`.

### Stored candles for the debug market

The debug market is pre-generated into `data/terminal/sim/<price model>/bars.sqlite` (git-ignored), one file per price
model so candles from different generators never mix. A background thread fills it newest first: 14 days of 1-minute
candles and 10 years of daily candles for every symbol, starting with the symbol and candle size you are looking at.
Live minutes are written into it as they finish, replacing the estimate for that minute. Charts read only what is stored
plus the live minutes and show it immediately, then fill in by themselves as more arrives, like a real feed that sometimes
has no data yet. The lab and strategy runs fall back to estimating from the price function, so they always have data.
Candle sizes: 1m, 5m, 15m, 30m, 1h, 4h, 1D, 1W, 1M, 1Y (days, weeks, months and years follow the calendar, in UTC).
`GET /api/history/status` shows how much is stored.

### Strategy lab

### Options

The **Options** tab under the chart shows the option chain for the chart's symbol: implied volatility, the call wall and put wall,
max pain, the expected move to expiry, net gamma exposure (GEX) and the gamma flip, plus each strike's price, implied volatility,
volume and open interest. Click prices to build an order (a single option or a vertical spread), see your simulated option
positions, and read the recorded history of IV and walls.

The **Option walls** indicator (Indicators menu, or "Walls on chart") draws faint bands behind the candles at the strikes with the
most gamma exposure or open interest over the nearest expiries: red for calls above the price, green for puts below it. Settings:
levels per side, rank by GEX or OI, number of expiries (1 to 8), max pain line, gamma flip line. Hover a band for its GEX,
notional value, open interest and its share, volume, IV, the change in open interest since yesterday (once two days are
recorded) and the split by expiry. GEX is gamma x open interest x 100 x price^2 x 1%, with calls positive and puts negative,
which assumes customers are net long calls and short puts.

Paper and Live read IBKR's chains (a delayed feed works: volatility and gamma are then computed from the last price). Debug mode
shows a simulated chain, labelled as such. Every chain that is fetched is kept in `data/terminal/market/options.sqlite`.
Orders for single options and vertical spreads are simulated in Paper and Debug. API: `GET /api/options?symbol=NVDA&expiry=20261218`,
`GET /api/options/levels?symbol=NVDA&expiries=4`, `GET /api/options/history?symbol=NVDA`, `GET /api/option-book`,
`POST /api/option-orders`.

The **Strategy lab** page has four tools. "Training" means tuning a strategy's parameters; strategy files are never edited.

| Tool | You give | It does |
|---|---|---|
| Backtest | strategy, parameters, a period | One run over an exact date range. |
| Auto backtest | slice length, iterations, a pool period, optional seed | Backtests random slices of the pool (overlap allowed) and summarises how the strategy holds up. |
| Train | a period, which parameters to tune and their ranges, goal, split | Tunes on the first 75% (adjustable) and checks the best sets on the last 25%, which never influences the choice. |
| Auto train | a duration | Train with every default; can save the winner if it holds up. |

Period fields: any two of Start, End and Duration fix the third (UTC). Indicators get warm-up candles before Start that never count in results.
A verdict of "holds up" needs the held-out score to keep at least half of the training score, be profitable, and have at least 3 trades.
Trained settings are saved as named profiles and can be chosen in the lab and in Live on paper.

API: `POST /api/lab/window`, `POST /api/lab/run` (returns a job id), `GET /api/lab/jobs/<id>`, `POST /api/lab/jobs/<id>/cancel`,
`GET|POST /api/lab/profiles`, `POST /api/lab/profiles/<id>/delete`. Code: `backend/app/backtesting/` (windows, optimizer,
robustness, lab, jobs, profiles) and `use_cases/strategy_lab_service.py`.

### Historical data archive

In Paper and Live modes a background backfiller builds a local archive of 1-minute candles (extended hours, trades) for every watchlist symbol, going back as far as IBKR has data. Charts, backtests and the strategy lab read it first and ask IBKR only for the newest minutes (and for older ones not yet archived), so repeat requests are instant.

- Stored in `data/terminal/market/bars.sqlite` (SQLite, git-ignored), shared by Paper and Live because both read the same market. Only 1-minute candles are stored; 5m, 15m, 30m and 1h candles are aggregated from them. The table also accepts daily (`1d`) candles.
- Filling is limited by IBKR's pacing (about 60 history requests per 10 minutes, shared with the live chart), so the backfiller makes one request every 12 seconds, a 7-day chunk each (halved automatically if IBKR refuses). Expect roughly 5 requests per minute across all symbols: a deep history for the whole watchlist takes hours to days and continues across restarts.
- Code: `use_cases/bar_archive_interface.py`, `data_access/sqlite_bar_archive.py`, `use_cases/history_backfiller.py`, `use_cases/candle_aggregation.py`. A MongoDB time-series collection can replace SQLite by implementing `BarArchiveInterface`.
