"""Domain-level enums for execution and event policies."""

from enum import Enum, IntEnum


class StrategySignal(IntEnum):
    SHORT = -1
    HOLD = 0
    LONG = 1
    FLAT = 2
    CLOSE_LONG = 3
    CLOSE_SHORT = 4
    OPEN_LONG = 5
    OPEN_SHORT = 6

    @property
    def target_signal(self) -> "StrategySignal":
        if self in (self.CLOSE_LONG, self.CLOSE_SHORT):
            return self.FLAT
        if self == self.OPEN_LONG:
            return self.LONG
        if self == self.OPEN_SHORT:
            return self.SHORT
        return self

    @staticmethod
    def applies(signal: int, position: float) -> bool:
        """Directional opens require flat exposure unless the opposite exit also matched."""
        if signal == StrategySignal.CLOSE_LONG:
            return position > 0
        if signal == StrategySignal.CLOSE_SHORT:
            return position < 0
        if signal in (StrategySignal.OPEN_LONG, StrategySignal.OPEN_SHORT):
            return position == 0
        return signal != StrategySignal.HOLD


class AllowedDirections(str, Enum):
    LONG_ONLY = "long_only"
    SHORT_ONLY = "short_only"
    LONG_AND_SHORT = "long_and_short"


class BacktestEngine(str, Enum):
    VECTORIZED = "vectorized"
    EVENT_DRIVEN = "event_driven"


class BacktestRunStatus(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    CANCELLING = "cancelling"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


class DataGranularity(str, Enum):
    BAR = "bar"
    TICK = "tick"


class SignalTiming(str, Enum):
    CLOSE = "close"


class FillTiming(str, Enum):
    NEXT_OPEN = "next_open"


class PriceSource(str, Enum):
    OPEN = "open"
    CLOSE = "close"


class GapPolicy(str, Enum):
    EXPIRE = "expire"
    SKIP = "skip"
    ERROR = "error"


class IntrabarExitPolicy(str, Enum):
    CONSERVATIVE = "conservative"
    STOP_FIRST = "stop_first"
    TAKE_PROFIT_FIRST = "take_profit_first"
    ERROR = "error"


class TradeAccountingPolicy(str, Enum):
    AVERAGE_COST = "average_cost"


class TradeDirection(str, Enum):
    LONG = "long"
    SHORT = "short"


class OrderSide(str, Enum):
    BUY = "buy"
    SELL = "sell"


class ExitReason(str, Enum):
    ACCOUNT_DEPLETED = "account_depleted"
    SIGNAL = "signal"
    STOP_LOSS = "stop_loss"
    TAKE_PROFIT = "take_profit"


class PositionSide(str, Enum):
    LONG = "long"
    SHORT = "short"


class MarketEventType(str, Enum):
    BAR = "bar"
    TICK = "tick"
