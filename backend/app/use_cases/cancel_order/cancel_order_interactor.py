from backend.app.use_cases.paper_use_case import PaperUseCase

from .cancel_order_data_access_interface import CancelOrderDataAccessInterface
from .cancel_order_input_data import CancelOrderInputData
from .cancel_order_output_boundary import CancelOrderOutputBoundary
from .cancel_order_output_data import CancelOrderOutputData


class CancelOrderInteractor(PaperUseCase[CancelOrderInputData, CancelOrderOutputData]):
    def __init__(
        self, presenter: CancelOrderOutputBoundary | None, data_access: CancelOrderDataAccessInterface,
    ):
        self.presenter = presenter
        self.data_access = data_access

    def handle(self, request: CancelOrderInputData) -> CancelOrderOutputData:
        try:
            self.data_access.update(request.user_id, lambda account: account.cancel(request.order_id, request.symbol))
        except ValueError as exc:
            return CancelOrderOutputData(request.order_id, False, str(exc))
        return CancelOrderOutputData(request.order_id, True)
