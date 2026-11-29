from backend.app.use_cases.paper_use_case import InputBoundary

from .place_order_input_data import PlaceOrderInputData
from .place_order_output_data import PlaceOrderOutputData

PlaceOrderInputBoundary = InputBoundary[PlaceOrderInputData, PlaceOrderOutputData]
