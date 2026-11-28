from .client import AsyncDatabaseAccessorClient


async def stored_candles(
    symbol: str, timeframe: str, exchange: str | None, market_id: int, start: int, end: int
) -> list[dict]:
    async with AsyncDatabaseAccessorClient() as storage:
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


async def recovery_overlaps(market_id: int, account_id: str, start: int, end: int) -> bool:
    async with AsyncDatabaseAccessorClient() as storage:
        pending = await storage.get_pending_recovery(market_id, account_id)
        return bool(pending and pending["next_ms"] < end and pending["target_ms"] >= start)
