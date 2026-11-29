"""Pushes live candles and quotes to every connected browser.

The market feed owns the price ticks. This hub only samples the forming candle for each client's chart
about 25 times a second and sends it when it changed, plus watchlist quotes about 8 times a second. Longer
candles are grouped by the feed, never by the browser.
"""
from __future__ import annotations

import json
import sys
import threading
import time

from backend.app.use_cases.market_feed_interface import StreamingMarketFeedInterface

CANDLE_SECONDS = 0.04
QUOTE_SECONDS = 0.12


class StreamHub:
    def __init__(self, hub):
        self.hub = hub  # anything exposing .terminal and .epoch
        self.connections: set = set()
        self.lock = threading.Lock()
        self.stop_event = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True, name="stream-hub")
        self._quotes_json = None

    def start(self):
        self.thread.start()

    def stop(self):
        self.stop_event.set()

    def register(self, connection):
        connection.epoch = self.hub.epoch
        with self.lock:
            self.connections.add(connection)

    def unregister(self, connection):
        with self.lock:
            self.connections.discard(connection)

    def subscribe(self, connection, symbol, interval):
        """Validate a subscription, send the candle history, then start streaming updates."""
        feed = self.hub.terminal.feed
        if not isinstance(feed, StreamingMarketFeedInterface) or symbol not in feed.securities or interval not in feed.intervals:
            raise ValueError("This chart cannot be streamed")
        connection.last_bar = None
        connection.subscription = (symbol, interval)
        connection.epoch = self.hub.epoch
        self._send_snapshot(connection, feed)

    def _send_snapshot(self, connection, feed):
        """Send the candle history. A feed whose history is still being prepared sends what exists now; the chart is
        sent again as more arrives (see ``_publish``), like a market feed that has no data for a moment."""
        symbol, interval = connection.subscription
        revision = getattr(feed, "revision", 0)  # read first, so anything stored meanwhile triggers another send
        wanted = feed.chart_bars(interval) if hasattr(feed, "chart_bars") else 300
        bars = feed.chart(symbol, interval, None, wanted)
        wanted = wanted if hasattr(feed, "chart_bars") else len(bars)
        connection.partial, connection.revision, connection.resent_at = len(bars) < wanted, revision, time.time()
        connection.send_text(json.dumps({"type": "snapshot", "symbol": symbol, "interval": interval, "bars": bars}, allow_nan=False))

    def _run(self):
        elapsed = 0.0
        while not self.stop_event.wait(CANDLE_SECONDS):
            elapsed += CANDLE_SECONDS
            try:
                self._publish(elapsed >= QUOTE_SECONDS)
            except Exception as exc:  # a failing feed must not kill streaming for the next tick
                print(f"Stream error: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
            if elapsed >= QUOTE_SECONDS:
                elapsed = 0.0

    def _publish(self, with_quotes: bool):
        with self.lock:
            connections = [c for c in self.connections if c.alive]
        if not connections:
            return
        terminal = self.hub.terminal
        feed = terminal.feed
        if not isinstance(feed, StreamingMarketFeedInterface):
            return
        stale = []
        for connection in connections:
            if connection.epoch != self.hub.epoch:  # the trading mode changed under this client
                connection.subscription, connection.last_bar, connection.epoch = None, None, self.hub.epoch
                connection.send_text(json.dumps({"type": "reset", "mode": terminal.mode}))
                continue
            if connection.subscription is None:
                continue
            symbol, interval = connection.subscription
            if connection.partial and getattr(feed, "revision", 0) != connection.revision and time.time() - connection.resent_at >= 1.0:
                self._send_snapshot(connection, feed)
            bar = feed.bar_now(symbol, interval)
            if bar is None or bar == connection.last_bar:
                continue
            connection.last_bar = bar
            if not connection.send_text(json.dumps({"type": "candle", "symbol": symbol, "interval": interval, "bar": bar}, allow_nan=False)):
                stale.append(connection)
        if with_quotes:
            payload = json.dumps({"type": "quotes", "mode": terminal.mode, "clock": feed.clock, "quotes": feed.quotes()}, allow_nan=False)
            for connection in connections:
                if connection.epoch == self.hub.epoch and not connection.send_text(payload):
                    stale.append(connection)
        for connection in stale:
            self.unregister(connection)
