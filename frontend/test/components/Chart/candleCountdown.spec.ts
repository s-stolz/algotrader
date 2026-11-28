import { afterEach, expect, it, vi } from 'vitest';
import { createCandleCountdown } from '@/components/Chart/candleCountdown';

import { CandlestickSeries, type UTCTimestamp } from 'lightweight-charts';
import { createTestChart } from '../../utils/chart/realChart.fixtures';

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

it('ticks independently of same-candle updates and clears at expiry', () => {
  vi.useFakeTimers();
  vi.setSystemTime(0);
  const setTitle = vi.fn();
  const countdown = createCandleCountdown(setTitle);
  countdown.observe(0, 'H1');
  countdown.observe(0, 'H1');
  expect(setTitle.mock.calls).toEqual([['1:00:00']]);
  vi.advanceTimersByTime(1000);
  expect(setTitle).toHaveBeenLastCalledWith('59:59');
  vi.setSystemTime(3_600_000);
  vi.advanceTimersByTime(1000);
  expect(setTitle).toHaveBeenLastCalledWith('');
  countdown.observe(3_600_000, 'M1');
  expect(setTitle).toHaveBeenLastCalledWith('00:59');
  countdown.clear();
  expect(vi.getTimerCount()).toBe(0);
  expect(setTitle).toHaveBeenLastCalledWith('');
});

it('preserves incoming prices and keeps counting while scrolled back', () => {
  vi.useFakeTimers();
  const { chart, flush, cleanup } = createTestChart();
  const series = chart.addSeries(CandlestickSeries);
  const bars = Array.from({ length: 100 }, (_, i) => ({
    time: ((i + 1) * 60) as UTCTimestamp,
    open: 10,
    high: 12,
    low: 9,
    close: 10,
  }));
  const live = bars[99]!;
  vi.setSystemTime(live.time * 1000);
  const countdown = createCandleCountdown((title) => {
    series.applyOptions({ title });
  });
  try {
    series.setData(bars);
    countdown.observe(live.time * 1000, 'M1');
    for (const price of [11, 12]) {
      series.update({ ...live, close: price });
      countdown.observe(live.time * 1000, 'M1');
      expect(series.lastValueData(true)).toMatchObject({ price });
    }
    chart.timeScale().setVisibleLogicalRange({ from: 0, to: 15 });
    flush();
    vi.advanceTimersByTime(2000);
    expect(series.options().title).toBe('00:58');
    expect(series.lastValueData(false)).toMatchObject({ price: 10 });
    chart.timeScale().scrollToPosition(0, false);
    flush();
    expect(series.lastValueData(false)).toMatchObject({ price: 12 });
  } finally {
    countdown.clear();
    cleanup();
  }
});
