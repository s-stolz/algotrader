"""Cursor-aligned chart snapshots for consumers of broker candle publications."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, AsyncGenerator

from .chart_coverage import confirmed_candles
from .client import AsyncDatabaseAccessorClient
from .timeframes import timeframe_to_minutes

OHLCV = dict(o="open", h="high", l="low", c="close", v="volume")
# Timescale's origin for fixed-width time_bucket intervals is Monday, 2000-01-03.
ORIGIN_MS = 946857600000


def expand(fields: dict) -> dict:
    return {
        "timestamp_ms": int(fields["t"]),
        **{name: float(fields[key]) for key, name in OHLCV.items()},
    }


def bucket_start(timestamp: int, period: int) -> int:
    return timestamp - (timestamp - ORIGIN_MS) % period


@dataclass
class CandleBatch:
    candles: list[dict]
    snapshot: bool
    cursor: str
    continuity: str = ""


class CandleFeed:
    def __init__(self, redis: Any, market: dict, timeframe: str):
        self.redis = redis
        self.market = market
        self.timeframe = timeframe
        self.period = timeframe_to_minutes(timeframe) * 60000
        self.derived = timeframe in {"W1", "MN1"}
        self.prefix = f"candles:{market['broker_account_id']}:{market['symbol'].upper()}:"
        self.key = self.prefix + ("M1" if self.derived else timeframe)
        self.closed_prefix: dict | None = None
        self.last_minute: dict | None = None
        self.latest_time = -1
        self.cursor = "0-0"
        self.continuity = ""

    def matches(self, fields: dict) -> bool:
        return (
            fields.get("instrument") == str(self.market["broker_symbol_id"])
            and fields.get("environment") == self.market["broker_environment"]
        )

    async def _tail(self, key: str) -> CandleBatch:
        # A missing snapshot (empty stream / rolling upgrade) still needs a concrete cursor.
        tail = await self.redis.xrevrange(key, count=1)
        cursor = tail[0][0] if tail else "0-0"
        values = await self.redis.hgetall(f"chart-tail:{key}")
        if not tail or not self.matches(values):
            return CandleBatch([], True, cursor)
        if tuple(map(int, values["cursor"].split("-"))) < tuple(map(int, cursor.split("-"))):
            return CandleBatch([], True, cursor)
        bars = [expand(json.loads(values[k])) for k in ("previous", "current") if values.get(k)]
        return CandleBatch(bars, True, values["cursor"], values["continuity"])

    async def snapshot(self) -> CandleBatch:
        batch = await self._bootstrap()
        self.latest_time = batch.candles[-1]["timestamp_ms"] if batch.candles else -1
        return batch

    async def _bootstrap(self) -> CandleBatch:
        self.closed_prefix = self.last_minute = None
        native = await self._tail(self.key)
        self.cursor, self.continuity = native.cursor, native.continuity
        if self.period == 60000:
            return native
        minutes = native if self.derived else await self._tail(self.prefix + "M1")
        if not minutes.candles:
            return CandleBatch(
                [] if self.derived else native.candles, True, native.cursor, native.continuity
            )
        newest = bucket_start(minutes.candles[-1]["timestamp_ms"], self.period)
        if (
            not self.derived
            and len(native.candles) == 2
            and native.candles[-1]["timestamp_ms"] >= newest
        ):
            return native
        bars = await self._cold_buckets(minutes, newest)
        if not self.derived:
            # Native observations win for the same open bucket only if at least as fresh.
            indexed = {bar["timestamp_ms"]: bar for bar in bars}
            for bar in native.candles:
                if bar["timestamp_ms"] not in indexed or (
                    bar["timestamp_ms"] == newest
                    and int(native.cursor.split("-")[0]) >= int(minutes.cursor.split("-")[0])
                ):
                    indexed[bar["timestamp_ms"]] = bar
            bars = [indexed[t] for t in sorted(indexed)[-2:]]
        return CandleBatch(bars, True, native.cursor, native.continuity)

    async def _cold_buckets(self, minutes, newest):
        # Fetch at most two buckets of minute bars, never the Redis revision history.
        start = newest - self.period
        async with AsyncDatabaseAccessorClient() as db:
            frame = await db.get_candles(
                self.market["symbol"],
                "M1",
                exchange=self.market["exchange"],
                market_id=self.market["symbol_id"],
                start_ms=start,
                end_ms=minutes.candles[-1]["timestamp_ms"] + 1,
                include_timestamp_ms=True,
            )
        rows = {int(row["timestamp_ms"]): row for row in frame.to_dict("records")}
        first_live = max(start, minutes.candles[0]["timestamp_ms"])
        # A cold native bucket must include all its older minutes, even if
        # ingestion was behind the two retained revisions when the chart joined.
        stored_before = max((t for t in rows if t < first_live), default=start - 60000)
        missing = stored_before + 60000
        if missing < first_live:
            recovered = await confirmed_candles(
                self.market["symbol"],
                "M1",
                self.market["exchange"],
                self.market["symbol_id"],
                missing,
                first_live,
            )
            rows.update({int(row["timestamp_ms"]): row for row in recovered})
        for bar in minutes.candles:
            if bar["timestamp_ms"] >= start:
                rows[bar["timestamp_ms"]] = bar
        buckets = {}
        for ts in sorted(rows):
            bar = self._update_bucket(rows[ts])
            buckets[bar["timestamp_ms"]] = bar
        return list(buckets.values())[-2:]

    def _update_bucket(self, minute: dict) -> dict:
        start = bucket_start(minute["timestamp_ms"], self.period)
        previous = self.last_minute
        if previous and previous["timestamp_ms"] < minute["timestamp_ms"]:
            if bucket_start(previous["timestamp_ms"], self.period) == start:
                self.closed_prefix = self._combine(self.closed_prefix, previous, start)
            else:
                self.closed_prefix = None
        self.last_minute = minute
        return self._combine(self.closed_prefix, minute, start)

    @staticmethod
    def _combine(prefix, minute, start):
        if not prefix:
            return dict(minute, timestamp_ms=start)
        return dict(
            timestamp_ms=start,
            open=prefix["open"],
            high=max(prefix["high"], minute["high"]),
            low=min(prefix["low"], minute["low"]),
            close=minute["close"],
            volume=prefix["volume"] + minute["volume"],
        )

    async def changes(self, *, count: int, block: int) -> AsyncGenerator[CandleBatch, None]:
        while True:
            rows = await self.redis.xread({self.key: self.cursor}, count=count, block=block)
            for _, entries in rows:
                for cursor, fields in entries:
                    if "instrument" in fields and not self.matches(fields):
                        self.cursor = cursor
                        continue
                    if "after" in fields and (
                        fields["after"] != self.cursor
                        or fields.get("continuity") != self.continuity
                    ):
                        yield await self.snapshot()
                        break
                    self.cursor = cursor
                    bar = expand(fields)
                    if self.derived:
                        if (
                            self.last_minute
                            and bar["timestamp_ms"] < self.last_minute["timestamp_ms"]
                        ):
                            continue
                        bar = self._update_bucket(bar)
                    if bar["timestamp_ms"] < self.latest_time:
                        continue
                    self.latest_time = bar["timestamp_ms"]
                    yield CandleBatch([bar], False, cursor, self.continuity)
