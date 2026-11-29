from __future__ import annotations

import json
import os
from contextlib import contextmanager
from tempfile import NamedTemporaryFile
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from .document_store_interface import DocumentStoreInterface


@contextmanager
def _collection_lock(path: Path):
    # Keep a stable lock file because the data file itself is atomically replaced.
    with path.open("a+b") as handle:
        if os.name == "nt":
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl

            fcntl.flock(handle, fcntl.LOCK_EX)
        yield  # Closing the handle releases the OS lock, including on exceptions.


class JsonFileDocumentStore(DocumentStoreInterface):
    """
    Zero-dependency local NoSQL document store backed by newline-delimited JSON (.ndjson).
    Uses the exact same collection & document schema as MongoDB so migrating later
    requires zero changes to domain entities or use cases.
    """

    def __init__(self, base_dir: str | Path = "data/nosql") -> None:
        self._base_dir = Path(base_dir)
        self._base_dir.mkdir(parents=True, exist_ok=True)

    def _collection_path(self, collection: str) -> Path:
        safe_name = collection.replace("/", "_").replace("..", "_")
        return self._base_dir / f"{safe_name}.ndjson"

    def _read_all(self, collection: str) -> List[Dict[str, Any]]:
        path = self._collection_path(collection)
        if not path.exists():
            return []
        docs: List[Dict[str, Any]] = []
        with path.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line:
                    docs.append(json.loads(line))
        return docs

    def _write_all(self, collection: str, docs: List[Dict[str, Any]]) -> None:
        path = self._collection_path(collection)
        with NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
            temp_path = Path(tmp.name)
        try:
            with temp_path.open("w", encoding="utf-8") as fh:
                for doc in docs:
                    fh.write(json.dumps(doc, separators=(",", ":")) + "\n")
                fh.flush()
                os.fsync(fh.fileno())
            temp_path.replace(path)
        finally:
            temp_path.unlink(missing_ok=True)

    def get_document(self, collection: str, key: str) -> Optional[Dict[str, Any]]:
        with _collection_lock(self._collection_path(collection).with_suffix(".lock")):
            return super().get_document(collection, key)

    def compare_and_swap(self, collection: str, document: dict, expected_version: int) -> bool:
        with _collection_lock(self._collection_path(collection).with_suffix(".lock")):
            current = super().get_document(collection, document["_id"])
            if (current["version"] if current else 0) != expected_version:
                return False
            self.upsert_many(collection, [document])
            return True

    def insert_one(self, collection: str, document: Dict[str, Any]) -> None:
        path = self._collection_path(collection)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(document, separators=(",", ":")) + "\n")

    def insert_many(
        self,
        collection: str,
        documents: List[Dict[str, Any]],
        dedupe_key: Optional[Callable[[Dict[str, Any]], Any]] = None,
    ) -> int:
        if not documents:
            return 0
        existing_keys = set()
        if dedupe_key is not None:
            existing_keys = {dedupe_key(d) for d in self._read_all(collection)}

        to_append: List[Dict[str, Any]] = []
        for doc in documents:
            if dedupe_key is not None:
                k = dedupe_key(doc)
                if k in existing_keys:
                    continue
                existing_keys.add(k)
            to_append.append(doc)

        if to_append:
            path = self._collection_path(collection)
            with path.open("a", encoding="utf-8") as fh:
                for doc in to_append:
                    fh.write(json.dumps(doc, separators=(",", ":")) + "\n")
        return len(to_append)

    def upsert_many(
        self,
        collection: str,
        documents: List[Dict[str, Any]],
        key_field: str = "_id",
    ) -> int:
        if not documents:
            return 0
        docs = self._read_all(collection)
        index_by_key = {doc.get(key_field): i for i, doc in enumerate(docs) if key_field in doc}
        for doc in documents:
            k = doc.get(key_field)
            if k in index_by_key:
                docs[index_by_key[k]] = doc
            else:
                index_by_key[k] = len(docs)
                docs.append(doc)
        self._write_all(collection, docs)
        return len(documents)

    def find(
        self,
        collection: str,
        predicate: Optional[Callable[[Dict[str, Any]], bool]] = None,
        sort_key: Optional[Callable[[Dict[str, Any]], Any]] = None,
        reverse: bool = False,
        limit: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        docs = self._read_all(collection)
        if predicate is not None:
            docs = [d for d in docs if predicate(d)]
        if sort_key is not None:
            docs.sort(key=sort_key, reverse=reverse)
        if limit is not None:
            docs = docs[:limit]
        return docs
