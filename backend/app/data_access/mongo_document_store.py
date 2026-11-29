from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional

from .document_store_interface import DocumentStoreInterface


class MongoDocumentStore(DocumentStoreInterface):
    """
    Drop-in MongoDB adapter implementing DocumentStoreInterface.
    Requires `pymongo` only when instantiated; swap this in at app_factory.py
    when you connect a local Docker MongoDB or MongoDB Atlas cluster.
    """

    def __init__(self, uri: str, db_name: str = "virtualbroker") -> None:
        try:
            from pymongo import MongoClient  # type: ignore
        except ImportError as exc:
            raise RuntimeError(
                "pymongo is required for MongoDocumentStore. Install with `pip install pymongo`."
            ) from exc
        self._client = MongoClient(uri)
        self._db = self._client[db_name]
        self._bootstrap_collections()

    def _bootstrap_collections(self) -> None:
        existing = set(self._db.list_collection_names())
        if "ohlcv_bars" not in existing:
            self._db.create_collection(
                "ohlcv_bars",
                timeseries={"timeField": "ts", "metaField": "meta", "granularity": "minutes"},
            )
        if "live_ticks" not in existing:
            self._db.create_collection(
                "live_ticks",
                timeseries={"timeField": "ts", "metaField": "meta", "granularity": "seconds"},
                expireAfterSeconds=604800,
            )

    def insert_one(self, collection: str, document: Dict[str, Any]) -> None:
        self._db[collection].insert_one(dict(document))

    def get_document(self, collection: str, key: str) -> Optional[Dict[str, Any]]:
        return self._db[collection].find_one({"_id": key})

    def compare_and_swap(self, collection: str, document: dict, expected_version: int) -> bool:
        from pymongo.errors import DuplicateKeyError

        if expected_version == 0:
            try:
                self.insert_one(collection, document)
                return True
            except DuplicateKeyError:
                return False
        result = self._db[collection].replace_one(
            {"_id": document["_id"], "version": expected_version}, document
        )
        return result.matched_count == 1

    def insert_many(
        self,
        collection: str,
        documents: List[Dict[str, Any]],
        dedupe_key: Optional[Callable[[Dict[str, Any]], Any]] = None,
    ) -> int:
        if not documents:
            return 0
        result = self._db[collection].insert_many([dict(d) for d in documents], ordered=False)
        return len(result.inserted_ids)

    def upsert_many(
        self,
        collection: str,
        documents: List[Dict[str, Any]],
        key_field: str = "_id",
    ) -> int:
        count = 0
        col = self._db[collection]
        for doc in documents:
            if key_field in doc:
                col.replace_one({key_field: doc[key_field]}, dict(doc), upsert=True)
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
        docs = list(self._db[collection].find({}))
        if predicate is not None:
            docs = [d for d in docs if predicate(d)]
        if sort_key is not None:
            docs.sort(key=sort_key, reverse=reverse)
        if limit is not None:
            docs = docs[:limit]
        return docs
