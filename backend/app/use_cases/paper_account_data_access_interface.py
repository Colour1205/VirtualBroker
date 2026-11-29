from collections.abc import Callable
from typing import Protocol, TypeVar

from backend.app.domain.paper_account import PaperAccount

T = TypeVar("T")


class PaperAccountReader(Protocol):
    def load(self, user_id: str) -> PaperAccount: ...


class PaperAccountWriter(PaperAccountReader, Protocol):
    def update(self, user_id: str, change: Callable[[PaperAccount], T]) -> T:
        """Apply a local account change atomically. The change may be retried on conflict."""
        ...
