from backend.app.use_cases.paper_use_case import OutputBoundary

from .place_order_output_data import PlaceOrderOutputData

PlaceOrderOutputBoundary = OutputBoundary[PlaceOrderOutputData]
