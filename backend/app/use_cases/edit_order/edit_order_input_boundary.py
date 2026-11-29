from backend.app.use_cases.paper_use_case import InputBoundary

from .edit_order_input_data import EditOrderInputData
from .edit_order_output_data import EditOrderOutputData

EditOrderInputBoundary = InputBoundary[EditOrderInputData, EditOrderOutputData]
