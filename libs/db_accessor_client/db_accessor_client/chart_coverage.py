"""Read a frozen chart interval and confirm sparse storage through ingestion."""

import os

import httpx

from .client import AsyncDatabaseAccessorClient
from .timeframes import timeframe_to_minutes

DAY_MS = 86400000


async def confirmed_candles(
    symbol: str, timeframe: str, exchange: str | None, market_id: int, start: int, end: int
) -> list[dict]:
    step = timeframe_to_minutes(timeframe) * 60000
    async with AsyncDatabaseAccessorClient() as storage:

        async def read():
            frame = await storage.get_candles(
                symbol,
                timeframe,
                exchange=exchange,
                market_id=market_id,
                start_ms=start,
                end_ms=end,
                include_timestamp_ms=True,
                raw=True,
            )
            return frame.to_dict("records")

        if step == 60000:
            rows = await read()
            if len(rows) * step == end - start:
                return rows
        host = os.getenv("INGESTION_API_HOST", "ingestion-service")
        port = os.getenv("INGESTION_API_PORT", "8080")
        async with httpx.AsyncClient(timeout=60) as client:
            for left in range(start, end, DAY_MS):
                result = await client.post(
                    f"http://{host}:{port}/chart-coverage/{market_id}",
                    params={"start_ms": left, "end_ms": min(left + DAY_MS, end)},
                )
                result.raise_for_status()
                receipt = result.json()
                if receipt.get("start_ms") != left or receipt.get("end_ms") != min(
                    left + DAY_MS, end
                ):
                    raise ValueError("Incomplete chart history confirmation")
        return await read()
