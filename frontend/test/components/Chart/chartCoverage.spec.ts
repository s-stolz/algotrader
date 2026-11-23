import { expect, it, vi } from 'vitest';
import { flushPromises } from '@vue/test-utils';
import { ChartCoverage } from '@/components/Chart/chartCoverage';
import {
  createFakeAdapter,
  candleUpdate,
  chartCandle,
  deferred,
} from './chartSession.fixtures';

it.each([true, false])(
  'repairs the frozen missing interval with history first = %s',
  async (historyFirst) => {
    const { adapter } = createFakeAdapter();
    const result = deferred<ReturnType<typeof chartCandle>[]>();
    const coverage = {
      read: vi.fn(() => result.promise),
      limitIndicators: vi.fn(),
    };
    const key = {
      symbol: 'EURUSD',
      timeframe: 'M1',
      exchange: 'FX',
      market_id: 1,
    };
    const join = new ChartCoverage(key, adapter.recovery, coverage);
    if (historyFirst) join.history(60000);
    join.record(candleUpdate(240000));
    join.record(candleUpdate(300000));
    if (!historyFirst) join.history(60000);
    expect(coverage.limitIndicators).toHaveBeenCalledWith(60000);
    expect(coverage.read).toHaveBeenCalledWith(
      key,
      { startMs: 60000, endMs: 240000 },
      expect.any(AbortSignal),
    );
    expect(adapter.recovery.recoverIndicators).not.toHaveBeenCalled();
    result.resolve([chartCandle(180000)]);
    await flushPromises();
    expect(adapter.recovery.merge).toHaveBeenCalledWith(
      [chartCandle(180000)],
      [],
    );
    expect(adapter.recovery.recoverIndicators).toHaveBeenCalledOnce();
    expect(coverage.limitIndicators).toHaveBeenLastCalledWith(null);
    join.stop();
  },
);

it('discards interval results after changing charts', async () => {
  const { adapter } = createFakeAdapter();
  const result = deferred<ReturnType<typeof chartCandle>[]>();
  const coverage = {
    read: vi.fn(() => result.promise),
    limitIndicators: vi.fn(),
  };
  const join = new ChartCoverage(
    { symbol: 'A', timeframe: 'M1', exchange: null },
    adapter.recovery,
    coverage,
  );
  join.history(60000);
  join.record(candleUpdate(300000));
  join.stop();
  result.resolve([chartCandle(180000)]);
  await flushPromises();
  expect(adapter.recovery.merge).not.toHaveBeenCalled();
});
