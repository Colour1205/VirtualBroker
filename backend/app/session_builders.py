"""Composition root for the three trading modes. Each builder implements ``SessionBuilderInterface``.

debug : simulated prices that tick every millisecond, simulated orders and fake money.
paper : real market data from Interactive Brokers (read-only connection), simulated orders and fake money.
live  : real market data and real orders through Interactive Brokers.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Callable, Optional

from backend.app.app_factory import build_trading_session
from backend.app.data_access.json_file_document_store import JsonFileDocumentStore
from backend.app.data_access.sqlite_bar_archive import SqliteBarArchive
from backend.app.data_access.sqlite_option_archive import SqliteOptionArchive
from backend.app.use_cases.option_book import OptionBook
from backend.app.interface_adapters.market_data_providers.ibkr_options import IbkrOptions
from backend.app.interface_adapters.market_data_providers.sim_options import SimOptions
from backend.app.use_cases.history_backfiller import HistoryBackfiller
from backend.app.interface_adapters.market_data_providers.live_simulation import LiveSimulation, TickEngine
from backend.app.interface_adapters.market_data_providers.price_models import resolve_price_model
from backend.app.interface_adapters.market_data_providers.simulation_pregenerator import SimulationPregenerator
from backend.app.interface_adapters.schedulers.pulse_clock import PulseClock
from backend.app.use_cases.session_builder_interface import SessionBuilderInterface
from backend.app.use_cases.session_hub import Hub

GatewayFactory = Callable[[str], object]


def default_gateway_factory(mode: str):
    """Connect to TWS or IB Gateway. Paper mode only reads market data, so its connection is read-only."""
    from backend.app.interface_adapters.brokers.ibkr_gateway import IbkrGateway
    gateway = IbkrGateway(
        host=os.getenv("VB_IBKR_HOST", "127.0.0.1"), port=int(os.getenv("VB_IBKR_PORT", "7496")),
        client_id=int(os.getenv("VB_IBKR_CLIENT_ID", "17")) + (1 if mode == "live" else 0), readonly=mode != "live")
    gateway.start()
    return gateway


class DebugSessionBuilder:
    mode = "debug"

    def __init__(self, data_dir: Path, pulse_seconds: float, strategies_dir, price_model):
        self.data_dir, self.pulse_seconds, self.strategies_dir, self.price_model = data_dir, pulse_seconds, strategies_dir, price_model

    def build(self):
        store = JsonFileDocumentStore(self.data_dir)
        # One archive per price model: candles from one generator must never sit beside another's prices.
        model = resolve_price_model(self.price_model)
        archive = SqliteBarArchive(self.data_dir / "sim" / model.name / "bars.sqlite")
        try:
            feed = LiveSimulation(store=store, model=model, archive=archive)
            session = build_trading_session(store, mode="debug", feed=feed, strategies_dir=self.strategies_dir)
        except Exception:
            archive.close()
            raise
        pregenerator = SimulationPregenerator(feed, archive, lambda: list(feed.securities))
        session.threads = [TickEngine(feed), PulseClock(session, self.pulse_seconds), pregenerator]
        session.pregenerator = pregenerator
        session.options = SimOptions(feed)
        session.option_book = OptionBook(store, session.broker, session.options, lock=session.lock)
        session.valuation.options = session.option_book
        session.closers.append(archive.close)
        return session


class _IbkrSessionBuilder:
    """Shared by the two modes that read the real market through Interactive Brokers."""
    mode = ""
    last_close_fallback = False

    def __init__(self, data_dir: Path, pulse_seconds: float, strategies_dir, gateway_factory: GatewayFactory):
        self.data_dir, self.pulse_seconds, self.strategies_dir, self.gateway_factory = data_dir, pulse_seconds, strategies_dir, gateway_factory

    def broker_for(self, gateway, feed, store):
        """None means the simulated ledger. Live overrides this to send real orders."""
        return None

    def build(self):
        from backend.app.interface_adapters.market_data_providers.ibkr_market_feed import IbkrFeed
        store = JsonFileDocumentStore(self.data_dir / self.mode)
        gateway = self.gateway_factory(self.mode)  # raises ConnectionError when TWS cannot be reached
        archive = None
        try:
            archive = SqliteBarArchive(self.data_dir / "market" / "bars.sqlite")  # paper and live read the same market
            feed = IbkrFeed(gateway, store, archive=archive, last_close_fallback=self.last_close_fallback)
            backfiller = HistoryBackfiller(feed, archive, lambda: feed.symbols)
            session = build_trading_session(store, mode=self.mode, feed=feed, broker=self.broker_for(gateway, feed, store),
                                            strategies_dir=self.strategies_dir, gateway=gateway)
        except Exception:
            if archive is not None:
                archive.close()
            gateway.stop()
            raise
        session.threads = [PulseClock(session, self.pulse_seconds), backfiller]
        session.backfiller = backfiller
        option_archive = SqliteOptionArchive(self.data_dir / "market" / "options.sqlite")  # every chain fetched is kept
        session.options = IbkrOptions(gateway, feed, archive=option_archive)
        if self.mode != "live":  # live orders go to IBKR itself; the simulated option account is for paper trading
            session.option_book = OptionBook(store, session.broker, session.options, lock=session.lock)
            session.valuation.options = session.option_book
        session.closers.append(option_archive.close)
        return session


class PaperSessionBuilder(_IbkrSessionBuilder):
    mode = "paper"
    last_close_fallback = True  # simulated orders may price off the last candle when TWS sends no tick; live never does


class LiveSessionBuilder(_IbkrSessionBuilder):
    mode = "live"

    def broker_for(self, gateway, feed, store):
        from backend.app.interface_adapters.brokers.ibkr_live_broker import LiveBroker
        return LiveBroker(gateway, feed, store)


def default_session_builders(data_dir, *, pulse_seconds: float = 0.25, gateway_factory: Optional[GatewayFactory] = None,
                             strategies_dir=None, price_model=None) -> list[SessionBuilderInterface]:
    data_dir = Path(data_dir)
    gateways = gateway_factory or default_gateway_factory
    return [DebugSessionBuilder(data_dir, pulse_seconds, strategies_dir, price_model),
            PaperSessionBuilder(data_dir, pulse_seconds, strategies_dir, gateways),
            LiveSessionBuilder(data_dir, pulse_seconds, strategies_dir, gateways)]


def build_hub(data_dir, *, pulse_seconds: float = 0.25, gateway_factory: Optional[GatewayFactory] = None,
              strategies_dir=None, price_model=None) -> Hub:
    """The production wiring. ``price_model`` is a developer setting; see price_models.py."""
    price_model = price_model or os.getenv("VB_PRICE_MODEL") or None
    return Hub(data_dir, default_session_builders(data_dir, pulse_seconds=pulse_seconds, gateway_factory=gateway_factory,
                                                  strategies_dir=strategies_dir, price_model=price_model))
