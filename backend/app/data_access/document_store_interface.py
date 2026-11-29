from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional


class DocumentStoreInterface:
    """NoSQL document-store port (MongoDB-shaped) so storage backends are 100% swappable."""

    def insert_one(self, collection: str, document: Dict[str, Any]) -> None:
        raise NotImplementedError

    def insert_many(
        self,
        collection: str,
        documents: List[Dict[str, Any]],
        dedupe_key: Optional[Callable[[Dict[str, Any]], Any]] = None,
    ) -> int:
        raise NotImplementedError

    def upsert_many(
        self,
        collection: str,
        documents: List[Dict[str, Any]],
        key_field: str = "_id",
    ) -> int:
        raise NotImplementedError

    def find(
        self,
        collection: str,
        predicate: Optional[Callable[[Dict[str, Any]], bool]] = None,
        sort_key: Optional[Callable[[Dict[str, Any]], Any]] = None,
        reverse: bool = False,
        limit: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        raise NotImplementedError

    def find_latest(
        self,
        collection: str,
        predicate: Optional[Callable[[Dict[str, Any]], bool]] = None,
        sort_key: Optional[Callable[[Dict[str, Any]], Any]] = None,
    ) -> Optional[Dict[str, Any]]:
        results = self.find(collection, predicate=predicate, sort_key=sort_key, reverse=True, limit=1)
        return results[0] if results else None

    def get_document(self, collection: str, key: str) -> Optional[Dict[str, Any]]:
        rows = self.find(collection, predicate=lambda doc: doc["_id"] == key, limit=1)
        return rows[0] if rows else None

    def compare_and_swap(self, collection: str, document: dict, expected_version: int) -> bool:
        """Atomically replace by _id if version matches. Version zero denotes an absent row."""
        raise NotImplementedError

