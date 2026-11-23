import { it, expect, vi } from 'vitest';
import { flushPromises } from '@vue/test-utils';
import { createChartSession } from '@/components/Chart/chartSession';
import {
  candleUpdate,
  chartCandle,
  createFakeAdapter,
  deferred,
} from './chartSession.fixtures';

const key = {
  source_type: 'broker' as const,
  market_id: 1,
  symbol: 'BTCUSD',
  timeframe: 'M1',
  exchange: 'FX',
};
const start = Date.parse('2026-11-20T17:55:00Z');

it.each(['history first', 'snapshot first'])(
  'joins all three minutes when %s',
  async (order) => {
    const { adapter, handlers } = createFakeAdapter();
    const history = deferred<ReturnType<typeof chartCandle>[]>();
    adapter.preparePreview = vi.fn();
    adapter.fetchCandles = vi.fn(() => history.promise);
    const coverage = { read: vi.fn(async () => []), limitIndicators: vi.fn() };
    adapter.recovery.coverage = coverage;
    let chart: number[] = [];
    adapter.recovery.lastTimestamp = () => chart.at(-1) ?? null;
    adapter.renderCandles = (_key, bars) => {
      chart = bars.map((b) => b.timestamp_ms);
    };
    const session = createChartSession(adapter);
    const open = session.setSession(key, (bar) => {
      if (chart.at(-1) !== bar.timestamp_ms) chart.push(bar.timestamp_ms);
    });
    const generation = vi.mocked(adapter.subscribeCandles).mock.calls[0][1];
    expect(generation).toEqual(expect.any(String));
    const emit = (offset: number, token = generation) => {
      for (const handler of handlers)
        handler({
          ...candleUpdate(start + offset * 60000),
          symbol: key.symbol,
          timeframe: key.timeframe,
          generation: token,
          snapshot: true,
        });
    };
    if (order === 'history first') {
      history.resolve([chartCandle(start)]);
      await open;
    }
    emit(1);
    emit(2);
    emit(2);
    emit(3, 'stale-subscription');
    if (order === 'snapshot first') {
      expect(chart).toEqual([start + 60000, start + 120000]);
      history.resolve([chartCandle(start)]);
      await open;
    }
    await flushPromises();
    expect(chart).toEqual([start, start + 60000, start + 120000]);
    expect(coverage.read).not.toHaveBeenCalled();
    await session.stop();
  },
);
