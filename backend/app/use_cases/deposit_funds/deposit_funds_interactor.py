from backend.app.use_cases.paper_use_case import PaperUseCase

from .deposit_funds_data_access_interface import DepositFundsDataAccessInterface
from .deposit_funds_input_data import DepositFundsInputData
from .deposit_funds_output_boundary import DepositFundsOutputBoundary
from .deposit_funds_output_data import DepositFundsOutputData


class DepositFundsInteractor(PaperUseCase[DepositFundsInputData, DepositFundsOutputData]):
    def __init__(
        self, presenter: DepositFundsOutputBoundary | None, data_access: DepositFundsDataAccessInterface,
    ):
        self.presenter = presenter
        self.data_access = data_access

    def handle(self, request: DepositFundsInputData) -> DepositFundsOutputData:
        balance = self.data_access.update(
            request.user_id, lambda account: account.transfer(request.amount, deposit=True, request_id=request.request_id)
        )
        return DepositFundsOutputData(balance)
