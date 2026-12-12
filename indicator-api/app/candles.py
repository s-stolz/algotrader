import asyncio
from typing import Iterable

import pandas as pd
from algotrader_logger import get_logger
from db_accessor_client import (
    AsyncDatabaseAccessorClient,
    timeframe_to_minutes,
)
from db_accessor_client.live_candles import bucket_start

log = get_logger(__name__)

CANDLE_FIELDS = ["open", "high", "low", "close", "volume"]


async def get_candles(
    symbol: str | Iterable[str],
    timeframe: str,
    start_ms: int | None,
    end_ms: int | None,
    limit: int | None,
    exchange: str | None = None,
    concurrency: int = 10,
    market_id: int | None = None,
    market_ids: dict[str, int] | None = None,
) -> pd.DataFrame:
    """Fetch candles for one or many symbols.

    - If 'symbol' is a string: returns a single DataFrame.
    - If 'symbol' is an iterable of strings: returns a MultiIndex DataFrame

    Concurrency controls the number of parallel requests when fetching multiple symbols.
    """

    step = timeframe_to_minutes(timeframe) * 60000
    raw = (
        start_ms is not None
        and end_ms is not None
        and bucket_start(start_ms, step) == start_ms
        and bucket_start(end_ms, step) == end_ms
    )
    # Single symbol path
    if isinstance(symbol, str):
        async with AsyncDatabaseAccessorClient() as client:
            return await client.get_candles(
                symbol=symbol,
                timeframe=timeframe,
                exchange=exchange,
                market_id=market_id,
                start_ms=start_ms,
                end_ms=end_ms,
                limit=limit,
                raw=raw,
            )

    # Multiple symbols path
    semaphore = asyncio.Semaphore(concurrency)

    async def _bounded_fetch(
        client: AsyncDatabaseAccessorClient, symbol: str
    ) -> tuple[str, pd.DataFrame]:
        async with semaphore:
            data = await client.get_candles(
                market_id=market_ids[symbol] if market_ids else None,
                symbol=symbol,
                timeframe=timeframe,
                exchange=exchange,
                start_ms=start_ms,
                end_ms=end_ms,
                limit=limit,
                raw=raw,
            )
            return symbol, data

    all_dataframes = []
    async with AsyncDatabaseAccessorClient() as client:
        tasks = [asyncio.create_task(_bounded_fetch(client, s)) for s in symbol]
        for coro in asyncio.as_completed(tasks):
            fetched_symbol, df = await coro
            df.columns = pd.MultiIndex.from_product([df.columns, [fetched_symbol]])
            all_dataframes.append(df)
            log.debug(f"Fetched candles for symbol {fetched_symbol}:\n{df}")

    if not all_dataframes:
        return pd.DataFrame()
    return pd.concat(all_dataframes, axis=1)
