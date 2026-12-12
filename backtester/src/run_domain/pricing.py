"""Simulated bid/ask and fill prices for backtests."""

from dataclasses import dataclass

from domain.enums import OrderSide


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
