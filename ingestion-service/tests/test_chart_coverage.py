import asyncio
import unittest
from unittest.mock import AsyncMock

from main import IngestionService, SymbolRuntimeState


class ChartCoverageTests(unittest.IsolatedAsyncioTestCase):
    async def test_equal_requests_share_confirmation_and_failed_intervals_can_retry(self):
        service = IngestionService.__new__(IngestionService)
        service._state_by_id = {
            1: SymbolRuntimeState(1, "BTCUSD", "FX", "stream", live_start_ms=60000)
        }
        service._owned_tasks = set()
        service._history_semaphore = asyncio.Semaphore(1)
        service._utc_now_ms = lambda: 240001
        gate = asyncio.Event()

        async def verify(*args):
            await gate.wait()
            raise RuntimeError("broker did not finish")

        service._backfill_symbol = AsyncMock(side_effect=verify)
        first = asyncio.create_task(service.verify_chart_interval(1, 60000, 180000))
        second = asyncio.create_task(service.verify_chart_interval(1, 60000, 180000))
        await asyncio.sleep(0)
        gate.set()
        results = await asyncio.gather(first, second, return_exceptions=True)
        self.assertTrue(all(isinstance(err, RuntimeError) for err in results))
        service._backfill_symbol.assert_awaited_once_with(1, "BTCUSD", 60000, 179999)
        service._backfill_symbol = AsyncMock()
        await service.verify_chart_interval(1, 60000, 180000)
        service._backfill_symbol.assert_awaited_once()
        with self.assertRaises(ValueError):
            await service.verify_chart_interval(1, 180000, 300000)
