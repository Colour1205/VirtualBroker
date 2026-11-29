from backend.app.use_cases.paper_use_case import PaperUseCase

from .get_order_details_data_access_interface import GetOrderDetailsDataAccessInterface
from .get_order_details_input_data import GetOrderDetailsInputData
from .get_order_details_output_boundary import GetOrderDetailsOutputBoundary
from .get_order_details_output_data import GetOrderDetailsOutputData


class GetOrderDetailsInteractor(PaperUseCase[GetOrderDetailsInputData, GetOrderDetailsOutputData]):
    def __init__(
        self, presenter: GetOrderDetailsOutputBoundary | None, data_access: GetOrderDetailsDataAccessInterface,
    ):
        self.presenter = presenter
        self.data_access = data_access

    def handle(self, request: GetOrderDetailsInputData) -> GetOrderDetailsOutputData:
        account = self.data_access.load(request.user_id)
        return GetOrderDetailsOutputData(account.order(request.order_id))
