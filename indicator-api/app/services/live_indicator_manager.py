from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import math
import os
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import numpy as np
import pandas as pd
import redis.asyncio as aioredis
from algotrader_logger import get_logger
from db_accessor_client import normalize_timeframe_code, timeframe_to_minutes
from db_accessor_client.chart_coverage import stored_candles
from db_accessor_client.live_candles import CandleFeed
from db_accessor_client.market_sources import BrokerMarketResolver
from indicator_engine import HistoryPolicy, ParamGrid, UpdateEngine, get_update_engine
from indicator_engine.adapters import bars_from_dataframe
from indicator_engine.core.registry import ResumableIndicator

from app import BATCH_ENGINE, ENGINE_REGISTRY, get_engine_id, supports_live
from app.candles import CANDLE_FIELDS, get_candles
from app.schemas_live import (
    LiveIndicatorStartResponse,
    LiveIndicatorStatusResponse,
    LiveIndicatorStopResponse,
    LiveIndicatorStreamRequest,
    LiveIndicatorWarmupInfo,
)
from app.services.candle_cache import CandleCache
from app.services.indicator_publication import IndicatorPublication
from app.services.live_daily_basket import LiveDailyBasket
from app.utils import resolve_indicator_parameters

if TYPE_CHECKING:
    from redis.typing import EncodableT, FieldT

log = get_logger(__name__)


def _redis_socket_timeout_seconds(block_ms: int) -> float | None:
    if block_ms <= 0:
        return None
    return (block_ms / 1000.0) + 1.0


@dataclass(frozen=True)
class LiveStreamSpec:
    account_id: str
    symbol: str
    timeframe: str
    indicator_id: int
    exchange: str | None
    parameters: dict[str, Any]
    market_id: int

    @property
    def engine_id(self) -> str:
        return get_engine_id(self.indicator_id)

    @property
    def stream_id(self) -> str:
        raw = json.dumps(self._canonical(), sort_keys=True, separators=(",", ":"))
        return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]

    @property
    def exchange_key(self) -> str:
        return (self.exchange or "na").upper()

    @property
    def indicator_stream_key(self) -> str:
        return (
            f"indicators:{self.account_id}:{self.exchange_key}:"
            f"{self.symbol}:{self.timeframe}:{self.stream_id}"
        )

    @property
    def signature_key(self) -> str:
        return json.dumps(self._canonical(), sort_keys=True, separators=(",", ":"))

    @classmethod
    def from_request(cls, request: LiveIndicatorStreamRequest) -> "LiveStreamSpec":
        timeframe_code = normalize_timeframe_code(request.timeframe)
        params = dict(request.parameters or {})
        return cls(
            account_id=request.account_id,
            symbol=request.symbol.upper(),
            timeframe=timeframe_code,
            indicator_id=int(request.indicator_id),
            exchange=request.exchange,
            parameters=params,
            market_id=request.market_id,
        )

    def _canonical(self) -> dict[str, Any]:
        return {
            "account_id": self.account_id,
            "market_id": self.market_id,
            "symbol": self.symbol,
            "timeframe": self.timeframe,
            "indicator_id": self.indicator_id,
            "exchange": self.exchange or "",
            "parameters": self.parameters,
        }


@dataclass
class LiveSession:
    spec: LiveStreamSpec
    ref_count: int
    task: asyncio.Task | None
    update_engine: Any
    running: bool
    publication: IndicatorPublication
    last_input: int | None = None
    daily_basket: LiveDailyBasket | None = None
    feed: CandleFeed | None = None


class LiveIndicatorManager:
    def __init__(
        self, candle_cache: CandleCache, market_resolver: BrokerMarketResolver | None = None
    ):
        self.candle_cache = candle_cache
        self.market_resolver = market_resolver or BrokerMarketResolver(
            os.getenv("ACCOUNT_ID", ""), os.getenv("CTRADER_HOST_TYPE", "")
        )
        self.resolvers = {
            account: BrokerMarketResolver(account, environment)
            for account, environment in json.loads(
                os.getenv("BROKER_ADDITIONAL_ROUTES", "{}")
            ).items()
        }
        self.resolvers[self.market_resolver.account_id] = self.market_resolver
        self.redis_host = os.getenv("REDIS_HOST", "redis")
        self.redis_port = int(os.getenv("REDIS_PORT", "6379"))
        self.redis_block_ms = int(os.getenv("INDICATOR_REDIS_BLOCK_MS", "5000"))
        self.redis_batch_size = int(os.getenv("INDICATOR_REDIS_BATCH_SIZE", "100"))
        self.stream_maxlen = int(os.getenv("INDICATOR_STREAM_MAXLEN", "10000"))
        self.history_rows = int(os.getenv("INDICATOR_LIVE_HISTORY_ROWS", "5000"))

        self._redis: aioredis.Redis | None = None
        self._sessions_by_key: dict[str, LiveSession] = {}
        self._key_by_stream_id: dict[str, str] = {}
        self._lock = asyncio.Lock()

    async def start_stream(
        self,
        request: LiveIndicatorStreamRequest,
    ) -> LiveIndicatorStartResponse:
        spec = LiveStreamSpec.from_request(request)
        self._validate_live_indicator(spec)
        request, market, dependencies = await self._resolve_market_request(request)
        spec = LiveStreamSpec.from_request(request)

        async with self._lock:
            existing = self._sessions_by_key.get(spec.signature_key)
            if existing is not None:
                existing.ref_count += 1
                warmup = self._build_warmup_info(spec=spec, seeded_bars=0, source="existing")
                return LiveIndicatorStartResponse(
                    stream_id=spec.stream_id,
                    redis_stream_key=spec.indicator_stream_key,
                    status="already_running",
                    warmup=warmup,
                )

            redis = await self._ensure_redis()
            publication = IndicatorPublication()
            await publication.initialize(redis, spec.indicator_stream_key)
            feed = None
            initial = []
            daily_basket = None
            update_engine = None
            history = ENGINE_REGISTRY.get(spec.engine_id).spec.resolve_input_history(
                spec.parameters
            )
            if history.anchor == "utc_day":
                sources = [
                    CandleFeed(redis, dependency, spec.timeframe) for dependency in dependencies
                ]
                daily_basket = LiveDailyBasket(spec, sources, publication)
                await daily_basket.initialize()
                seeded_bars, source = 0, "none"
            else:
                feed = CandleFeed(redis, market, spec.timeframe)
                initial = (await feed.snapshot()).points
                update_engine, seeded_bars, source = await self._start_rolling(
                    spec, initial[0]["timestamp_ms"] if initial else None
                )

            session = LiveSession(
                spec=spec,
                ref_count=1,
                task=None,
                update_engine=update_engine,
                running=True,
                daily_basket=daily_basket,
                feed=feed,
                publication=publication,
            )
            for candle in initial:
                await self._publish_bar(session, redis, candle)
            session.task = asyncio.create_task(self._run_session(session))
            session.task.add_done_callback(
                lambda task, stream_id=spec.stream_id: self._on_session_done(stream_id, task)
            )
            self._sessions_by_key[spec.signature_key] = session
            self._key_by_stream_id[spec.stream_id] = spec.signature_key

            return LiveIndicatorStartResponse(
                stream_id=spec.stream_id,
                redis_stream_key=spec.indicator_stream_key,
                status="started",
                warmup=self._build_warmup_info(spec=spec, seeded_bars=seeded_bars, source=source),
            )

    async def _resolve_market_request(
        self, request: LiveIndicatorStreamRequest
    ) -> tuple[LiveIndicatorStreamRequest, dict, list[dict]]:
        if request.account_id not in self.resolvers:
            raise ValueError("Live indicator account must match the connected broker account")
        resolver = self.resolvers[request.account_id]
        market = await resolver.resolve(request.market_id)
        required = ENGINE_REGISTRY.get(get_engine_id(request.indicator_id)).spec.required_assets
        dependencies = await resolver.dependencies(market, required or [])
        if request.symbol.upper() != market["symbol"].upper():
            raise ValueError("Live indicator symbol does not match market_id")
        if request.exchange is not None and request.exchange != market["exchange"]:
            raise ValueError("Live indicator exchange does not match market_id")
        return (
            request.model_copy(update={"symbol": market["symbol"], "exchange": market["exchange"]}),
            market,
            dependencies,
        )

    async def stop_stream(
        self,
        request: LiveIndicatorStreamRequest,
    ) -> LiveIndicatorStopResponse:
        if request.account_id not in self.resolvers:
            raise ValueError("Live indicator account must match the connected broker account")
        spec = LiveStreamSpec.from_request(request)

        async with self._lock:
            session = next(
                (
                    item
                    for item in self._sessions_by_key.values()
                    if item.spec.market_id == spec.market_id
                    and item.spec.account_id == spec.account_id
                    and item.spec.timeframe == spec.timeframe
                    and item.spec.indicator_id == spec.indicator_id
                    and item.spec.parameters == spec.parameters
                ),
                None,
            )
            if session is None:
                return LiveIndicatorStopResponse(stream_id=spec.stream_id, stopped=False)
            spec = session.spec

            session.ref_count = max(0, session.ref_count - 1)
            if session.ref_count > 0:
                return LiveIndicatorStopResponse(stream_id=spec.stream_id, stopped=False)

            session.running = False
            if session.task:
                session.task.cancel()
            self._sessions_by_key.pop(spec.signature_key, None)
            self._key_by_stream_id.pop(spec.stream_id, None)

        if session.task:
            try:
                await session.task
            except asyncio.CancelledError:
                pass

        return LiveIndicatorStopResponse(stream_id=spec.stream_id, stopped=True)

    def get_snapshot(self, stream_id):
        key = self._key_by_stream_id.get(stream_id)
        session = self._sessions_by_key.get(key) if key else None
        return session.publication.snapshot() if session and session.running else None

    async def get_status(self, stream_id: str) -> LiveIndicatorStatusResponse | None:
        async with self._lock:
            key = self._key_by_stream_id.get(stream_id)
            if key is None:
                return None
            session = self._sessions_by_key.get(key)
            if session is None:
                return None

            return LiveIndicatorStatusResponse(
                stream_id=stream_id,
                market_id=session.spec.market_id,
                running=session.running,
                account_id=session.spec.account_id,
                symbol=session.spec.symbol,
                timeframe=session.spec.timeframe,
                indicator_id=session.spec.indicator_id,
                exchange=session.spec.exchange,
                ref_count=session.ref_count,
                redis_stream_key=session.spec.indicator_stream_key,
            )

    async def shutdown(self) -> None:
        async with self._lock:
            sessions = list(self._sessions_by_key.values())
            self._sessions_by_key.clear()
            self._key_by_stream_id.clear()

        for session in sessions:
            session.running = False
            if session.task:
                session.task.cancel()

        for session in sessions:
            if session.task:
                try:
                    await session.task
                except asyncio.CancelledError:
                    pass

        if self._redis is not None:
            await self._redis.close()
            self._redis = None

    async def _ensure_redis(self) -> aioredis.Redis:
        if self._redis is None:
            self._redis = await aioredis.from_url(
                f"redis://{self.redis_host}:{self.redis_port}",
                decode_responses=True,
                protocol=2,
                socket_timeout=_redis_socket_timeout_seconds(self.redis_block_ms),
            )
        redis = self._redis
        assert redis is not None
        ping_result = redis.ping()
        if inspect.isawaitable(ping_result):
            await ping_result
        return redis

    def _validate_live_indicator(self, spec: LiveStreamSpec) -> None:
        if not supports_live(spec.indicator_id):
            raise ValueError(f"{spec.engine_id} is not supported for live streaming in v1")

    def _build_warmup_info(
        self,
        *,
        spec: LiveStreamSpec,
        seeded_bars: int,
        source: str,
    ) -> LiveIndicatorWarmupInfo:
        indicator = ENGINE_REGISTRY.get(spec.engine_id)
        plan = indicator.spec.plan_history(start_ms=0, params=spec.parameters)
        required = max(indicator.spec.warmup(spec.parameters), plan.predecessor_bars + 1)
        return LiveIndicatorWarmupInfo(
            required_bars=max(1, int(required)),
            seeded_bars=max(0, int(seeded_bars)),
            source=source,  # type: ignore[arg-type]
        )

    async def _start_rolling(
        self, spec: LiveStreamSpec, before_ms: int | None = None
    ) -> tuple[UpdateEngine, int, str]:
        indicator = ENGINE_REGISTRY.get(spec.engine_id)
        parameters = resolve_indicator_parameters(indicator.spec.parameters, spec.parameters)
        grid = ParamGrid(parameters)
        resumable = len(grid) == 1 and isinstance(indicator, ResumableIndicator)
        handoff = None
        if resumable:
            handoff = self.candle_cache.get_handoff(
                market_id=spec.market_id,
                exchange=spec.exchange,
                symbol=spec.symbol,
                timeframe=spec.timeframe,
                engine_id=spec.engine_id,
                parameters=parameters,
            )
        ready = indicator.spec.warmup(parameters)
        state = None
        candles = pd.DataFrame()
        if handoff is not None and before_ms is not None:
            timestamp = handoff.state.get("timestamp")
            if (
                timestamp is None
                or not 0 <= before_ms - timestamp <= timeframe_to_minutes(spec.timeframe) * 60000
            ):
                handoff = None
        if handoff is not None:
            state = handoff.state
            seeded, source = handoff.seeded_bars, "cache"
        else:
            candles, source = await self._load_warmup(spec, before_ms)
            seeded = len(candles)
            # With only the readiness window, registration already initializes
            # from those same rows. Bulk capture avoids replay of longer history.
            if resumable and seeded > ready:
                result = BATCH_ENGINE.run(
                    spec.engine_id,
                    bars_from_dataframe(candles, assets=[spec.symbol]),
                    grid,
                    capture_state=True,
                )
                state = result.initial_state

        engine = get_update_engine(
            history=HistoryPolicy(mode="rolling", max_rows=max(self.history_rows, ready)),
            registry=ENGINE_REGISTRY,
        )
        engine.register_indicator(
            indicator_id=spec.engine_id,
            timeframe=spec.timeframe,
            assets=[spec.symbol],
            fields=CANDLE_FIELDS,
            param_grid=grid,
            allow_out_of_order=True,
            initial_state=state,
        )
        if state is None:
            for timestamp, row in zip(
                candles.index, candles.to_numpy(dtype=np.float64), strict=True
            ):
                engine.on_bar(spec.timeframe, _to_timestamp_ms(timestamp), row[np.newaxis, :])
        return engine, seeded, source

    async def _load_warmup(
        self, spec: LiveStreamSpec, before_ms: int | None = None
    ) -> tuple[pd.DataFrame, str]:
        indicator = ENGINE_REGISTRY.get(spec.engine_id)
        plan = indicator.spec.plan_history(start_ms=0, params=spec.parameters)
        warmup = plan.predecessor_bars + 1

        warmup_df = self.candle_cache.get_tail(
            market_id=spec.market_id,
            exchange=spec.exchange,
            symbol=spec.symbol,
            timeframe=spec.timeframe,
            bars=warmup,
            before_ms=before_ms,
        )
        source = "cache"

        if warmup_df is None or warmup_df.empty or len(warmup_df) < warmup:
            read_started_at = time.time()
            warmup_df = await get_candles(
                symbol=spec.symbol,
                timeframe=spec.timeframe,
                start_ms=None,
                end_ms=before_ms,
                limit=warmup,
                market_id=spec.market_id,
                exchange=spec.exchange,
            )
            if before_ms is not None and not warmup_df.empty:
                step = timeframe_to_minutes(spec.timeframe) * 60000
                start = _to_timestamp_ms(warmup_df.index[-1]) + step
                if start < before_ms:
                    missing = await stored_candles(
                        spec.symbol, spec.timeframe, spec.exchange, spec.market_id, start, before_ms
                    )
                    if missing:
                        extra = pd.DataFrame(missing)
                        extra.index = pd.to_datetime(extra.pop("timestamp_ms"), unit="ms", utc=True)
                        warmup_df = pd.concat([warmup_df, extra]).tail(warmup)
            source = "database"
            self.candle_cache.put_current(
                market_id=spec.market_id,
                exchange=spec.exchange,
                symbol=spec.symbol,
                timeframe=spec.timeframe,
                candles=warmup_df,
                end_ms=before_ms,
                read_started_at=read_started_at,
            )

        if (
            warmup_df is None
            or warmup_df.empty
            or not all(field in warmup_df for field in CANDLE_FIELDS)
        ):
            return pd.DataFrame(), "none"
        return warmup_df.reindex(columns=CANDLE_FIELDS), source

    async def _run_session(self, session: LiveSession) -> None:
        redis = await self._ensure_redis()
        if session.daily_basket is not None:
            await session.daily_basket.run(
                redis, maxlen=self.stream_maxlen, count=self.redis_batch_size
            )
            return
        feed = session.feed
        assert feed is not None
        retry = False
        while session.running:
            try:
                if retry:
                    snap = await feed.snapshot()
                    if snap.points:
                        await self._reseed(session, redis, snap.points)
                async for batch in feed.changes(
                    count=self.redis_batch_size, block=self.redis_block_ms
                ):
                    if batch.snapshot:
                        await self._reseed(session, redis, batch.points)
                    else:
                        for candle in batch.points:
                            await self._publish_bar(session, redis, candle)
            except Exception:
                retry = True
                log.exception("Refreshing interrupted indicator %s", session.spec.stream_id)
                await asyncio.sleep(1)

    async def _reseed(self, session, redis, candles):
        session.publication.points.clear()
        session.last_input = None
        session.update_engine, _, _ = await self._start_rolling(
            session.spec, candles[0]["timestamp_ms"] if candles else None
        )
        for candle in candles:
            await self._publish_bar(session, redis, candle)

    async def _publish_bar(self, session, redis, candle):
        if session.last_input is not None:
            step = timeframe_to_minutes(session.spec.timeframe) * 60000
            if candle["timestamp_ms"] > session.last_input + step:
                for closed in await stored_candles(
                    session.spec.symbol,
                    session.spec.timeframe,
                    session.spec.exchange,
                    session.spec.market_id,
                    session.last_input,
                    candle["timestamp_ms"],
                ):
                    await self._calculate_bar(session, redis, closed)
        await self._calculate_bar(session, redis, candle)

    async def _calculate_bar(self, session, redis, candle):
        updated = session.update_engine.on_bar(
            timeframe=session.spec.timeframe,
            timestamp_ms=candle["timestamp_ms"],
            new_row=_candle_row(candle),
        )
        session.last_input = candle["timestamp_ms"]
        tensor = updated.get(session.spec.engine_id)
        if tensor is None:
            return

        output_values = _tensor_output_values(tensor)
        if output_values is None:
            return

        payload: dict[FieldT, EncodableT] = {
            "t": str(candle["timestamp_ms"]),
            "s": session.spec.stream_id,
            "i": str(session.spec.indicator_id),
            "d": json.dumps(output_values, separators=(",", ":")),
        }
        await session.publication.publish(
            redis, session.spec.indicator_stream_key, payload, self.stream_maxlen
        )

    def _on_session_done(self, stream_id: str, task: asyncio.Task) -> None:
        if task.cancelled():
            return
        try:
            exc = task.exception()
        except Exception as err:
            log.error("Live stream task completion check failed for %s: %s", stream_id, err)
            return
        if exc is not None:
            log.error("Live stream task crashed for %s: %s", stream_id, exc)


def _candle_row(candle: dict[str, float | int]) -> np.ndarray:
    return np.array(
        [
            [
                candle["open"],
                candle["high"],
                candle["low"],
                candle["close"],
                candle["volume"],
            ]
        ],
        dtype=np.float64,
    )


def _tensor_output_values(tensor: Any) -> dict[str, float | None] | None:
    output_names = tensor.coords.get("output")
    if output_names is None:
        return None
    return {
        str(output_name): _safe_float(tensor.data[0, 0, o_idx, 0])
        for o_idx, output_name in enumerate(output_names)
    }


def _safe_float(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return number


def _to_timestamp_ms(value: Any) -> int:
    if isinstance(value, pd.Timestamp):
        return int(value.value // 1_000_000)

    ts = pd.to_datetime(value, utc=True, errors="coerce")
    if pd.isna(ts):
        raise ValueError(f"Cannot convert timestamp value to epoch ms: {value}")
    return int(ts.value // 1_000_000)
