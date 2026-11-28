import { describe, expect, it, vi } from 'vitest';
import { createChartSession } from '@/components/Chart/chartSession';
import type { ChartCandle } from '@/types/contracts';
import {
  brokerKey,
  chartCandle,
  deferred,
  createFakeAdapter,
} from './chartSession.fixtures';

describe('chart session candle fetch sequencing', () => {
  it('ignores a stale historical candle fetch result after the session key changes', async () => {
    const { adapter } = createFakeAdapter();
    const firstFetch = deferred<ChartCandle[]>();
    const currentCandles = [chartCandle(600_000, 2.5)];

    vi.mocked(adapter.fetchCandles).mockImplementation((key) => {
      if (key.symbol === 'EURUSD') {
        return firstFetch.promise;
      }

      return Promise.resolve(currentCandles);
    });

    const session = createChartSession(adapter);
    const firstSession = session.setSession(brokerKey, vi.fn());
    await vi.waitFor(() => {
      expect(adapter.fetchCandles).toHaveBeenCalledWith(
        brokerKey,
        expect.any(AbortSignal),
      );
    });

    await session.setSession(
      { ...brokerKey, symbol: 'GBPUSD', market_id: 2 },
      vi.fn(),
    );

    firstFetch.resolve([chartCandle(300_000)]);
    await firstSession;

    expect(adapter.renderCandles).not.toHaveBeenCalledWith(
      expect.objectContaining({
        symbol: 'EURUSD',
        timeframe: 'M5',
      }),
      expect.anything(),
    );
    expect(adapter.requestIndicators).not.toHaveBeenCalledWith(
      expect.objectContaining({
        symbol: 'EURUSD',
        timeframe: 'M5',
      }),
    );
    expect(adapter.renderCandles).toHaveBeenCalledWith(
      { ...brokerKey, symbol: 'GBPUSD', market_id: 2 },
      currentCandles,
    );
  });

  it('renders the current fetch result before requesting indicators for the same key', async () => {
    const { adapter, events, fetchedCandles } = createFakeAdapter();
    const session = createChartSession(adapter);

    await session.setSession(brokerKey, vi.fn());

    expect(adapter.renderCandles).toHaveBeenCalledWith(
      brokerKey,
      fetchedCandles,
    );
    expect(adapter.requestIndicators).toHaveBeenCalledWith(brokerKey);
    expect(events.indexOf('render:EURUSD:FX:M5')).toBeLessThan(
      events.indexOf('indicators:EURUSD:FX:M5'),
    );
  });

  it('unsubscribes old live indicator streams when the session changes', async () => {
    const { adapter } = createFakeAdapter();
    const session = createChartSession(adapter);

    await session.setSession(brokerKey, vi.fn());
    vi.mocked(adapter.unsubscribeIndicators).mockClear();

    await session.setSession(
      { ...brokerKey, symbol: 'GBPUSD', market_id: 2 },
      vi.fn(),
    );

    expect(adapter.unsubscribeIndicators).toHaveBeenCalledOnce();
  });
});
