from backend.app.use_cases.paper_use_case import OutputBoundary

from .deposit_funds_output_data import DepositFundsOutputData

DepositFundsOutputBoundary = OutputBoundary[DepositFundsOutputData]
