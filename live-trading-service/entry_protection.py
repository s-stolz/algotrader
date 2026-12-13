"""Convert frozen strategy offsets to broker ticks and check actual position readback."""

from decimal import ROUND_HALF_UP, Decimal

TIERS_UNAVAILABLE = (
    "Native take-profit tiers are unavailable. "
    "The installed cTrader binding supports one target for the entire position."
)

EXITS = (
    ("stop_loss", "stop_distance", "stopLoss", "Stop-loss", -1),
    ("take_profit", "target_distance", "takeProfit", "Take-profit", 1),
)


def entry_distances(settings, protection, market):
    distances = {}
    for key, field, _, label, _ in EXITS:
        setting = settings[key]
        mode = setting["mode"]
        if mode == "none":
            continue
        tick = Decimal(market["tick_size"])
        if mode == "strategy":
            value = getattr(protection, key + "_distance", None)
            if value is None:
                raise ValueError(f"{label} unavailable at signal")
            distance = Decimal(str(value))
        elif mode == "ticks":
            distance = Decimal(setting["value"]) * tick
        elif mode == "distance":
            distance = Decimal(setting["value"])
        else:
            raise ValueError(f"{label} cannot be attached to a market entry")
        rounded = distance.quantize(tick, rounding=ROUND_HALF_UP)
        if rounded <= 0 or rounded * 100_000 >= 2**63:
            raise ValueError(f"{label} outside broker precision")
        distances[field] = format(rounded, "f")
    return distances


def protection_warning(row, command, amended=None):
    amended = amended or {}
    warnings = []
    direction = 1 if row["side"] == "BUY" else -1
    for _, field, price, label, sign in EXITS:
        if field not in command and price not in amended:
            continue
        if not row.get(price):
            warnings.append(f"{label} missing")
            continue
        if price in amended:
            expected = Decimal(amended[price])
        elif row.get("price"):
            expected = Decimal(row["price"]) + sign * direction * Decimal(command[field])
        else:
            warnings.append(f"{label} unverified")
            continue
        if Decimal(row[price]) != expected:
            warnings.append(f"{label} differs from requested price {expected}")
    return " · ".join(warnings)
