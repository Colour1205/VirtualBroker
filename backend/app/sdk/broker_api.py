from __future__ import annotations

from backend.app.domain.order import Order
from backend.app.domain.portfolio import Portfolio
from backend.app.domain.value_objects.money import Money, Number
from backend.app.domain.value_objects.order_side import OrderSide
from backend.app.domain.value_objects.order_type import OrderType
from backend.app.domain.value_objects.quantity import Quantity
from backend.app.interface_adapters.controllers.market_data_controller import MarketDataController
from backend.app.use_cases.broker_execution_adapter import BrokerExecutionAdapter
from backend.app.use_cases.paper_account_data_access_interface import PaperAccountWriter
from backend.app.use_cases.cancel_order.cancel_order_input_data import CancelOrderInputData
from backend.app.use_cases.cancel_order.cancel_order_interactor import CancelOrderInteractor
from backend.app.use_cases.deposit_funds.deposit_funds_input_data import DepositFundsInputData
from backend.app.use_cases.deposit_funds.deposit_funds_interactor import DepositFundsInteractor
from backend.app.use_cases.edit_order.edit_order_input_data import EditOrderInputData
from backend.app.use_cases.edit_order.edit_order_interactor import EditOrderInteractor
from backend.app.use_cases.execute_order.execute_order_input_data import ExecuteOrderInputData
from backend.app.use_cases.execute_order.execute_order_interactor import ExecuteOrderInteractor
from backend.app.use_cases.get_order_details.get_order_details_input_data import GetOrderDetailsInputData
from backend.app.use_cases.get_order_details.get_order_details_interactor import GetOrderDetailsInteractor
from backend.app.use_cases.get_order_history.get_order_history_input_data import GetOrderHistoryInputData
from backend.app.use_cases.get_order_history.get_order_history_interactor import GetOrderHistoryInteractor
from backend.app.use_cases.place_order.place_order_input_data import PlaceOrderInputData
from backend.app.use_cases.place_order.place_order_interactor import PlaceOrderInteractor
from backend.app.use_cases.withdraw_funds.withdraw_funds_input_data import WithdrawFundsInputData
from backend.app.use_cases.withdraw_funds.withdraw_funds_interactor import WithdrawFundsInteractor


class BrokerAPI:
    """Account-scoped Python API for simulated trading."""

    def __init__(self, user_id: str, accounts: PaperAccountWriter, broker: BrokerExecutionAdapter,
                 market_data: MarketDataController):
        self._user_id = user_id
        self._accounts = accounts
        self.market_data = market_data
        self._cancel_order = CancelOrderInteractor(None, accounts)
        self._deposit_funds = DepositFundsInteractor(None, accounts)
        self._edit_order = EditOrderInteractor(None, accounts)
        self._execute_order = ExecuteOrderInteractor(None, accounts, broker)
        self._get_order_details = GetOrderDetailsInteractor(None, accounts)
        self._get_order_history = GetOrderHistoryInteractor(None, accounts)
        self._place_order = PlaceOrderInteractor(None, accounts)
        self._withdraw_funds = WithdrawFundsInteractor(None, accounts)

    @property
    def balance(self) -> Money:
        return self._accounts.load(self._user_id).balance

    @property
    def portfolio(self) -> Portfolio:
        return self._accounts.load(self._user_id).portfolio()

    def deposit_funds(self, amount: Number, *, request_id: str | None = None) -> Money:
        request = DepositFundsInputData(self._user_id, Money(amount), request_id)
        return self._deposit_funds.execute(request).balance

    def withdraw_funds(self, amount: Number, *, request_id: str | None = None) -> Money:
        request = WithdrawFundsInputData(self._user_id, Money(amount), request_id)
        return self._withdraw_funds.execute(request).balance

    def place_order(self, symbol: str, side: str | OrderSide, quantity: Number, *,
                    order_type: str | OrderType = OrderType.MARKET, limit_price: Number | None = None,
                    stop_price: Number | None = None, request_id: str | None = None) -> Order:
        request = PlaceOrderInputData(
            self._user_id, symbol, OrderSide(side), OrderType(order_type), Quantity(quantity),
            Money(limit_price) if limit_price is not None else None,
            Money(stop_price) if stop_price is not None else None, request_id,
        )
        return self._place_order.execute(request).order

    def edit_order(self, order_id: str, *, quantity: Number | None = None,
                   limit_price: Number | None = None, stop_price: Number | None = None) -> Order:
        request = EditOrderInputData(
            self._user_id, order_id, Quantity(quantity) if quantity is not None else None,
            Money(limit_price) if limit_price is not None else None,
            Money(stop_price) if stop_price is not None else None,
        )
        return self._edit_order.execute(request).order

    def execute_order(self, order_id: str) -> Order:
        """Evaluate one quote. A pending stop or limit order can be evaluated again."""
        return self._execute_order.execute(ExecuteOrderInputData(self._user_id, order_id)).order

    def cancel_order(self, order_id: str) -> None:
        result = self._cancel_order.execute(CancelOrderInputData("", self._user_id, order_id))
        if not result.success:
            raise ValueError(result.message)

    def get_order_details(self, order_id: str) -> Order:
        return self._get_order_details.execute(GetOrderDetailsInputData(self._user_id, order_id)).order

    def get_order_history(self) -> tuple[Order, ...]:
        return self._get_order_history.execute(GetOrderHistoryInputData(self._user_id)).orders
