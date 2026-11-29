from collections.abc import Callable

from backend.app.domain.order import Order
from backend.app.domain.paper_account import PaperAccount
from backend.app.domain.value_objects.money import Money
from backend.app.use_cases.paper_account_data_access_interface import T

from .document_store_interface import DocumentStoreInterface


class PaperAccountDataAccess:
    collection = "paper_accounts"

    def __init__(self, store: DocumentStoreInterface):
        self.store = store

    def _read(self, user_id: str) -> tuple[PaperAccount, int]:
        if not isinstance(user_id, str) or not user_id.strip():
            raise ValueError("Paper account ID is required")
        doc = self.store.get_document(self.collection, user_id)
        if doc is None:
            return PaperAccount(user_id), 0
        orders = {row["order_id"]: Order.from_document(row) for row in doc["orders"]}
        return PaperAccount(user_id, Money(doc["balance"]), orders, doc["fills"], doc["receipts"]), doc["version"]

    def load(self, user_id: str) -> PaperAccount:
        return self._read(user_id)[0]

    def update(self, user_id: str, change: Callable[[PaperAccount], T]) -> T:
        for _ in range(32):
            account, version = self._read(user_id)
            result = change(account)
            doc = {
                "_id": user_id, "version": version + 1, "balance": str(account.balance.to_decimal()),
                "orders": [order.to_document() for order in account.orders.values()],
                "fills": account.fill_sequence, "receipts": account.receipts,
            }
            if self.store.compare_and_swap(self.collection, doc, version):
                return result
        raise RuntimeError("Concurrent paper account updates exceeded the retry limit")
