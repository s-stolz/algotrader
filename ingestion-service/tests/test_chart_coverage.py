import asyncio
import unittest
from unittest.mock import AsyncMock, Mock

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

    async def test_recovery_and_chart_windows_serialize_per_market(self):
        service = IngestionService.__new__(IngestionService)
        btc = SymbolRuntimeState(1, "BTCUSD", "FX", "btc")
        eth = SymbolRuntimeState(2, "ETHUSD", "FX", "eth")
        service._state_by_id = {1: btc, 2: eth}
        service._owned_tasks = set()
        service._shutdown = False
        service._utc_now_ms = lambda: 300000
        service.config = Mock(recovery_backoff_initial_seconds=1, broker_account_id="1")
        service.logger = Mock()
        service.db_client = Mock()
        window = dict(next_ms=60000, target_ms=119999, trigger="startup", revision=1)
        service._db_call = AsyncMock(side_effect=[window, True, None])
        service._history_semaphore = asyncio.Semaphore(2)
        started = asyncio.Event()
        release = asyncio.Event()
        other_market = asyncio.Event()
        active = set()
        overlaps = []

        async def backfill(market, symbol, start, end):
            if market in active:
                overlaps.append(market)
            active.add(market)
            if market == 1:
                started.set()
                await release.wait()
                await asyncio.sleep(0)
            else:
                other_market.set()
            active.discard(market)

        service._backfill_symbol = AsyncMock(side_effect=backfill)
        btc.recovery_requested.set()
        worker = asyncio.create_task(service._recover_market(btc))
        try:
            await asyncio.wait_for(started.wait(), 1)
            checks = asyncio.gather(
                service.verify_chart_interval(1, 60000, 120000),
                service.verify_chart_interval(1, 180000, 240000),
                service.verify_chart_interval(2, 60000, 120000),
            )
            try:
                await asyncio.wait_for(other_market.wait(), 1)
            finally:
                release.set()
                await checks
            self.assertEqual(overlaps, [])
            self.assertEqual(service._backfill_symbol.await_count, 4)
        finally:
            release.set()
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
