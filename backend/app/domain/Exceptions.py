class DomainError(Exception):
    """Base exception for VirtualBroker domain errors."""


class SymbolNotFoundError(DomainError):
    """Raised when a requested security symbol cannot be found."""


class MarketDataUnavailableError(DomainError):
    """Raised when market data cannot be fetched from cache or provider."""


class InvalidTimeframeError(DomainError):
    """Raised when an unsupported candle timeframe is requested."""


class OrderNotFoundError(DomainError):
    """Raised when an order cannot be located."""


class InvalidOrderStateError(DomainError):
    """Raised when an order transition is invalid for its current status."""
