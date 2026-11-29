from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

from backend.app.data_access.document_store_interface import DocumentStoreInterface
from backend.app.data_access.in_memory_document_store import InMemoryDocumentStore
from backend.app.data_access.json_file_document_store import JsonFileDocumentStore
from backend.app.data_access.market_data_access import MarketDataAccess
from backend.app.data_access.mongo_document_store import MongoDocumentStore
from backend.app.data_access.paper_account_data_access import PaperAccountDataAccess
from backend.app.interface_adapters.brokers.paper_broker_adapter import PaperBrokerAdapter
from backend.app.interface_adapters.market_data_providers.clock_stepper import ClockStepper
from backend.app.interface_adapters.market_data_providers.terminal_simulation import TerminalSimulation
from backend.app.interface_adapters.performance.equity_log_performance import EquityLogPerformance
from backend.app.interface_adapters.performance.simulated_tape_performance import SimulatedTapePerformance
from backend.app.sdk.strategy_loader import StrategyRegistry
from backend.app.sdk.strategy_runner import StrategyRunner
from backend.app.backtesting.jobs import JobManager
from backend.app.backtesting.lab import StrategyLab
from backend.app.backtesting.parallel import ParallelBacktests
from backend.app.backtesting.profiles import ProfileStore
from backend.app.use_cases.account_valuation import AccountValuation
from backend.app.use_cases.lab_candles import lab_candles
from backend.app.use_cases.market_feed_interface import RangeHistoryInterface
from backend.app.use_cases.strategy_lab_service import StrategyLabService
from backend.app.use_cases.equity_log import EquityLog
from backend.app.use_cases.position_exits import PositionExits
from backend.app.use_cases.pre_trade_risk import PreTradeRisk
from backend.app.use_cases.trading_session import TradingSession
from backend.app.sdk.broker_api import BrokerAPI
from backend.app.interface_adapters.controllers.market_data_controller import MarketDataController
from backend.app.interface_adapters.market_data_providers.alpaca_market_data_adapter import (
    AlpacaMarketDataAdapter,
)
from backend.app.interface_adapters.market_data_providers.csv_market_data_adapter import (
    CsvMarketDataAdapter,
)
from backend.app.interface_adapters.market_data_providers.market_data_provider_adapter import (
    MarketDataProviderAdapter,
)
from backend.app.interface_adapters.market_data_providers.mock_market_data_adapter import (
    MockMarketDataAdapter,
)
from backend.app.interface_adapters.presenters.market_data_presenters import (
    GetHistoricalDataPresenter,
    GetLiveQuotePresenter,
    SearchSecuritiesPresenter,
)
from backend.app.use_cases.get_historical_data.get_historical_data_interactor import (
    GetHistoricalDataInteractor,
)
from backend.app.use_cases.get_live_quote.get_live_quote_interactor import GetLiveQuoteInteractor
from backend.app.use_cases.search_securities.search_securities_interactor import (
    SearchSecuritiesInteractor,
)


def build_document_store(
    backend: Optional[str] = None,
    data_dir: str | Path = "data/nosql",
    mongo_uri: Optional[str] = None,
) -> DocumentStoreInterface:
    """Select the NoSQL storage backend without touching domain or use cases."""
    choice = (backend or os.getenv("VB_STORE_BACKEND", "json")).strip().lower()
    if choice == "memory":
        return InMemoryDocumentStore()
    if choice == "json":
        return JsonFileDocumentStore(base_dir=data_dir)
    if choice == "mongo":
        uri = mongo_uri or os.getenv("MONGODB_URI", "mongodb://localhost:27017")
        return MongoDocumentStore(uri=uri)
    raise ValueError(f"Unknown store backend: {choice!r}")


def build_market_data_provider(
    provider: Optional[str] = None,
    csv_dir: str | Path = "data/csv",
) -> MarketDataProviderAdapter:
    """Select the market-data feed adapter without touching domain or use cases."""
    choice = (provider or os.getenv("VB_DATA_PROVIDER", "mock")).strip().lower()
    if choice == "mock":
        return MockMarketDataAdapter()
    if choice == "csv":
        return CsvMarketDataAdapter(csv_dir=csv_dir)
    if choice == "alpaca":
        return AlpacaMarketDataAdapter()
    raise ValueError(f"Unknown market-data provider: {choice!r}")


def build_market_data_controller(
    store: Optional[DocumentStoreInterface] = None,
    provider: Optional[MarketDataProviderAdapter] = None,
    store_backend: Optional[str] = None,
    provider_backend: Optional[str] = None,
) -> MarketDataController:
    """Composition root wiring store + provider -> MarketDataAccess -> interactors -> controller."""
    resolved_store = store or build_document_store(backend=store_backend)
    resolved_provider = provider or build_market_data_provider(provider=provider_backend)
    data_access = MarketDataAccess(store=resolved_store, provider=resolved_provider)

    hist_presenter = GetHistoricalDataPresenter()
    quote_presenter = GetLiveQuotePresenter()
    search_presenter = SearchSecuritiesPresenter()

    return MarketDataController(
        historical_interactor=GetHistoricalDataInteractor(hist_presenter, data_access),
        historical_presenter=hist_presenter,
        live_quote_interactor=GetLiveQuoteInteractor(quote_presenter, data_access),
        live_quote_presenter=quote_presenter,
        search_interactor=SearchSecuritiesInteractor(search_presenter, data_access),
        search_presenter=search_presenter,
    )


def build_paper_broker(
    user_id: str, *, store: Optional[DocumentStoreInterface] = None,
    provider: Optional[MarketDataProviderAdapter] = None, store_backend: Optional[str] = None,
    data_dir: str | Path = "data/nosql",
) -> BrokerAPI:
    """Open an account using local simulated quotes by default, even when live feed variables are set."""
    resolved_store = store if store is not None else build_document_store(store_backend or "json", data_dir)
    resolved_provider = provider if provider is not None else MockMarketDataAdapter()
    return BrokerAPI(
        user_id, PaperAccountDataAccess(resolved_store), PaperBrokerAdapter(resolved_provider),
        build_market_data_controller(store=resolved_store, provider=resolved_provider),
    )


def build_trading_session(
    store: DocumentStoreInterface, *, mode: str = "debug", feed=None, broker=None,
    strategies_dir: Optional[str | Path] = None, gateway=None,
) -> TradingSession:
    """Assemble a trading session from its parts. Pass ``feed`` for a market that moves on its own; leave it out for a
    simulation that is stepped by hand, which tests and scripts rely on. A ``broker`` of None means a simulated account
    funded with paper money."""
    stepper = None
    if feed is None:
        clock = store.get_document("terminal_clock", "paper") or {"version": 0, "tick": 0}
        feed = TerminalSimulation(clock["tick"])
        stepper = ClockStepper(store, feed)
    if broker is None:
        broker = build_paper_broker("browser-paper", store=store, provider=feed)
        broker.deposit_funds("100000", request_id="initial-browser-paper-funds")
    registry = StrategyRegistry(strategies_dir) if strategies_dir else StrategyRegistry()
    valuation = AccountValuation(broker, feed)
    risk = PreTradeRisk(store, valuation.equity)
    runner = StrategyRunner(store, broker, feed, registry, risk=risk)
    runner.reconcile()
    performance_source = (SimulatedTapePerformance(store, feed, broker) if mode == "debug"
                          else EquityLogPerformance(EquityLog(store), feed))
    return TradingSession(mode=mode, feed=feed, broker=broker, registry=registry, risk=risk, exits=PositionExits(store),
                          runner=runner, performance_source=performance_source, valuation=valuation,
                          lab=build_lab_service(store, feed, registry), stepper=stepper, gateway=gateway)


def build_lab_service(store: DocumentStoreInterface, feed, registry) -> StrategyLabService:
    """Wire the strategy lab to a market feed's date-range history."""
    def bars_provider(symbol: str, interval: str, start_ts: int, end_ts: int) -> list[dict]:
        if not isinstance(feed, RangeHistoryInterface):
            raise ValueError("This market cannot supply history for a date range")
        return lab_candles(feed, symbol, interval, start_ts, end_ts)
    profiles = ProfileStore(store)
    lab = StrategyLab(registry, bars_provider, now=lambda: feed.clock, profiles=profiles,  # "now" is the market's time
                      parallel=ParallelBacktests(registry))
    return StrategyLabService(lab, JobManager(), profiles, registry, lab.now)
