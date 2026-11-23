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

it('rereads raw storage after ingestion confirms a sparse interval', async () => {
  const confirm = vi.fn(async () =>
    Response.json({ start_ms: 60000, end_ms: 180000 }),
  );
  vi.stubGlobal('fetch', confirm);
  vi.mocked(fetchCandles)
    .mockResolvedValueOnce([])
    .mockResolvedValueOnce([bar(120000)]);
  expect(await readChartCoverage(key, interval, signal)).toEqual([bar(120000)]);
  expect(confirm).toHaveBeenCalledWith(
    '/api/ingestion/chart-coverage/7?start_ms=60000&end_ms=180000',
    { method: 'POST', signal },
  );
  expect(fetchCandles).toHaveBeenCalledTimes(2);
});
it('accepts contiguous M1 storage without a broker history request', async () => {
  const confirm = vi.fn();
  vi.stubGlobal('fetch', confirm);
  vi.mocked(fetchCandles).mockResolvedValueOnce([bar(60000), bar(120000)]);
  expect(await readChartCoverage(key, interval, signal)).toHaveLength(2);
  expect(confirm).not.toHaveBeenCalled();
});
it('keeps incomplete source confirmation unresolved', async () => {
  vi.stubGlobal(
    'fetch',
    vi.fn(async () => Response.json({ start_ms: 60000, end_ms: 120000 })),
  );
  vi.mocked(fetchCandles).mockResolvedValueOnce([]);
  await expect(readChartCoverage(key, interval, signal)).rejects.toThrow(
    'Incomplete',
  );
  expect(fetchCandles).toHaveBeenCalledOnce();
});
