from backend.app.domain.paper_account import PaperAccount
from backend.app.use_cases.paper_use_case import PaperUseCase

from .edit_order_data_access_interface import EditOrderDataAccessInterface
from .edit_order_input_data import EditOrderInputData
from .edit_order_output_boundary import EditOrderOutputBoundary
from .edit_order_output_data import EditOrderOutputData


class EditOrderInteractor(PaperUseCase[EditOrderInputData, EditOrderOutputData]):
    def __init__(
        self, presenter: EditOrderOutputBoundary | None, data_access: EditOrderDataAccessInterface,
    ):
        self.presenter = presenter
        self.data_access = data_access

    def handle(self, request: EditOrderInputData) -> EditOrderOutputData:
        def edit(account: PaperAccount):
            order = account.order(request.order_id)
            order.edit_terms(
                request.quantity if request.quantity is not None else order.quantity,
                request.limit_price if request.limit_price is not None else order.limit_price,
                request.stop_price if request.stop_price is not None else order.stop_price,
            )
            return order

        return EditOrderOutputData(self.data_access.update(request.user_id, edit))
