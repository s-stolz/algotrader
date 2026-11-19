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

describe('risk sizing stop-loss validation', () => {
  creationSetup();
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
  it.each(['risk', 'equity_risk'])(
    'highlights disabled stop protection for %s',
    async (mode) => {
      const wrapper = openDrawer();
      await advancePreview();
      const select = (label: string) =>
        wrapper
          .findAllComponents(NSelect)
          .find((item) => item.attributes('aria-label') === label)!;
      select('Stop-loss source').vm.$emit('update:value', 'none');
      await advancePreview();
      const previews = vi.mocked(previewBacktest).mock.calls.length;
      select('Sizing mode').vm.$emit('update:value', mode);
      await advancePreview();
      expect(select('Stop-loss source').props('status')).toBe('error');
      const stopField = document.querySelector(
        '[data-setup-field="stop_loss"]',
      )!;
      expect(stopField.querySelector('[role="alert"]')).toBeNull();
      expect(stopField.querySelector('p')).toBeNull();
      const errorIcon = stopField.querySelector(
        '[aria-label="Error: stop-loss"]',
      )!;
      expect(errorIcon).not.toBeNull();
      errorIcon.dispatchEvent(new FocusEvent('focus'));
      await flushPromises();
      expect(document.body.textContent).toContain(
        'Risk sizing requires an initial stop',
      );
      errorIcon.dispatchEvent(new FocusEvent('blur'));
      expect(previewBacktest).toHaveBeenCalledTimes(previews);
      select('Stop-loss source').vm.$emit('update:value', 'distance');
      await advancePreview();
      expect(select('Stop-loss source').props('status')).toBeUndefined();
      expect(previewBacktest).toHaveBeenCalledTimes(previews + 1);
      select('Stop-loss source').vm.$emit('update:value', 'none');
      await flushPromises();
      expect(select('Stop-loss source').props('status')).toBe('error');
      select('Sizing mode').vm.$emit('update:value', 'units');
      await flushPromises();
      expect(select('Stop-loss source').props('status')).toBeUndefined();
    },
  );
});
