from backend.app.use_cases.paper_use_case import OutputBoundary

from .execute_order_output_data import ExecuteOrderOutputData

ExecuteOrderOutputBoundary = OutputBoundary[ExecuteOrderOutputData]
