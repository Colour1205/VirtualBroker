from backend.app.use_cases.paper_use_case import PaperUseCase

from .withdraw_funds_data_access_interface import WithdrawFundsDataAccessInterface
from .withdraw_funds_input_data import WithdrawFundsInputData
from .withdraw_funds_output_boundary import WithdrawFundsOutputBoundary
from .withdraw_funds_output_data import WithdrawFundsOutputData


class WithdrawFundsInteractor(PaperUseCase[WithdrawFundsInputData, WithdrawFundsOutputData]):
    def __init__(
        self, presenter: WithdrawFundsOutputBoundary | None, data_access: WithdrawFundsDataAccessInterface,
    ):
        self.presenter = presenter
        self.data_access = data_access

    def handle(self, request: WithdrawFundsInputData) -> WithdrawFundsOutputData:
        balance = self.data_access.update(
            request.user_id, lambda account: account.transfer(request.amount, deposit=False, request_id=request.request_id)
        )
        return WithdrawFundsOutputData(balance)
