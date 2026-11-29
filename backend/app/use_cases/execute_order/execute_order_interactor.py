from backend.app.domain.paper_account import PaperAccount
from backend.app.domain.value_objects.order_status import OrderStatus
from backend.app.use_cases.broker_execution_adapter import BrokerExecutionAdapter
from backend.app.use_cases.paper_use_case import PaperUseCase

from .execute_order_data_access_interface import ExecuteOrderDataAccessInterface
from .execute_order_input_data import ExecuteOrderInputData
from .execute_order_output_boundary import ExecuteOrderOutputBoundary
from .execute_order_output_data import ExecuteOrderOutputData


class ExecuteOrderInteractor(PaperUseCase[ExecuteOrderInputData, ExecuteOrderOutputData]):
    def __init__(
        self, presenter: ExecuteOrderOutputBoundary | None, data_access: ExecuteOrderDataAccessInterface,
        broker: BrokerExecutionAdapter,
    ):
        self.presenter = presenter
        self.data_access = data_access
        self.broker = broker

    def handle(self, request: ExecuteOrderInputData) -> ExecuteOrderOutputData:
        def execute_once(account: PaperAccount):
            order = account.order(request.order_id)
            if order.filled():
                return order
            if order.order_status != OrderStatus.NEW:
                raise ValueError("Only an open order can execute")
            price = self.broker.evaluate(order)
            if price is not None:
                account.fill(order, price)
            return order

        return ExecuteOrderOutputData(self.data_access.update(request.user_id, execute_once))
