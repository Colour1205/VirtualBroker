from backend.app.use_cases.paper_use_case import PaperUseCase

from .place_order_data_access_interface import PlaceOrderDataAccessInterface
from .place_order_input_data import PlaceOrderInputData
from .place_order_output_boundary import PlaceOrderOutputBoundary
from .place_order_output_data import PlaceOrderOutputData


class PlaceOrderInteractor(PaperUseCase[PlaceOrderInputData, PlaceOrderOutputData]):
    def __init__(
        self, presenter: PlaceOrderOutputBoundary | None, data_access: PlaceOrderDataAccessInterface,
    ):
        self.presenter = presenter
        self.data_access = data_access

    def handle(self, request: PlaceOrderInputData) -> PlaceOrderOutputData:
        order = self.data_access.update(
            request.user_id,
            lambda account: account.place(
                request.symbol, request.side, request.order_type, request.quantity,
                request.limit_price, request.stop_price, request.request_id,
            ),
        )
        return PlaceOrderOutputData(order)
