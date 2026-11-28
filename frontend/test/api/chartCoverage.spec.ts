import { afterEach, expect, it, vi } from 'vitest';
import { readChartCoverage } from '@/api/chartCoverage';
import { fetchCandles } from '@/api/candleClient';
import type { ChartCandle } from '@/types/contracts';

vi.mock('@/api/candleClient', () => ({ fetchCandles: vi.fn() }));
afterEach(() => {
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

const key = { market_id: 7, symbol: 'BTCUSD', timeframe: 'M1', exchange: 'FX' };
const interval = { startMs: 60000, endMs: 180000 };
const signal = new AbortController().signal;
const bar = (timestamp_ms: number): ChartCandle => ({
  timestamp_ms,
  time: timestamp_ms / 1000,
  open: 1,
  high: 1,
  low: 1,
  close: 1,
  volume: 1,
});

it('returns available storage for a sparse interval without starting a backfill', async () => {
  const fetch = vi.fn(async () => Response.json({ recovering: false }));
  vi.stubGlobal('fetch', fetch);
  vi.mocked(fetchCandles).mockResolvedValueOnce([bar(120000)]);
  expect(await readChartCoverage(key, interval, signal)).toEqual([bar(120000)]);
  expect(fetchCandles).toHaveBeenCalledOnce();
  expect(fetch).toHaveBeenCalledWith(
    '/api/ingestion/chart-coverage/7?start_ms=60000&end_ms=180000',
    { signal },
  );
});
