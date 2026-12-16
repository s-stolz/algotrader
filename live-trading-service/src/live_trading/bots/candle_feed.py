"""Join persisted broker minutes to the source-bound Redis tail."""

import asyncio
import json
import math
from typing import Callable, cast
from urllib.parse import quote

import pandas as pd
from domain.enums import AllowedDirections
from fastapi import HTTPException
from indicator_engine import get_registry
from indicator_engine.core.history import InputHistoryPlan
from redis.exceptions import RedisError
from strategy_engine.evaluation import TargetDecision, evaluate_completed_bars
from strategy_engine.warmup import compute_required_warmup_bars, timeframe_to_minutes

from live_trading.accounts.workspace import Batch, ContinuityError

MINUTE = 60_000
READ_LIMIT = 128


def stream_position(cursor: str) -> tuple[int, int]:
    millis, sequence = cursor.split("-")
    return int(millis), int(sequence)


def ordered_updates(sources, batches: dict[str, Batch]):
    # XREAD limits each stream separately. Leave later events for the next read
    # until all streams have been read through the decision cursor.
    cutoff = min(
        (stream_position(batch[-1][0]) for batch in batches.values() if len(batch) == READ_LIMIT),
        default=None,
    )
    updates = [
        (stream_position(cursor), source, cursor, fields)
        for source in sources
        for cursor, fields in batches.get(source.key, [])
    ]
    for position, source, cursor, fields in sorted(updates, key=lambda update: update[0]):
        if cutoff is not None and position > cutoff:
            break
        yield source, cursor, fields


async def broker_market(directory, account, instrument, symbol):
    markets = await directory.request("GET", f"{directory.database_url}/markets")
    return market_identity(markets, account, instrument, symbol)


def market_identity(markets, account, instrument, symbol, market_id=None):
    for row in markets:
        if (
            row["source_type"] == "broker"
            and row["broker_provider"] == "ctrader"
            and row["broker_environment"] == account["environment"]
            and str(row["broker_account_id"]) == account["accountId"]
            and str(row["broker_symbol_id"]) == instrument
            and row["symbol"] == symbol
            and (market_id is None or row["symbol_id"] == market_id)
        ):
            return row["symbol_id"]
    raise HTTPException(409, "Add this instrument as a Broker Market before starting.")


async def validate_inputs(directory, account, available, inputs, required=None):
    if required is not None and set(required) != inputs.keys():
        raise HTTPException(409, "Choose each additional Broker Market before starting.")
    if not inputs:
        return
    markets = await directory.request("GET", f"{directory.database_url}/markets")
    for symbol, source in inputs.items():
        instrument = source["instrument_id"]
        if dict(id=instrument, symbol=symbol) not in available:
            raise HTTPException(409, f"Broker instrument {symbol} unavailable.")
        market_identity(markets, account, instrument, symbol, source["market_id"])


class MinuteSource:
    def __init__(self, account, symbol, market_id, instrument_id, timeframe):
        self.account_id = account["accountId"]
        self.symbol = symbol
        self.market_id = market_id
        self.instrument = instrument_id
        self.environment = account["environment"]
        self.duration = timeframe_to_minutes(timeframe) * MINUTE
        self.key = f"candles:{account['accountId']}:{symbol}:M1"
        self.cursor = ""
        self.pending: Batch = []
        self.current = 0
        self.on_open: Callable[[int], None] | None = None
        self.rows: dict[int, dict] = {}
        self.live: set[int] = set()
        self.confirmed_until = 0
        self.refreshed_until = 0
        self.snapshot_end = 0
        self.seed: tuple[int, int] | None = None

    @property
    def read_cursor(self):
        return self.pending[-1][0] if self.pending else self.cursor

    def add(self, fields):
        timestamp = int(fields["t"])
        if timestamp % MINUTE:
            raise ContinuityError
        self.live.add(timestamp)
        self.rows[timestamp] = dict(
            timestamp_ms=timestamp,
            open=float(fields["o"]),
            high=float(fields["h"]),
            low=float(fields["l"]),
            close=float(fields["c"]),
            volume=float(fields["v"]),
        )
        return timestamp

    async def backfill(self, directory, start, end, limit=None):
        params = dict(market_id=self.market_id, timeframe="M1", start_ms=start, end_ms=end)
        if limit:
            params["limit"] = limit
        history = await directory.request(
            "GET",
            f"{directory.database_url}/candles/{quote(self.symbol,safe='')}",
            params=params,
        )
        for row in history:
            timestamp = row["timestamp_ms"]
            if start <= timestamp < end and timestamp not in self.live:
                self.rows[timestamp] = row

    def valid_range(self, start, end):
        # Aggregation can hide a missing minute or inverted extremes.
        for timestamp in range(start, end, MINUTE):
            row = self.rows.get(timestamp)
            if not row or not (
                0 < row["low"] <= row["open"] <= row["high"]
                and row["low"] <= row["close"] <= row["high"]
                and math.isfinite(row["high"])
            ):
                return False
        return True

    def buckets(self, start, end):
        return sorted({t - t % self.duration for t in self.rows if start <= t < end})

    async def predecessor_start(self, directory, anchor, count):
        prior = self.buckets(0, anchor)
        if len(prior) < count:
            # At most duration / MINUTE rows can belong to any one bucket.
            await self.backfill(directory, 0, anchor, count * (self.duration // MINUTE))
            prior = self.buckets(0, anchor)
        return prior[-count] if len(prior) >= count else None

    async def confirm_history(self, directory, start, end):
        await self.refresh_history(directory, start, end)
        self.confirmed_until = end

    async def refresh_history(self, directory, start, end):
        # A gap is provisional until ingestion finishes. Read again after the
        # guards clear because recovery may have corrected existing prices too.
        status = f"{directory.database_url}/recoveries"
        params = dict(account_id=self.account_id)
        guard = await directory.request(
            "GET", f"{status}/live-writes/{self.market_id}", params=params
        )
        pending = await directory.request("GET", f"{status}/{self.market_id}", params=params)
        if not isinstance(guard, dict) or not isinstance(pending, dict):
            raise ContinuityError
        if "guard" not in guard or "pending" not in pending:
            raise ContinuityError
        write = guard["guard"]
        if write is not None and write["boundary_ms"] < end:
            raise ContinuityError
        recovery = pending["pending"]
        if recovery is not None and recovery["next_ms"] < end and recovery["target_ms"] >= start:
            raise ContinuityError
        await self.backfill(directory, start, end)
        self.refreshed_until = max(self.refreshed_until, end)

    def needs_refresh(self, boundary):
        # A leading snapshot can span several future input closes. Only trust
        # restored minutes once their own scheduled close has cleared repair.
        end = boundary - boundary % self.duration
        return self.refreshed_until < min(end, self.snapshot_end)

    async def verify_gaps(self, directory, start, end):
        first = min((t for t in self.rows if start <= t < end), default=end)
        first -= first % self.duration
        if any(t not in self.rows for t in range(max(first, self.confirmed_until), end, MINUTE)):
            await self.confirm_history(directory, start, end)

    async def prepare_seed(self, directory, anchor):
        if self.seed and self.seed[0] == anchor:
            return
        self.seed = None
        if self.current < anchor:
            return
        prior = await self.predecessor_start(directory, anchor, 1)
        if prior is None:
            return
        if prior + self.duration != anchor:
            await self.confirm_history(directory, prior, anchor)
            prior = self.buckets(prior, anchor)[-1]
        self.seed = (anchor, prior + self.duration)

    def trim(self, oldest):
        if self.seed:
            oldest = min(oldest, self.seed[1] - self.duration)
        self.rows = {t: row for t, row in self.rows.items() if t >= oldest}
        self.live.intersection_update(self.rows)

    async def restore(self, directory, tail, start):
        self.cursor = ""
        self.pending.clear()
        self.rows.clear()
        self.live.clear()
        self.confirmed_until = 0
        self.refreshed_until = 0
        self.snapshot_end = 0
        self.seed = None
        if (
            not tail.get("continuity")
            or tail["environment"].lower() != self.environment
            or tail["instrument"] != self.instrument
        ):
            raise ContinuityError
        current = int(json.loads(tail["current"])["t"])
        await self.backfill(directory, max(0, start), current)
        if tail.get("previous"):
            self.add(json.loads(tail["previous"]))
        self.current = self.add(json.loads(tail["current"]))
        self.snapshot_end = self.current
        if self.on_open:
            self.on_open(self.current)
        self.cursor = tail["cursor"]

    def advance(self, cursor, fields):
        if "event" in fields:
            raise ContinuityError
        timestamp = self.add(fields)
        # A gap blocks strategy evaluation, but its first new open can still
        # trigger a reduction subject to the broker's current quote checks.
        if self.on_open and timestamp > self.current:
            self.on_open(timestamp)
        if timestamp > self.current + MINUTE:
            raise ContinuityError
        closed = timestamp > self.current and timestamp % self.duration == 0
        self.current = max(timestamp, self.current)
        self.cursor = cursor
        return closed

    def input_schedule(self, timestamps, interval):
        if not self.seed:
            return timestamps
        anchor, seed_end = self.seed
        # The daily seed is calculation-only and can precede the traded
        # market's last close when the two markets have different sessions.
        return [seed_end - interval, *(t for t in timestamps if t >= anchor)]

    def aligned(self, timestamps, interval):
        bars = []
        for t in timestamps:
            # A source can be ahead of the traded feed. Use only its last scheduled close.
            end = (t + interval) // self.duration * self.duration
            if self.seed and end == self.seed[0]:
                end = self.seed[1]
            if end > self.current or not self.cursor:
                continue
            minutes = [
                self.rows[i] for i in range(end - self.duration, end, MINUTE) if i in self.rows
            ]
            if not minutes or (
                len(minutes) != self.duration // MINUTE and end > self.confirmed_until
            ):
                continue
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
        return pd.DataFrame(bars)


class CandleFeed:
    def __init__(self, directory, redis, account, bot, market_id, strategy):
        self.directory = directory
        self.redis = redis
        self.strategy = strategy
        config = bot["configuration"]
        self.requires_full_range = any(
            item.indicator_id == "opening_range" for item in strategy.indicator_requirements
        )
        self.timeframe = config["timeframe"]
        self.instrument = bot["instrument_id"]
        self.traded = MinuteSource(
            account, config["symbol"], market_id, self.instrument, self.timeframe
        )
        self.sources = [
            MinuteSource(account, asset, **source)
            for asset, source in config.get("inputs", {}).items()
        ]
        self.direction = AllowedDirections(config["execution"]["allowed_directions"])
        self.start: int | None = None
        self.tails = {}
        self.waiting = ""
        self.input_sessions = {}
        for item in strategy.indicator_requirements:
            spec = get_registry().get(item.indicator_id).spec
            history = spec.resolve_input_history(dict(item.parameters))
            if history.anchor == "utc_day" and history.predecessor_bars == 1:
                for asset in spec.required_assets or ():
                    self.input_sessions[asset] = history.session

    async def capture_tail(self):
        try:
            self.tails = {
                s.key: await self.redis.hgetall("chart-tail:" + s.key)
                for s in [self.traded, *self.sources]
            }
        except RedisError as exc:
            raise HTTPException(503, "Candle feed unavailable") from exc

    def history_plan(self, current):
        duration = self.traded.duration
        opened = current - current % duration
        warmup = compute_required_warmup_bars(self.strategy)
        plans = set()
        if not self.strategy.indicator_requirements or "warmup_bars" in self.strategy.metadata:
            plans.add(InputHistoryPlan(opened, warmup))
        for item in self.strategy.indicator_requirements:
            spec = get_registry().get(item.indicator_id).spec
            history = spec.resolve_input_history(dict(item.parameters))
            if history.anchor == "rolling":
                anchor = opened
                if item.capture_at_utc_minute is not None:
                    midnight = opened // 86_400_000 * 86_400_000
                    capture = midnight + item.capture_at_utc_minute * MINUTE - duration
                    anchor = min(anchor, capture)
                plans.add(InputHistoryPlan(anchor, warmup))
            else:
                bounds = history.session.bounds(opened)
                plans.add(InputHistoryPlan(min(opened, bounds.start_ms)))
                if history.predecessor_bars:
                    plans.add(InputHistoryPlan(bounds.day_start_ms, history.predecessor_bars))
        return plans

    def history_start(self, plans):
        return max(0, min(p.start_ms - p.predecessor_bars * self.traded.duration for p in plans))

    async def prepare_history(self, boundary):
        source = self.traded
        plans = self.history_plan(boundary - source.duration)
        start = self.history_start(plans)
        if all(t in source.rows for t in range(start, boundary, MINUTE)):
            self.start = start
            return True
        if start >= source.confirmed_until or min(source.rows) > start:
            await source.backfill(self.directory, start, boundary)
        ready = True
        for plan in plans:
            if not plan.predecessor_bars:
                ready &= plan.start_ms in source.rows
                continue
            prior = await source.predecessor_start(
                self.directory, plan.start_ms, plan.predecessor_bars
            )
            if prior is None:
                ready = False
            else:
                start = min(start, prior)
        self.start = start
        await source.verify_gaps(self.directory, start, boundary)
        return ready

    async def prepare_inputs(self, boundary):
        assert self.start is not None
        opened = boundary - self.traded.duration
        for source in self.sources:
            if source.needs_refresh(boundary):
                end = boundary - boundary % source.duration
                if not source.cursor or source.current < end:
                    continue
                try:
                    await source.refresh_history(
                        self.directory, max(0, self.start - 2 * source.duration), end
                    )
                except (ContinuityError, HTTPException):
                    continue
            session = self.input_sessions.get(source.symbol)
            if session and source.cursor:
                try:
                    await source.prepare_seed(self.directory, session.bounds(opened).day_start_ms)
                except (ContinuityError, HTTPException):
                    source.cursor = ""

    async def recover_input(self, source, tail=None):
        assert self.start is not None
        try:
            if tail is None:
                tail = await self.redis.hgetall("chart-tail:" + source.key)
            await source.restore(self.directory, tail, self.start - 2 * source.duration)
        except (ContinuityError, HTTPException, RedisError):
            source.cursor = ""

    async def read_updates(self):
        sources = [*self.sources, self.traded]
        for source in self.sources:
            if not source.cursor:
                await self.recover_input(source)
        cursors = {s.key: s.read_cursor for s in sources if s.cursor}
        batches = dict(
            cast(
                list[tuple[str, Batch]],
                await self.redis.xread(cursors, count=READ_LIMIT, block=1500),
            )
        )
        for source in sources:
            cursor = source.read_cursor
            if cursor and not await self.redis.xrange(source.key, min=cursor, max=cursor):
                if source is self.traded:
                    raise ContinuityError
                source.cursor = ""
        return ordered_updates(sources, batches)

    async def apply_earlier_inputs(self, millis):
        # Sequence numbers are stream-local. Hold the newest millisecond across
        # XREAD pages until a later publication rules out a traded close within it.
        for source in self.sources:
            if not source.cursor or not source.pending:
                continue
            if stream_position(source.pending[-1][0])[0] >= millis:
                continue
            try:
                for cursor, fields in source.pending:
                    source.advance(cursor, fields)
            except ContinuityError:
                await self.recover_input(source)
            source.pending.clear()

    async def traded_closes(self):
        while True:
            for source, cursor, fields in await self.read_updates():
                await self.apply_earlier_inputs(stream_position(cursor)[0])
                if source is self.traded:
                    if source.advance(cursor, fields):
                        yield self.traded.current
                elif source.cursor and stream_position(cursor) > stream_position(source.cursor):
                    # Recovery may already have captured the rest of this page.
                    source.pending.append((cursor, fields))

    async def rebuild_target(self, consumed):
        # HOLD carries the last explicit target. Include the whole gap and the
        # warmup before its first open, even when the last close is a HOLD.
        await self.capture_tail()
        source = self.traded
        tail = self.tails[source.key]
        if not tail.get("current"):
            raise ContinuityError
        opened = consumed - consumed % source.duration
        self.start = self.history_start(self.history_plan(opened))
        await source.restore(self.directory, tail, self.start)
        boundary = source.current - source.current % source.duration
        if boundary < opened:
            raise ContinuityError
        decisions = []
        if boundary > consumed:
            await source.confirm_history(self.directory, self.start, boundary)
            if not await self.prepare_history(opened + source.duration):
                raise ContinuityError
            try:
                inputs = await self.restore_replay_inputs(opened, boundary)
                decisions = await asyncio.to_thread(
                    self.missed_decisions, consumed, boundary, inputs
                )
                for feature in self.sources:
                    await self.check_replay_tail(feature)
            except (ContinuityError, HTTPException, RedisError):
                # Discard the whole feature snapshot. A price-only exit can still
                # protect exposure, but a HOLD must leave dependent replay pending.
                decisions = await asyncio.to_thread(self.missed_decisions, consumed, boundary, None)
                if not decisions:
                    raise
                # A complete Redis tail can precede repair of persisted minutes.
                for feature in self.sources:
                    self.tails[feature.key] = {}
        latest = await self.check_replay_tail(source)
        if int(json.loads(latest["current"])["t"]) >= boundary + source.duration:
            raise ContinuityError
        return max(consumed, boundary), decisions

    async def restore_replay_inputs(self, opened, boundary):
        assert self.start is not None
        timestamps = self.traded.buckets(self.start, boundary)
        inputs = {}
        for source in self.sources:
            await self.recover_input(source, self.tails[source.key])
            end = boundary - boundary % source.duration
            if not source.cursor or source.current < end:
                raise ContinuityError
            await source.confirm_history(
                self.directory, max(0, self.start - 2 * source.duration), end
            )
            inputs[source.symbol] = await self.replay_input(source, timestamps, opened, boundary)
        return inputs

    async def replay_input(self, source, timestamps, opened, boundary):
        session = self.input_sessions.get(source.symbol)
        duration = self.traded.duration
        if not session:
            return await asyncio.to_thread(source.aligned, timestamps, duration)

        frames = []
        bounds = session.bounds(opened)
        while bounds.day_start_ms < boundary:
            await source.prepare_seed(self.directory, bounds.day_start_ms)
            if not source.seed:
                raise ContinuityError
            # A closed session can have no bars while the traded market stays open.
            # Leave those features unavailable and seed the next day independently.
            day = [t for t in timestamps if bounds.day_start_ms <= t < bounds.day_end_ms]
            schedule = source.input_schedule(day, duration)
            frame = await asyncio.to_thread(source.aligned, schedule, duration)
            if frame.empty or frame.timestamp_ms.iloc[0] != schedule[0]:
                raise ContinuityError
            frames.append(frame)
            bounds = session.bounds(bounds.day_end_ms)
        return pd.concat(frames).drop_duplicates("timestamp_ms").sort_values("timestamp_ms")

    async def check_replay_tail(self, source):
        latest = await self.redis.hgetall("chart-tail:" + source.key)
        if (
            latest.get("continuity") != self.tails[source.key]["continuity"]
            or latest.get("instrument") != source.instrument
            or latest.get("environment", "").lower() != source.environment
            or not await self.redis.xrange(source.key, min=source.cursor, max=source.cursor)
        ):
            raise ContinuityError
        return latest

    def missed_decisions(self, consumed, boundary, inputs):
        source = self.traded
        timestamps = source.buckets(self.start, boundary)
        bars = source.aligned(timestamps, source.duration)
        if bars.empty or bars.timestamp_ms.iloc[-1] != boundary - source.duration:
            raise ContinuityError
        decisions = []
        for decision in evaluate_completed_bars(
            self.strategy,
            bars,
            self.timeframe,
            self.direction,
            feature_bars=(
                inputs if inputs is not None else {s.symbol: pd.DataFrame() for s in self.sources}
            ),
            history_complete=inputs is not None,
        ):
            if (
                isinstance(decision, TargetDecision)
                and decision.boundary_ms > consumed
                and decision.target_quantity is not None
                and (inputs is not None or decision.target_quantity == 0)
            ):
                decisions.append(decision)
        return decisions

    async def follow(self):
        if not self.tails:
            await self.capture_tail()
        tails, self.tails = self.tails, {}
        tail = tails[self.traded.key]
        if not tail.get("current"):
            raise ContinuityError
        self.start = self.history_start(self.history_plan(int(json.loads(tail["current"])["t"])))
        await self.traded.restore(self.directory, tail, self.start)
        for source in self.sources:
            await self.recover_input(source, tails[source.key])
        async for boundary in self.traded_closes():
            complete = await self.prepare_history(boundary)
            await self.prepare_inputs(boundary)
            yield await asyncio.to_thread(self.evaluate, boundary, complete)

    def evaluate(self, boundary, complete):
        assert self.start is not None
        duration = self.traded.duration
        for source in [self.traded, *self.sources]:
            source.trim(self.start - 2 * source.duration)
        timestamps = self.traded.buckets(self.start, boundary)
        bars = self.traded.aligned(timestamps, duration)
        if bars.empty or bars.timestamp_ms.iloc[-1] != boundary - duration:
            raise ContinuityError
        inputs = {}
        expected = len(timestamps)
        complete = complete and (
            not self.requires_full_range or self.traded.valid_range(self.start, boundary)
        )
        waiting = [] if complete and len(bars) == expected else [self.traded.symbol]
        for source in self.sources:
            # A rejoin snapshot can include corrections published after this close.
            if source.needs_refresh(boundary) or (
                source.cursor
                and stream_position(source.cursor)[0] >= stream_position(self.traded.cursor)[0]
            ):
                inputs[source.symbol] = pd.DataFrame()
                waiting.append(source.symbol)
                continue
            schedule = source.input_schedule(timestamps, duration)
            frame = source.aligned(schedule, duration)
            inputs[source.symbol] = frame
            if frame.empty or frame.timestamp_ms.iloc[-1] != boundary - duration:
                waiting.append(source.symbol)
            # A complete live tail can arrive before ingestion repairs a historical gap.
            if source.current >= boundary // source.duration * source.duration and (
                len(frame) != len(schedule)
            ):
                source.cursor = ""
                if source.symbol not in waiting:
                    waiting.append(source.symbol)
        self.waiting = ", ".join(waiting)
        decisions = evaluate_completed_bars(
            self.strategy,
            bars,
            self.timeframe,
            self.direction,
            feature_bars=inputs,
            history_complete=not waiting,
        )
        decision = None
        for decision in decisions:
            pass
        if decision is None or decision.boundary_ms != boundary:
            raise ContinuityError
        return decision
