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

it.each(['history first', 'snapshot first'])(
  'keeps the complete broker H1 close over a lagging aggregate with %s',
  async (order) => {
    const { adapter, handlers } = createFakeAdapter();
    const hour = Date.parse('2026-11-20T17:00Z');
    const h1 = { ...key, timeframe: 'H1' };
    const history = deferred<ReturnType<typeof chartCandle>[]>();
    adapter.preparePreview = vi.fn();
    adapter.fetchCandles = () => history.promise;
    adapter.recovery.coverage = {
      read: vi.fn(async () => []),
      limitIndicators: vi.fn(),
    };
    const closes = new Map<number, number>();
    adapter.hasCandle = (time) => closes.has(time);
    adapter.recovery.lastTimestamp = () => [...closes.keys()].at(-1) ?? null;
    adapter.renderCandles = (_key, bars) => {
      closes.clear();
      for (const bar of bars) closes.set(bar.timestamp_ms, bar.close);
    };
    const session = createChartSession(adapter);
    const open = session.setSession(h1, (bar) => {
      closes.set(bar.timestamp_ms, bar.close);
    });
    const generation = vi.mocked(adapter.subscribeCandles).mock.calls[0][1];
    const finishHistory = () => history.resolve([chartCandle(hour, 1)]);
    if (order === 'history first') {
      finishHistory();
      await open;
    }
    for (const [time, close] of [
      [hour, 2],
      [hour + 3600000, 3],
    ] as const)
      for (const handler of handlers)
        handler({
          ...candleUpdate(time, close),
          symbol: h1.symbol,
          timeframe: h1.timeframe,
          generation,
          snapshot: true,
        });
    if (order === 'snapshot first') {
      finishHistory();
      await open;
    }
    expect([...closes.values()]).toEqual([2, 3]);
    await session.stop();
  },
);
