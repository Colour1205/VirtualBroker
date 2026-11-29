from __future__ import annotations

from backend.app.data_access.document_store_interface import DocumentStoreInterface


class ClockStepper:
    """Steps a ``TerminalSimulation`` by hand and remembers where it got to, so tests and scripts stay deterministic."""

    def __init__(self, store: DocumentStoreInterface, feed):
        self.store, self.feed = store, feed
        self.version = (store.get_document("terminal_clock", "paper") or {"version": 0})["version"]

    def advance(self) -> int:
        next_tick = self.feed.tick + 1
        doc = {"_id": "paper", "version": self.version + 1, "tick": next_tick}
        if not self.store.compare_and_swap("terminal_clock", doc, self.version):
            raise ValueError("Another server advanced this session. Restart this server to reconnect.")
        self.version += 1
        self.feed.seek(next_tick)
        return next_tick
