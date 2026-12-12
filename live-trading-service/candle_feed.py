"""Join persisted broker minutes to the source-bound Redis tail."""

import asyncio
import json
from typing import cast
from urllib.parse import quote

import pandas as pd
from domain.enums import AllowedDirections
from fastapi import HTTPException
from redis.exceptions import RedisError
from strategy_engine.evaluation import TargetDecision, evaluate_completed_bars
from strategy_engine.warmup import timeframe_to_minutes
from workspace import Batch, ContinuityError

MINUTE = 60_000


async def broker_market(directory, account, instrument, symbol):
    markets = await directory.request("GET", f"{directory.database_url}/markets")
    for row in markets:
        if (
            row["source_type"] == "broker"
            and row["broker_provider"] == "ctrader"
            and row["broker_environment"] == account["environment"]
            and str(row["broker_account_id"]) == account["accountId"]
            and str(row["broker_symbol_id"]) == instrument
            and row["symbol"] == symbol
        ):
            return row["symbol_id"]
    raise HTTPException(409, "Add this instrument as a Broker Market before starting.")


class CandleFeed:
    def __init__(self, directory, redis, account, bot, market_id, strategy):
        self.directory = directory
        self.redis = redis
        self.market_id = market_id
        self.strategy = strategy
        config = bot["configuration"]
        self.symbol = config["symbol"]
        self.timeframe = config["timeframe"]
        self.duration = timeframe_to_minutes(self.timeframe) * MINUTE
        self.window = (config["parameters"]["slow_window"] + 1) * self.duration
        self.direction = AllowedDirections(config["execution"]["allowed_directions"])
        self.key = f"candles:{account['accountId']}:{self.symbol}:M1"
        self.environment = account["environment"]
        self.instrument = bot["instrument_id"]
        self.rows: dict[int, dict] = {}
        self.initial_tail: dict | None = None

    def add(self, fields):
        timestamp = int(fields["t"])
        if timestamp % MINUTE:
            raise ContinuityError
        self.rows[timestamp] = dict(
            timestamp_ms=timestamp,
            open=float(fields["o"]),
            high=float(fields["h"]),
            low=float(fields["l"]),
            close=float(fields["c"]),
            volume=float(fields["v"]),
        )
        return timestamp

    async def capture_tail(self):
        try:
            self.initial_tail = await self.redis.hgetall("chart-tail:" + self.key)
        except RedisError as exc:
            raise HTTPException(503, "Candle feed unavailable") from exc

    async def warm(self):
        tail, self.initial_tail = self.initial_tail, None
        if tail is None:
            tail = await self.redis.hgetall("chart-tail:" + self.key)
        if (
            not tail.get("continuity")
            or tail["environment"].lower() != self.environment
            or tail["instrument"] != self.instrument
        ):
            raise ContinuityError
        url = f"{self.directory.database_url}/candles/{quote(self.symbol, safe='')}"
        history = await self.directory.request(
            "GET",
            url,
            params=dict(
                market_id=self.market_id,
                timeframe="M1",
                limit=self.window // MINUTE + self.duration // MINUTE,
            ),
        )
        self.rows = {row["timestamp_ms"]: row for row in history}
        if tail.get("previous"):
            self.add(json.loads(tail["previous"]))
        current = self.add(json.loads(tail["current"]))
        return tail["cursor"], current

    async def follow(self):
        cursor, current = await self.warm()
        while True:
            result = cast(
                list[tuple[str, Batch]],
                await self.redis.xread({self.key: cursor}, count=128, block=1500),
            )
            if not await self.redis.xrange(self.key, min=cursor, max=cursor):
                raise ContinuityError
            batch = result[0][1] if result else []
            if any("event" in fields for _, fields in batch):
                raise ContinuityError
            for cursor, fields in batch:
                timestamp = int(fields["t"])
                if timestamp < current:
                    continue
                if timestamp > current + MINUTE:
                    raise ContinuityError
                self.add(fields)
                if timestamp > current and timestamp % self.duration == 0:
                    yield timestamp, await asyncio.to_thread(self.evaluate, timestamp)
                current = timestamp

    def evaluate(self, boundary):
        start = boundary - self.window
        self.rows = {t: row for t, row in self.rows.items() if t >= start}
        if any(t not in self.rows for t in range(start, boundary, MINUTE)):
            raise ContinuityError
        bars = []
        for t in range(start, boundary, self.duration):
            minutes = [self.rows[i] for i in range(t, t + self.duration, MINUTE)]
            bars.append(
                dict(
                    timestamp_ms=t,
                    symbol=self.symbol,
                    open=minutes[0]["open"],
                    high=max(row["high"] for row in minutes),
                    low=min(row["low"] for row in minutes),
                    close=minutes[-1]["close"],
                    volume=sum(row["volume"] for row in minutes),
                )
            )
        decisions = list(
            evaluate_completed_bars(
                self.strategy, pd.DataFrame(bars), self.timeframe, self.direction
            )
        )
        if not decisions or decisions[-1].boundary_ms != boundary:
            raise ContinuityError
        decision = decisions[-1]
        if not isinstance(decision, TargetDecision):
            raise ContinuityError
        return decision.target_quantity
