"""Translate a shared entry budget into broker instrument units."""

from decimal import Decimal, localcontext
from fractions import Fraction

from domain.risk import entry_request


def require_margin(view, required):
    if not view or view.get("stale") or view.get("freeMargin") is None or not view.get("currency"):
        raise ValueError("Entry expired. Account valuation unavailable")
    if Decimal(view["freeMargin"]) < required:
        raise ValueError("Insufficient free margin for this entry")


def size_entry(
    settings, target, side, market, valuation, stop_distance=None, *, committed=Decimal(0)
):
    size = settings["sizing"]
    equity = Decimal(valuation["equity"])
    if equity <= 0:
        raise ValueError("Insufficient account equity")
    price = Decimal(market["ask" if side == "BUY" else "bid"])
    conversion = Fraction(market["conversion"])
    step = Decimal(market["step_volume"])
    minimum = Decimal(market["min_volume"])
    maximum = Decimal(market["max_volume"])
    leverage = Decimal(size["leverage"])
    if min(price, conversion, step, minimum) <= 0 or maximum < minimum or leverage < 1:
        raise ValueError("Invalid instrument limits or sizing inputs")
    with localcontext() as context:
        context.prec = 100
        unit_cost = Fraction(price) * conversion
        unit_risk = None
        if size["mode"] in ("risk", "equity_risk"):
            distance = Decimal(stop_distance or "0")
            tick = Decimal(market["tick_size"])
            if (
                not distance.is_finite()
                or distance <= 0
                or tick <= 0
                or distance % tick
                or (side == "BUY" and distance >= price)
            ):
                raise ValueError("Risk sizing requires a valid initial stop at broker precision")
            unit_risk = Fraction(distance) * conversion
        _, requested = entry_request(
            size["mode"],
            Fraction(size["value"]) if size.get("value") else None,
            Fraction(equity),
            Fraction(str(abs(target))),
            unit_cost,
            unit_risk,
        )
        if requested > maximum:
            raise ValueError("Entry exceeds the broker maximum quantity")
        quantity = (requested // Fraction(step)) * step
        if quantity < minimum:
            raise ValueError("Entry below the broker minimum quantity")
        limit = settings.get("max_position_quantity")
        if limit is not None and quantity + committed > Decimal(limit):
            raise ValueError("Entry exceeds the maximum position quantity")
        required = Fraction(quantity) * unit_cost / Fraction(leverage)
        require_margin(valuation, required)
        return format(quantity, "f"), required
