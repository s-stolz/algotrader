import { createPinia, setActivePinia } from 'pinia';
import { expect, it, vi } from 'vitest';
import { readChartCoverage } from '@/api/chartCoverage';
import { ChartCoverage } from '@/components/Chart/chartCoverage';
import { IndicatorLiveCoverage } from '@/stores/indicators/liveCoverage';
import { useIndicatorsStore } from '@/stores/indicatorsStore';
import { createFakeAdapter, candleUpdate } from './chartSession.fixtures';

vi.mock('@/api/chartCoverage', () => {
  const read = vi.fn();
  return { readChartCoverage: read, checkChartRecovery: read };
});
vi.mock('@/api/indicatorClient', () => ({
  requestIndicator: vi.fn(async () => ({ data: { indicator_data: [] } })),
}));

it.each(['candle', 'indicator'])(
  'backs off, resets after success, and cancels a pending %s history retry',
  async (series) => {
    vi.useFakeTimers();
    setActivePinia(createPinia());
    const key = {
      market_id: 1,
      symbol: 'EURUSD',
      timeframe: 'M1',
      exchange: 'FX',
    };
    const read = vi.mocked(readChartCoverage).mockReset();
    read.mockRejectedValue(new Error('unavailable'));
    const { adapter } = createFakeAdapter();
    const candles = new ChartCoverage(key, adapter.recovery, {
      read,
      limitIndicators: vi.fn(),
    });
    const store = useIndicatorsStore();
    const id = store.addIndicator(
      {
        id: 1,
        indicator_id: 'sma',
        name: 'SMA',
        overlay: true,
        parameters: {},
        inputs: [],
        outputs: {},
      },
      [],
      1,
    );
    const indicator = new IndicatorLiveCoverage(store.getById(id)!, {
      ...key,
      indicatorId: 1,
      parameters: {},
      clientIndicatorId: id,
    });
    const join = (from: number, to: number) => {
      if (series === 'candle') {
        candles.history(from);
        candles.record(candleUpdate(to));
      } else indicator.recover(from, to);
    };
    try {
      join(60000, 240000);
      for (const delay of [500, 1000, 2000, 4000, 8000, 16000, 30000, 30000]) {
        const calls = read.mock.calls.length;
        await vi.advanceTimersByTimeAsync(delay - 1);
        expect(read).toHaveBeenCalledTimes(calls);
        await vi.advanceTimersByTimeAsync(1);
        expect(read).toHaveBeenCalledTimes(calls + 1);
      }
      read.mockResolvedValueOnce([]);
      await vi.advanceTimersByTimeAsync(30000);
      join(240000, 480000);
      const next = read.mock.calls.length;
      await vi.advanceTimersByTimeAsync(500);
      expect(read).toHaveBeenCalledTimes(next + 1);
      candles.stop();
      indicator.stop();
      await vi.advanceTimersByTimeAsync(30000);
      expect(read).toHaveBeenCalledTimes(next + 1);
    } finally {
      candles.stop();
      indicator.stop();
      vi.useRealTimers();
    }
  },
);
