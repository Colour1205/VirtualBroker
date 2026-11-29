from __future__ import annotations

from copy import deepcopy
from threading import Lock
from typing import Any, Callable, Dict, List, Optional

from .document_store_interface import DocumentStoreInterface


class InMemoryDocumentStore(DocumentStoreInterface):
    """Fast in-memory NoSQL document store for tests and prototyping."""

    def __init__(self) -> None:
        self._collections: Dict[str, List[Dict[str, Any]]] = {}
        self._version_lock = Lock()

    def compare_and_swap(self, collection: str, document: dict, expected_version: int) -> bool:
        with self._version_lock:
            current = self.get_document(collection, document["_id"])
            if (current["version"] if current else 0) != expected_version:
                return False
            self.upsert_many(collection, [document])
            return True

    def insert_one(self, collection: str, document: Dict[str, Any]) -> None:
        self._collections.setdefault(collection, []).append(deepcopy(document))

    def insert_many(
        self,
        collection: str,
        documents: List[Dict[str, Any]],
        dedupe_key: Optional[Callable[[Dict[str, Any]], Any]] = None,
    ) -> int:
        col = self._collections.setdefault(collection, [])
        existing_keys = {dedupe_key(d) for d in col} if dedupe_key else set()
        inserted = 0
        for doc in documents:
            if dedupe_key is not None:
                k = dedupe_key(doc)
                if k in existing_keys:
                    continue
                existing_keys.add(k)
            col.append(deepcopy(doc))
            inserted += 1
        return inserted

    def upsert_many(
        self,
        collection: str,
        documents: List[Dict[str, Any]],
        key_field: str = "_id",
    ) -> int:
        col = self._collections.setdefault(collection, [])
        index_by_key = {doc.get(key_field): i for i, doc in enumerate(col) if key_field in doc}
        count = 0
        for doc in documents:
            k = doc.get(key_field)
            if k in index_by_key:
                col[index_by_key[k]] = deepcopy(doc)
            else:
                index_by_key[k] = len(col)
                col.append(deepcopy(doc))
            count += 1
        return count

    def find(
        self,
        collection: str,
        predicate: Optional[Callable[[Dict[str, Any]], bool]] = None,
        sort_key: Optional[Callable[[Dict[str, Any]], Any]] = None,
        reverse: bool = False,
        limit: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        docs = self._collections.get(collection, [])
        if predicate is not None:
            docs = [d for d in docs if predicate(d)]
        else:
            docs = list(docs)
        if sort_key is not None:
            docs.sort(key=sort_key, reverse=reverse)
        if limit is not None:
            docs = docs[:limit]
        return [deepcopy(d) for d in docs]
