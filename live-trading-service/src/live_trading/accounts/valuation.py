"""One local, decimal estimate per account. Only display publication is throttled."""

import asyncio
import time
from collections import defaultdict
from collections.abc import Callable
from decimal import Decimal
from fractions import Fraction
from typing import cast

from redis.asyncio import Redis

MAX_FUTURE_MS = 5000
MAX_AGE_MS = 60_000
FIELDS = ("equity", "unrealized", "usedMargin", "freeMargin", "time", "stale")
Quote = tuple[Decimal, Decimal, int]


def now_ms() -> int:
    return time.time_ns() // 1_000_000


def fresh(timestamp: int, now: int) -> bool:
    return -MAX_FUTURE_MS <= now - timestamp < MAX_AGE_MS


class Valuation:
    def __init__(self, view: dict, baseline: dict):
        self.view = view
        self.routes: dict[str, list[str]] = baseline["routes"]
        self.costs = Decimal(baseline["costs"])
        self.unit = Decimal(1).scaleb(-baseline["digits"])
        self.quote_from = baseline.get("quoteFrom", 0)
        self.quotes: dict[str, Quote] = {}
        self.used_margin = view["usedMargin"]
        self.margins = baseline.get("margins", {})
        self.margin_mode = baseline.get("marginMode", "")
        self.dirty = False
        self.view["stale"] = not view["currency"] or bool(view["positions"])

    def margin(self, fact: dict):
        self.margins[fact["id"]] = fact["usedMargin"]
        sides = defaultdict(lambda: [Decimal(0), Decimal(0)])
        for row in self.view["positions"]:
            if row["id"] not in self.margins:
                self.used_margin = None
                return
            sides[row["instrumentId"]][row["side"] == "SELL"] += Decimal(self.margins[row["id"]])
        total = Decimal(0)
        for buy, sell in sides.values():
            total += {"MAX": max(buy, sell), "SUM": buy + sell, "NET": abs(buy - sell)}[
                self.margin_mode
            ]
        self.used_margin = format(total, "f")

    def quotes_expired(self) -> bool:
        now = now_ms()
        instruments = {row["instrumentId"] for row in self.view["positions"]}
        required = instruments | {
            leg.removeprefix("-")
            for instrument in instruments
            for leg in self.routes.get(instrument, [])
        }
        return any(
            key not in self.quotes or not fresh(self.quotes[key][2], now) for key in required
        )

    def current(self) -> dict:
        result = {key: self.view[key] for key in FIELDS}
        if self.quotes_expired():
            result["stale"] = True
        return result

    def mark(self, instrument: str, fields: dict[str, str]):
        try:
            if set(fields) != {"b", "a", "t"}:
                raise ValueError
            bid, ask, timestamp = Decimal(fields["b"]), Decimal(fields["a"]), int(fields["t"])
            if timestamp > now_ms() + MAX_FUTURE_MS:
                raise ValueError
            if timestamp < self.quote_from:
                return
            if instrument in self.quotes and self.quotes[instrument][2] > timestamp:
                return
            if not (bid.is_finite() and ask.is_finite() and 0 < bid <= ask):
                raise ValueError
            self.quotes[instrument] = bid, ask, timestamp
        except (ValueError, ArithmeticError):
            self.quotes.pop(instrument, None)

    def entry_conversion(self, instrument: str) -> Fraction:
        """Cost of one settlement unit in account currency at executable sides."""
        rate = Fraction(1)
        now = now_ms()
        try:
            for leg in self.routes[instrument]:
                bid, ask, timestamp = self.quotes[leg.removeprefix("-")]
                if not fresh(timestamp, now):
                    raise KeyError(leg)
                rate = rate / Fraction(bid) if leg.startswith("-") else rate * Fraction(ask)
        except KeyError as exc:
            raise ValueError("Entry expired. Currency conversion unavailable") from exc
        return rate

    def profit(self, position: dict, now: int) -> Decimal:
        def price(key):
            bid, ask, timestamp = self.quotes[key]
            if not fresh(timestamp, now):
                raise ValueError
            return bid, ask

        instrument = position["instrumentId"]
        bid, ask = price(instrument)
        entry = Decimal(position["price"])
        move = {"BUY": bid - entry, "SELL": entry - ask}[position["side"]]
        value = move * Decimal(position["quantity"])
        for leg in self.routes[instrument]:
            bid, ask = price(leg.removeprefix("-"))
            if leg.startswith("-"):
                value /= ask if value >= 0 else bid
            else:
                value *= bid if value >= 0 else ask
        return value

    def update(self):
        now = now_ms()
        try:
            if self.dirty or not self.view["currency"]:
                raise ValueError
            net = self.costs
            for row in self.view["positions"]:
                net += self.profit(row, now)
            net = net.quantize(self.unit)
            equity = Decimal(self.view["balance"]) + net
            margin = self.used_margin
            free = equity - Decimal(margin) if margin is not None else None
            self.view.update(
                time=now,
                unrealized=format(net, "f"),
                equity=format(equity, "f"),
                usedMargin=margin,
                freeMargin=format(free, "f") if free is not None else None,
                stale=False,
            )
        except (ArithmeticError, KeyError, TypeError, ValueError):
            self.view["stale"] = True

    async def follow(self, broker: Redis, route: str, changed: Callable[[], None]):
        symbols = set(self.routes)
        symbols.update(leg.removeprefix("-") for path in self.routes.values() for leg in path)
        streams = {f"account-quotes:v1:{route}:{symbol}": symbol for symbol in symbols}
        while streams:
            try:
                cursors = await self.latest(broker, streams)
                self.update()
                if not self.view["stale"]:
                    changed()
                while True:
                    # Each entry replaces both sides, so the latest retained tick also
                    # recovers an interrupted reader or a trimmed cursor.
                    batch = cast(
                        list[tuple[str, list[tuple[str, dict]]]],
                        await broker.xread(cursors, count=256, block=1500),
                    )
                    for key, rows in batch:
                        cursors[key] = rows[-1][0]
                        for _, fields in rows:
                            self.mark(streams[key], fields)
                    if batch or (not self.view["stale"] and self.quotes_expired()):
                        previous = {key: self.view[key] for key in FIELDS}
                        self.update()
                        if previous != self.current():
                            changed()
            except Exception:
                self.quotes.clear()
                self.view["stale"] = True
                changed()
                await asyncio.sleep(1)

    async def latest(self, broker: Redis, streams: dict[str, str]) -> dict:
        cursors = {}
        for key, symbol in streams.items():
            latest = cast(list[tuple[str, dict[str, str]]], await broker.xrevrange(key, count=1))
            cursors[key] = latest[0][0] if latest else "0-0"
            if latest:
                self.mark(symbol, latest[0][1])
        return cursors
