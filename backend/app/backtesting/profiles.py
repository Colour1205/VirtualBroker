"""Saved parameter sets ("profiles") found by the strategy lab. Strategy files are never edited."""
from __future__ import annotations

import time
import uuid
from typing import Callable

from backend.app.data_access.document_store_interface import DocumentStoreInterface

COLLECTION = "strategy_profiles"
PUBLIC_FIELDS = ("strategy", "name", "params", "symbol", "interval", "window", "metrics", "objective",
                 "source", "created_at")


class ProfileStore:
    def __init__(self, store: DocumentStoreInterface, now: Callable[[], float] = time.time):
        self.store, self.now = store, now

    def save(self, strategy: str, name: str, params: dict, symbol: str, interval: str, window: dict,
             metrics: dict, objective: str, source: str) -> dict:
        if not isinstance(name, str) or not name.strip() or len(name.strip()) > 80:
            raise ValueError("Give the profile a name of up to 80 characters")
        profile_id = uuid.uuid4().hex[:12]
        document = {"_id": profile_id, "strategy": strategy, "name": name.strip(), "params": dict(params),
                    "symbol": symbol, "interval": interval, "window": window, "metrics": metrics,
                    "objective": objective, "source": source, "created_at": int(self.now())}
        self.store.insert_one(COLLECTION, document)
        return self._public(document)

    def save_validated(self, registry, strategy: str, name: str, params: dict, symbol: str, interval: str,
                       window: dict, metrics: dict, objective: str, source: str) -> dict:
        """Like ``save`` but runs the params through the strategy's own validation first."""
        clean = registry.create(strategy, params).p
        return self.save(strategy, name, clean, symbol, interval, window, metrics, objective, source)

    def list(self, strategy: str | None = None) -> list[dict]:
        rows = self.store.find(COLLECTION, predicate=lambda d: not d.get("deleted") and (not strategy or d["strategy"] == strategy),
                               sort_key=lambda d: d["created_at"], reverse=True)
        return [self._public(row) for row in rows]

    def get(self, profile_id: str) -> dict | None:
        row = self.store.get_document(COLLECTION, profile_id)
        return self._public(row) if row and not row.get("deleted") else None

    def delete(self, profile_id: str) -> bool:
        # The document store port has no delete, so rows are tombstoned instead.
        row = self.store.get_document(COLLECTION, profile_id)
        if row is None or row.get("deleted"):
            return False
        self.store.upsert_many(COLLECTION, [{**row, "deleted": True}])
        return True

    @staticmethod
    def _public(document: dict) -> dict:
        return {"id": document["_id"], **{key: document[key] for key in PUBLIC_FIELDS}}
