from backend.app.use_cases.paper_use_case import PaperUseCase

from .get_order_history_data_access_interface import GetOrderHistoryDataAccessInterface
from .get_order_history_input_data import GetOrderHistoryInputData
from .get_order_history_output_boundary import GetOrderHistoryOutputBoundary
from .get_order_history_output_data import GetOrderHistoryOutputData


class GetOrderHistoryInteractor(PaperUseCase[GetOrderHistoryInputData, GetOrderHistoryOutputData]):
    def __init__(
        self, presenter: GetOrderHistoryOutputBoundary | None, data_access: GetOrderHistoryDataAccessInterface,
    ):
        self.presenter = presenter
        self.data_access = data_access

    def handle(self, request: GetOrderHistoryInputData) -> GetOrderHistoryOutputData:
        account = self.data_access.load(request.user_id)
        orders = sorted(account.orders.values(), key=lambda order: order.time.get(), reverse=True)
        return GetOrderHistoryOutputData(tuple(orders))
