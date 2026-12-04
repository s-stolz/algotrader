"""Persistent order commands emitted at completed strategy-candle boundaries."""

import math
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from decimal import Decimal
from enum import Enum
from typing import Literal

from domain.enums import OrderSide, StrategySignal
from domain.risk import InstrumentSpec, ProtectionSetting


class OrderAction(str, Enum):
    SUBMIT = "submit"
    UPDATE = "update"
    CANCEL = "cancel"
    PROTECT = "protect"


class IntrabarExecutionPolicy(str, Enum):
    CONSERVATIVE = "conservative"
    OPTIMISTIC = "optimistic"
    ERROR = "error"


@dataclass(frozen=True)
class CandleQuotes:
    """Price offsets from the stored candle to the executable bid and ask."""

    bid_offset: float = 0.0
    ask_offset: float = 0.0

    @classmethod
    def from_spread(cls, spread: float, convention: str) -> "CandleQuotes":
        bid = {"bid": 0.0, "ask": -spread, "mid": -spread / 2}[convention]
        return cls(bid, bid + spread)

    def offset(self, side: OrderSide) -> float:
        return self.ask_offset if side == OrderSide.BUY else self.bid_offset


def executable_fill_price(
    quote: float, side: OrderSide, slippage_bps: float, limit: float | None = None
) -> float:
    direction = 1 if side == OrderSide.BUY else -1
    price = quote * (1 + direction * slippage_bps / 10_000)
    if limit is None:
        return price
    return min(price, limit) if side == OrderSide.BUY else max(price, limit)


def average_entry_after_fill(
    position: float, average_entry: float, signed_quantity: float, price: float
) -> float:
    remaining = position + signed_quantity
    if position * signed_quantity > 0:
        return (position * average_entry + signed_quantity * price) / remaining
    if remaining == 0:
        return 0.0
    return average_entry if position * remaining > 0 else price


@dataclass(frozen=True)
class TakeProfitTier:
    price: float
    quantity: float | None = None
    fraction: float | None = None

    def __post_init__(self) -> None:
        _positive("take-profit price", self.price)
        if (self.quantity is None) == (self.fraction is None):
            raise ValueError("Specify exactly one of quantity or fraction")
        if self.quantity is not None:
            _positive("take-profit quantity", self.quantity)
        if self.fraction is not None:
            _positive("take-profit fraction", self.fraction)
            if self.fraction > 1:
                raise ValueError("take-profit fraction must be <= 1")


@dataclass(frozen=True)
class OrderProtection:
    stop_price: float | None = None
    take_profits: tuple[TakeProfitTier, ...] = field(default_factory=tuple)
    stop_loss_pct: float | None = None
    take_profit_pct: float | None = None
    stop_loss_distance: float | None = None
    take_profit_distance: float | None = None
    stop_loss_ticks: int | None = None
    take_profit_ticks: int | None = None

    def stop_level(self, price: float, direction: int) -> float | None:
        if self.stop_loss_pct is not None:
            return price * (1 - direction * self.stop_loss_pct / 100)
        if self.stop_loss_distance is not None:
            return price - direction * self.stop_loss_distance
        return self.stop_price

    @classmethod
    def from_active_levels(
        cls,
        stop: float | None,
        targets: Iterable[tuple[float, float]],
        stop_pct: float | None,
        target_pct: float | None,
    ) -> "OrderProtection":
        return cls(
            stop_price=stop if stop_pct is None else None,
            stop_loss_pct=stop_pct,
            take_profit_pct=target_pct,
            take_profits=(
                tuple(TakeProfitTier(level, quantity=qty) for level, qty in targets)
                if target_pct is None
                else ()
            ),
        )

    def __post_init__(self) -> None:  # noqa: C901
        for name, ticks, modes in (
            (
                "stop_loss_ticks",
                self.stop_loss_ticks,
                (self.stop_price, self.stop_loss_pct, self.stop_loss_distance),
            ),
            (
                "take_profit_ticks",
                self.take_profit_ticks,
                (self.take_profit_pct, self.take_profit_distance, self.take_profits or None),
            ),
        ):
            if ticks is not None:
                if type(ticks) is not int or ticks <= 0:
                    raise ValueError(f"{name} must be a positive integer")
                if any(mode is not None for mode in modes):
                    raise ValueError("Use tick protection or price/percentage protection, not both")
        if self.stop_price is not None:
            _positive("stop price", self.stop_price)
        object.__setattr__(self, "take_profits", tuple(self.take_profits))
        for value in (self.stop_loss_distance, self.take_profit_distance):
            if value is not None:
                _positive("protective distance", value)
        if self.stop_loss_distance is not None and (
            self.stop_price is not None or self.stop_loss_pct is not None
        ):
            raise ValueError("Use only one stop protection mode")
        if self.take_profit_distance is not None and (
            self.take_profits or self.take_profit_pct is not None
        ):
            raise ValueError("Use only one target protection mode")
        for value in (self.stop_loss_pct, self.take_profit_pct):
            if value is not None:
                _positive("protective percentage", value)
        if self.stop_loss_pct is not None and self.stop_loss_pct >= 100:
            raise ValueError("stop_loss_pct must be less than 100")
        if self.stop_price is not None and self.stop_loss_pct is not None:
            raise ValueError("Use a fixed stop or an average-entry percentage")
        if self.take_profits and self.take_profit_pct is not None:
            raise ValueError("Use fixed profit tiers or an average-entry percentage")

    def resolve_ticks(self, min_move: float | None) -> "OrderProtection":
        if self.stop_loss_ticks is None and self.take_profit_ticks is None:
            return self
        if (
            min_move is None
            or isinstance(min_move, bool)
            or not math.isfinite(min_move)
            or min_move <= 0
        ):
            raise ValueError("Market min_move is required for tick protection")
        return replace(
            self,
            stop_loss_distance=(
                self.stop_loss_ticks * min_move
                if self.stop_loss_ticks is not None
                else self.stop_loss_distance
            ),
            take_profit_distance=(
                self.take_profit_ticks * min_move
                if self.take_profit_ticks is not None
                else self.take_profit_distance
            ),
            stop_loss_ticks=None,
            take_profit_ticks=None,
        )


@dataclass(frozen=True)
class EntryOrder:
    order_id: str
    side: OrderSide
    price: float
    quantity: float
    expires_at_ms: int | None = None
    oco_group: str | None = None
    reduce_only: bool = False
    protection: OrderProtection | None = None
    only_when_flat: bool = False
    replace_group: str | None = None
    lifetime_bars: int | None = None
    price_offset_ticks: int = 0
    market: bool = False
    planned_risk: float | None = None
    resolve_protection_at_fill: bool = False

    strategy_exit_at_ms: int | None = field(default=None, kw_only=True)

    @property
    def order_type(self) -> Literal["limit", "market", "stop_market"]:
        return "market" if self.market else "limit"

    def protection_at_fill(
        self,
        fill_price: float,
        direction: int,
        instrument: InstrumentSpec | None,
        stop_setting: ProtectionSetting | None,
        target_setting: ProtectionSetting | None,
        *,
        average_entry: float,
        active: "OrderProtection | None",
    ) -> 'OrderProtection | Literal["invalid_stop", "invalid_target"]':
        """Keep percentage rules relative to the net entry and fixed tiers at their live sizes."""
        strategy = self.protection or active or OrderProtection()
        distance_reference = fill_price if self.resolve_protection_at_fill else average_entry
        setup_reference = fill_price if self.resolve_protection_at_fill else self.price
        stop_pct = strategy.stop_loss_pct
        target_pct = strategy.take_profit_pct
        stop = strategy.stop_level(
            average_entry if stop_pct is not None else distance_reference, direction
        )
        tiers = strategy.take_profits
        target = None
        if strategy.take_profit_distance is not None:
            target = distance_reference + direction * strategy.take_profit_distance
        if target_pct is not None:
            target = average_entry * (1 + direction * target_pct / 100)
        if stop_setting is not None and stop_setting.mode != "strategy":
            stop_pct = None
            if (
                active is not None
                and not self.resolve_protection_at_fill
                and stop_setting.mode in ("ticks", "distance")
            ):
                stop = active.stop_price
            else:
                reference = average_entry if stop_setting.mode == "percent" else setup_reference
                stop = stop_setting.level(reference, direction, instrument, stop=True)
        if target_setting is not None and target_setting.mode != "strategy":
            target_pct = None
            tiers = ()
            if (
                active is not None
                and not self.resolve_protection_at_fill
                and target_setting.mode in ("ticks", "distance")
            ):
                target = active.take_profits[0].price if active.take_profits else None
            else:
                reference = average_entry if target_setting.mode == "percent" else setup_reference
                target = target_setting.level(reference, direction, instrument, stop=False)
        if stop is not None and (not math.isfinite(stop) or stop <= 0):
            return "invalid_stop"
        if target is not None and (not math.isfinite(target) or target <= 0):
            return "invalid_target"
        if target is not None and target_pct is None:
            tiers = (TakeProfitTier(target, fraction=1.0),)
        return OrderProtection(
            stop_price=stop if stop_pct is None else None,
            stop_loss_pct=stop_pct,
            take_profit_pct=target_pct,
            take_profits=tiers,
        )

    def candle_trigger_price(self, quote_offset: float) -> float:
        return self.price - quote_offset if self.order_type == "limit" else self.price

    def matches(self, candle_price: float, quote_offset: float) -> bool:
        if self.order_type == "market":
            return True
        level = self.candle_trigger_price(quote_offset)
        if self.order_type == "stop_market":
            return candle_price >= level if self.side == OrderSide.BUY else candle_price <= level
        return candle_price <= level if self.side == OrderSide.BUY else candle_price >= level

    @property
    def limit_price(self) -> float | None:
        return self.price if self.order_type == "limit" else None

    def diagnostic_fields(self) -> dict[str, object]:
        fields: dict[str, object] = {
            "order_type": self.order_type,
            "side": self.side.value,
            "quantity": self.quantity,
        }
        if self.order_type == "stop_market":
            fields["trigger_price"] = self.price
        elif self.order_type == "limit":
            fields["limit_price"] = self.price
        return fields

    def __post_init__(self) -> None:
        if not isinstance(self.order_id, str) or not self.order_id.strip():
            raise ValueError("order_id must be non-empty")
        object.__setattr__(self, "side", OrderSide(self.side))
        if type(self.price_offset_ticks) is not int or self.price_offset_ticks < 0:
            raise ValueError("price_offset_ticks must be a nonnegative integer")
        if self.strategy_exit_at_ms is not None and (
            type(self.strategy_exit_at_ms) is not int or self.strategy_exit_at_ms % 60_000
        ):
            raise ValueError("Strategy exit time must be an integer minute boundary")
        _positive(f"{self.order_type} price", self.price)
        _positive("order quantity", self.quantity)
        if self.expires_at_ms is not None and (
            type(self.expires_at_ms) is not int or self.expires_at_ms % 60_000
        ):
            raise ValueError("expiry must be an integer minute boundary")
        if self.lifetime_bars is not None:
            if type(self.lifetime_bars) is not int or self.lifetime_bars < 1:
                raise ValueError("lifetime_bars must be a positive integer")
            if self.expires_at_ms is not None:
                raise ValueError("Use an absolute expiry or lifetime_bars")
        if self.replace_group is not None and not self.replace_group.strip():
            raise ValueError("replace_group must be non-empty")
        if self.oco_group is not None and not self.oco_group.strip():
            raise ValueError("oco_group must be non-empty")

    def resolve_ticks(self, min_move: float | None) -> "EntryOrder":
        price = self.price
        if self.price_offset_ticks:
            if (
                min_move is None
                or isinstance(min_move, bool)
                or not math.isfinite(min_move)
                or min_move <= 0
            ):
                raise ValueError("Market min_move is required for an entry offset")
            direction = 1 if self.side == OrderSide.BUY else -1
            if self.order_type != "stop_market":
                direction = -direction
            distance = direction * self.price_offset_ticks * Decimal(str(min_move))
            price = float(Decimal(str(price)) + distance)
        return replace(
            self,
            price=price,
            price_offset_ticks=0,
            protection=(
                self.protection.resolve_ticks(min_move) if self.protection is not None else None
            ),
        )


@dataclass(frozen=True)
class LimitOrder(EntryOrder):
    """Match at the limit price or better."""


@dataclass(frozen=True)
class StopMarketOrder(EntryOrder):
    """Activate a market order when the executable quote reaches the trigger."""

    market: bool = field(default=False, init=False)
    resolve_protection_at_fill: bool = True

    @property
    def order_type(self) -> Literal["stop_market"]:
        return "stop_market"


def target_signal_applies(signal: int, position: float, pending: Iterable[EntryOrder]) -> bool:
    """Include outstanding target orders when resolving a side-specific decision."""
    if signal == StrategySignal.HOLD:
        return False
    pending_delta = sum(
        order.quantity if order.side == OrderSide.BUY else -order.quantity for order in pending
    )
    return StrategySignal.applies(signal, position + pending_delta)


@dataclass(frozen=True)
class OrderCommand:
    """An effective boundary, not the opening timestamp of the decision candle.

    UPDATE carries a complete replacement specification with the same ID.
    Inactive updates and cancellations never create a new order.
    """

    effective_at_ms: int
    action: OrderAction
    order_id: str
    order: EntryOrder | None = None
    protection: OrderProtection | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "action", OrderAction(self.action))
        if type(self.effective_at_ms) is not int or self.effective_at_ms % 60_000:
            raise ValueError("commands must take effect on minute boundaries")
        if not self.order_id.strip():
            raise ValueError("order_id must be non-empty")
        if self.action == OrderAction.PROTECT:
            if self.order is not None or self.protection is None:
                raise ValueError("protect requires protection and no entry order")
            return
        if self.protection is not None:
            raise ValueError("Only protect commands carry position protection")
        if self.action == OrderAction.CANCEL:
            if self.order is not None:
                raise ValueError("cancel must not carry an order")
        elif self.order is None or self.order.order_id != self.order_id:
            raise ValueError("submit/update requires an order with matching ID")


def _positive(name: str, value: float) -> None:
    if isinstance(value, bool) or not math.isfinite(value) or value <= 0:
        raise ValueError(f"{name} must be positive and finite")
