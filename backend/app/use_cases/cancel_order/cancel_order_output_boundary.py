from backend.app.use_cases.paper_use_case import OutputBoundary

from .cancel_order_output_data import CancelOrderOutputData

CancelOrderOutputBoundary = OutputBoundary[CancelOrderOutputData]
