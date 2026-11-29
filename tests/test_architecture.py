"""Guards for the layering rules, so the structure cannot quietly drift."""
import ast
import tempfile
import unittest
from pathlib import Path

from backend.app.data_access.in_memory_document_store import InMemoryDocumentStore
from backend.app.data_access.sqlite_bar_archive import SqliteBarArchive
from backend.app.interface_adapters.brokers.ibkr_live_broker import LiveBroker
from backend.app.interface_adapters.market_data_providers.ibkr_market_feed import IbkrFeed
from backend.app.interface_adapters.market_data_providers.live_simulation import LiveSimulation
from backend.app.interface_adapters.market_data_providers.price_models import BridgedNoiseModel, PRICE_MODELS
from backend.app.interface_adapters.market_data_providers.terminal_simulation import TerminalSimulation
from backend.app.interface_adapters.market_data_providers.clock_stepper import ClockStepper
from backend.app.interface_adapters.performance.equity_log_performance import EquityLogPerformance
from backend.app.interface_adapters.performance.simulated_tape_performance import SimulatedTapePerformance
from backend.app.sdk.broker_api import BrokerAPI
from backend.app.sdk.strategy_loader import StrategyRegistry
from backend.app.session_builders import default_session_builders
from backend.app.use_cases.bar_archive_interface import BarArchiveInterface
from backend.app.use_cases.equity_log import EquityLog
from backend.app.use_cases.history_source_interface import HistorySourceInterface
from backend.app.use_cases.market_feed_interface import (MarketFeedInterface, RangeHistoryInterface,
                                                         StreamingMarketFeedInterface)
from backend.app.use_cases.performance_source_interface import PerformanceSourceInterface
from backend.app.use_cases.price_model_interface import PriceModelInterface
from backend.app.use_cases.session_builder_interface import SessionBuilderInterface
from backend.app.use_cases.stepped_clock_interface import SteppedClockInterface
from backend.app.use_cases.strategy_registry_interface import StrategyRegistryInterface
from backend.app.use_cases.trading_broker_interface import TradingBrokerInterface
from backend.server import Terminal

ROOT = Path(__file__).resolve().parents[1] / "backend" / "app"


class StubGateway:
    readonly, connected, account_id = False, True, "DU1"

    def call(self, fn, timeout=15):
        return []

    def stop(self):
        pass


class ImplementationsMatchTheirInterfacesTests(unittest.TestCase):
    def test_market_feeds(self):
        store = InMemoryDocumentStore()
        stepped, live, ibkr = TerminalSimulation(0), LiveSimulation(), IbkrFeed(StubGateway(), store)
        for feed in (stepped, live, ibkr):
            self.assertIsInstance(feed, MarketFeedInterface, type(feed).__name__)
        self.assertNotIsInstance(stepped, StreamingMarketFeedInterface)  # a stepped market has nothing to push
        self.assertIsInstance(live, StreamingMarketFeedInterface)
        self.assertIsInstance(ibkr, StreamingMarketFeedInterface)
        self.assertIsInstance(live, RangeHistoryInterface)

    def test_history_archive_and_source(self):
        with tempfile.TemporaryDirectory() as folder:
            archive = SqliteBarArchive(Path(folder) / "bars.sqlite")
            try:
                self.assertIsInstance(archive, BarArchiveInterface)
            finally:
                archive.close()
        self.assertIsInstance(IbkrFeed(StubGateway(), InMemoryDocumentStore()), HistorySourceInterface)

    def test_brokers(self):
        session = Terminal(InMemoryDocumentStore())
        self.assertIsInstance(session.broker, TradingBrokerInterface)
        self.assertIsInstance(session.broker, BrokerAPI)
        store = InMemoryDocumentStore()
        self.assertIsInstance(LiveBroker(StubGateway(), IbkrFeed(StubGateway(), store), store), TradingBrokerInterface)

    def test_price_models_registry_builders_and_performance_sources(self):
        for cls in PRICE_MODELS.values():
            self.assertIsInstance(cls({}, 0, lambda s, m: 1.0), PriceModelInterface, cls.__name__)
        self.assertIsInstance(BridgedNoiseModel({}, 0, lambda s, m: 1.0), PriceModelInterface)
        self.assertIsInstance(StrategyRegistry(), StrategyRegistryInterface)
        store, feed = InMemoryDocumentStore(), TerminalSimulation(0)
        self.assertIsInstance(ClockStepper(store, feed), SteppedClockInterface)
        self.assertIsInstance(EquityLogPerformance(EquityLog(store), feed), PerformanceSourceInterface)
        session = Terminal(store)
        self.assertIsInstance(SimulatedTapePerformance(store, feed, session.broker), PerformanceSourceInterface)
        with tempfile.TemporaryDirectory() as folder:
            builders = default_session_builders(folder)
            self.assertEqual({b.mode for b in builders}, {"debug", "paper", "live"})
            for builder in builders:
                self.assertIsInstance(builder, SessionBuilderInterface)


def imported_modules(path: Path) -> set:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module)
        elif isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
    return found


class DependencyRuleTests(unittest.TestCase):
    """Dependencies point inward: domain <- use cases <- adapters <- the web server."""

    OUTER = ("backend.server", "backend.app.interface_adapters", "backend.app.data_access", "backend.app.session_builders",
             "backend.app.app_factory")

    def violations(self, folder: Path, forbidden: tuple, pattern="*.py"):
        bad = []
        for path in sorted(folder.glob(pattern)):
            for module in imported_modules(path):
                if module.startswith(forbidden):
                    bad.append(f"{path.relative_to(ROOT)} imports {module}")
        return bad

    def test_domain_depends_on_nothing_outside_itself(self):
        forbidden = ("backend.app.use_cases", "backend.app.sdk", *self.OUTER)
        self.assertEqual(self.violations(ROOT / "domain", forbidden), [])
        self.assertEqual(self.violations(ROOT / "domain" / "value_objects", forbidden), [])

    def test_use_cases_do_not_import_adapters_storage_or_the_server(self):
        allowed_exceptions = {"paper_account_data_access_interface.py"}  # an interface that only names a storage type
        bad = [line for line in self.violations(ROOT / "use_cases", self.OUTER)
               if not any(name in line for name in allowed_exceptions)]
        self.assertEqual(bad, [])
        for package in sorted((ROOT / "use_cases").iterdir()):
            if package.is_dir() and package.name != "__pycache__":
                self.assertEqual(self.violations(package, self.OUTER), [], package.name)

    def test_the_web_server_reaches_the_app_only_through_the_factory_hub_and_adapters(self):
        modules = imported_modules(ROOT.parent / "server.py")
        self.assertFalse([m for m in modules if m.startswith(("backend.app.domain", "backend.app.data_access"))])


if __name__ == "__main__":
    unittest.main()
