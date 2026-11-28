import { expect, it, vi } from 'vitest';
import { flushPromises } from '@vue/test-utils';
import { ChartRecovery } from '@/components/Chart/chartRecovery';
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

it('rereads a quiet market on reconnect before a new live candle arrives', async () => {
  const { adapter } = createFakeAdapter();
  const read = vi.fn(async () => [chartCandle(360000)]);
  adapter.recovery.coverage = { read, limitIndicators: vi.fn() };
  const recovery = new ChartRecovery(adapter.recovery);
  const key = {
    market_id: 1,
    symbol: 'EURUSD',
    timeframe: 'M1',
    exchange: 'FX',
  };
  const clock = vi.spyOn(Date, 'now').mockReturnValue(420001);
  try {
    recovery.start(key);
    recovery.historyLoaded(300000);
    for (const [, listener] of vi.mocked(adapter.recovery.on).mock.calls)
      listener();
    await flushPromises();
    expect(read).toHaveBeenCalledWith(
      key,
      { startMs: 300000, endMs: 420000 },
      expect.any(AbortSignal),
    );
    expect(adapter.recovery.merge).toHaveBeenCalledWith(
      [chartCandle(360000)],
      [],
    );
  } finally {
    clock.mockRestore();
    recovery.stop();
  }
});

it('keeps a fresh M30 snapshot when reconnect storage returns later', async () => {
  const { adapter } = createFakeAdapter();
  const key = {
    market_id: 1,
    symbol: 'EURUSD',
    timeframe: 'M30',
    exchange: 'FX',
  };
  const reply = deferred<ReturnType<typeof chartCandle>[]>();
  const coverage = {
    read: vi.fn(() => reply.promise),
    limitIndicators: vi.fn(),
  };
  const join = new ChartCoverage(key, adapter.recovery, coverage);
  const start = 1800000;
  join.history(start);
  join.reconnect(start, start * 2);
  const native = {
    ...candleUpdate(start, 99),
    snapshot: true,
    snapshotStart: true,
  };
  join.record(native);
  join.record(candleUpdate(start * 2));
  reply.resolve([chartCandle(start, 3)]);
  await flushPromises();
  expect(adapter.recovery.merge).toHaveBeenCalledWith(
    [chartCandle(start, 3)],
    [native],
  );
  join.stop();
});
