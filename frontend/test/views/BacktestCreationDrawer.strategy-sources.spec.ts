import { flushPromises } from '@vue/test-utils';
import { NInputNumber, NSelect } from 'naive-ui';
import { describe, expect, it, vi } from 'vitest';
import { fetchStrategyCatalog, previewBacktest } from '@/api/backtesterClient';
import {
  catalog,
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
  it('accepts a required builder input while its stop source is overridden', async () => {
    vi.mocked(fetchStrategyCatalog).mockResolvedValue([
      {
        ...catalog[0],
        provides: ['stop_loss'],
        parameters: [
          {
            name: 'atr_multiplier',
            type: 'float',
            required: true,
            nullable: false,
            purpose: 'stop_loss',
            minimum: 1,
          },
        ],
      },
    ]);
    const wrapper = openDrawer();
    await advancePreview();
    const stop = wrapper
      .findAllComponents(NSelect)
      .find((item) => item.attributes('aria-label') === 'Stop-loss source')!;
    stop.vm.$emit('update:value', 'none');
    await advancePreview();
    expect(previewBacktest).not.toHaveBeenCalled();
    const multiplier = wrapper
      .findAllComponents(NInputNumber)
      .find(
        (item) =>
          item.attributes('data-testid') === 'creation-param-atr_multiplier',
      )!;
    expect(multiplier.props('disabled')).toBe(false);
    multiplier.vm.$emit('update:value', 3);
    await advancePreview();
    const request = vi.mocked(previewBacktest).mock.lastCall?.[0];
    expect(request?.execution.stop_loss?.mode).toBe('none');
    expect(request?.parameter_axes.atr_multiplier).toEqual({
      mode: 'constant',
      value: 3,
    });
  });

  it('filters each source and retains compatible choices and parameter values', async () => {
    const strategy = catalog[0];
    vi.mocked(fetchStrategyCatalog).mockResolvedValue([
      {
        ...strategy,
        provides: ['stop_loss'],
        parameters: strategy.parameters.map((parameter) =>
          parameter.name === 'stop_loss_pct'
            ? { ...parameter, purpose: 'stop_loss' }
            : parameter,
        ),
      },
      { ...strategy, strategy_id: 'macd_ema', provides: [], parameters: [] },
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
      await flushPromises();
      expect(input().disabled).toBe(true);
      expect(
        document.querySelector<HTMLInputElement>(
          '[data-testid="creation-param-fast_window"] input',
        )!.disabled,
      ).toBe(false);
    }
    stop.vm.$emit('update:value', 'strategy');
    await flushPromises();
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
