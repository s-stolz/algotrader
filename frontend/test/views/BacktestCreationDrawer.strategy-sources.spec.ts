import { NInputNumber, NSelect } from 'naive-ui';
import { describe, expect, it, vi } from 'vitest';
import { fetchStrategyCatalog, previewBacktest } from '@/api/backtesterClient';
import {
  strategyWithStopParameter,
  creationSetup,
  openDrawer,
  advancePreview,
} from './creationFixtures';

vi.mock('@/api/backtesterClient', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/backtesterClient')>()),
  fetchStrategyCatalog: vi.fn(),
  submitBacktest: vi.fn(),
  previewBacktest: vi.fn(),
  fetchBacktestCapabilities: vi.fn(),
}));

describe('strategy-provided setup sources', () => {
  creationSetup();
  it('restores breakout defaults and preserves explicit exit choices', async () => {
    vi.mocked(fetchStrategyCatalog).mockResolvedValue([
      {
        ...strategyWithStopParameter,
        strategy_id: 'macd_ema',
        provides: [],
        parameters: [],
      },
      {
        ...strategyWithStopParameter,
        strategy_id: 'opening_range_breakout',
        execution_mode: 'orders',
        provides: ['stop_loss', 'take_profit'],
        parameters: [],
      },
    ]);
    const wrapper = openDrawer();
    await advancePreview();
    const selects = wrapper.findAllComponents(NSelect);
    const strategy = selects.find(
      (item) => item.attributes('data-testid') === 'creation-strategy',
    )!;
    const stop = selects.find(
      (item) => item.attributes('aria-label') === 'Stop-loss source',
    )!;
    const profit = selects.find(
      (item) => item.attributes('aria-label') === 'Take-profit source',
    )!;
    const execution = () =>
      vi.mocked(previewBacktest).mock.lastCall?.[0].execution;

    expect(stop.props('value')).toBe('none');
    expect(execution()?.stop_loss?.mode).toBe('none');
    strategy.vm.$emit('update:value', 'opening_range_breakout');
    await advancePreview();
    expect(stop.props('value')).toBe('strategy');
    expect(profit.props('value')).toBe('strategy');
    expect(execution()?.stop_loss?.mode).toBe('strategy');
    expect(execution()?.take_profit?.mode).toBe('strategy');

    stop.vm.$emit('update:value', 'none');
    profit.vm.$emit('update:value', 'percent');
    strategy.vm.$emit('update:value', 'macd_ema');
    await advancePreview();
    strategy.vm.$emit('update:value', 'opening_range_breakout');
    await advancePreview();
    expect(stop.props('value')).toBe('none');
    expect(execution()?.stop_loss?.mode).toBe('none');
    expect(execution()?.take_profit).toEqual({ mode: 'percent', value: 1 });
  });
  it('filters each source and retains compatible choices and parameter values', async () => {
    vi.mocked(fetchStrategyCatalog).mockResolvedValue([
      { ...strategyWithStopParameter, provides: ['stop_loss'] },
      {
        ...strategyWithStopParameter,
        strategy_id: 'macd_ema',
        provides: [],
        parameters: [],
      },
    ]);
    const wrapper = openDrawer();
    await advancePreview();
    const select = (label: string) =>
      wrapper
        .findAllComponents(NSelect)
        .find((item) => item.attributes('aria-label') === label)!;
    const sizing = select('Sizing mode');
    const stop = select('Stop-loss source');
    const profit = select('Take-profit source');
    expect(sizing.props('value')).toBe('units');
    expect(profit.props('value')).toBe('none');
    expect(stop.props('value')).toBe('strategy');
    expect(sizing.props('options')).not.toContainEqual(
      expect.objectContaining({ value: 'strategy' }),
    );
    expect(profit.props('options')).not.toContainEqual(
      expect.objectContaining({ value: 'strategy' }),
    );
    expect(stop.props('options')).toContainEqual(
      expect.objectContaining({ value: 'strategy' }),
    );
    const input = () =>
      document.querySelector<HTMLInputElement>(
        '[data-testid="creation-param-stop_loss_pct"] input',
      )!;
    expect(input().closest('.parameters-section')).toBeTruthy();
    expect(input().disabled).toBe(false);
    const multiplier = wrapper
      .findAllComponents(NInputNumber)
      .find(
        (item) =>
          item.attributes('data-testid') === 'creation-param-stop_loss_pct',
      )!;
    multiplier.vm.$emit('update:value', 3);
    for (const source of ['none', 'percent', 'distance', 'ticks']) {
      stop.vm.$emit('update:value', source);
      await advancePreview();
      const request = vi.mocked(previewBacktest).mock.lastCall?.[0];
      expect(request?.execution.stop_loss?.mode).toBe(source);
      expect(request?.parameter_axes).not.toHaveProperty('stop_loss_pct');
      expect(input().disabled).toBe(true);
      expect(
        document.querySelector<HTMLInputElement>(
          '[data-testid="creation-param-fast_window"] input',
        )!.disabled,
      ).toBe(false);
    }
    stop.vm.$emit('update:value', 'strategy');
    await advancePreview();
    expect(
      vi.mocked(previewBacktest).mock.lastCall?.[0].parameter_axes
        .stop_loss_pct,
    ).toEqual({ mode: 'constant', value: 3 });
    expect(input().disabled).toBe(false);
    expect(multiplier.props('value')).toBe(3);
    profit.vm.$emit('update:value', 'percent');
    wrapper
      .findAllComponents(NSelect)
      .find((item) => item.attributes('data-testid') === 'creation-strategy')!
      .vm.$emit('update:value', 'macd_ema');
    await advancePreview();
    expect(stop.props('value')).toBe('none');
    expect(stop.props('options')).not.toContainEqual(
      expect.objectContaining({ value: 'strategy' }),
    );
    expect(profit.props('value')).toBe('percent');
    expect(
      vi.mocked(previewBacktest).mock.lastCall?.[0].execution.sizing,
    ).toMatchObject({ mode: 'units', value: 1 });
  });
});
