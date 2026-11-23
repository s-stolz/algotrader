from __future__ import annotations

import json
from typing import Any, cast

from app.application.interfaces import RedisPublisherPort
from app.domain.models import Tick, Trendbar
from app.domain.value_objects import AccountId, Timeframe
from app.infrastructure.candle_publication import PUBLISH_CANDLE
from app.settings import Settings
from redis.asyncio import Redis


class RedisStreamsPublisher(RedisPublisherPort):
    def __init__(self, redis: Redis, settings: Settings, *, environment: str = "") -> None:
        self._environment = environment
        self._redis = redis
        self._settings = settings

    async def publish_tick(self, tick: Tick, account_id: AccountId, symbol: str) -> None:
        key = f"ticks:{account_id}:{symbol}"
        fields = {
            "b": f"{tick.b:.{tick.digits}f}",
            "a": f"{tick.a:.{tick.digits}f}",
            "t": str(tick.t),
        }
        await self._xadd(key, fields, self._settings.tick_stream_maxlen)

    async def reset_candle_snapshot(
        self, account_id: AccountId, symbol: str, timeframe: Timeframe
    ) -> None:
        await self._redis.delete(f"chart-tail:candles:{account_id}:{symbol}:{timeframe.value}")

    async def publish_candle(
        self,
        account_id: AccountId,
        symbol: str,
        timeframe: Timeframe,
        candle: Trendbar,
    ) -> None:
        key = f"candles:{account_id}:{symbol}:{timeframe.value}"
        if not candle.continuity:
            raise ValueError("Live Candle publication requires continuity")
        d = candle.digits
        fields = {
            "continuity": candle.continuity,
            "o": f"{candle.o:.{d}f}",
            "h": f"{candle.h:.{d}f}",
            "l": f"{candle.l:.{d}f}",
            "c": f"{candle.c:.{d}f}",
            "v": str(candle.v),
            "t": str(candle.t),
        }
        instrument = str(candle.broker_symbol_id or "")
        payload = json.dumps(
            {k: v for k, v in fields.items() if k != "continuity"}, separators=(",", ":")
        )
        fields.update(instrument=instrument, environment=self._environment)
        await self._redis.eval(
            PUBLISH_CANDLE,
            2,
            key,
            f"chart-tail:{key}",
            candle.continuity,
            instrument,
            self._environment,
            str(candle.t),
            payload,
            str(self._settings.candle_stream_maxlen or 0),
            *(part for item in fields.items() for part in item),
        )

    async def publish_order_event(self, account_id: AccountId, event: dict) -> None:
        key = f"order-events:{account_id}"
        await self._xadd(key, self._stringify(event), None)

    async def publish_trade_event(self, account_id: AccountId, event: dict) -> None:
        key = f"trade-events:{account_id}"
        await self._xadd(key, self._stringify(event), None)

    async def _xadd(self, key: str, fields: dict[str, str], max_len: int | None) -> None:
        if max_len:
            await self._redis.xadd(
                key,
                cast(Any, fields),
                maxlen=max_len,
                approximate=True,
            )
            return

        await self._redis.xadd(key, cast(Any, fields))

    @staticmethod
    def _stringify(payload: dict[str, Any]) -> dict[str, str]:
        return {str(k): str(v) for k, v in payload.items()}

    async def close(self) -> None:
        await self._redis.close()
