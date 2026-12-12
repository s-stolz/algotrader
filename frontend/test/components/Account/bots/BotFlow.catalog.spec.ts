import { flushPromises } from '@vue/test-utils';
import { it, expect } from 'vitest';
import BaseSelect from '@/components/Common/BaseSelect.vue';
import { edit, press, setup, strategy } from './botFlowFixture';

it.each(['replacement', 'deletion'])(
  'requires an explicit revision after %s during Review',
  async (change) => {
    const { drawer, records, strategies, delayPreview } = await setup('broker');
    await edit('Bot name', 'Morning');
    await press('Parameters');
    await edit('Fast SMA', '8');
    window.dispatchEvent(new Event('strategies-reloaded'));
    await flushPromises();
    expect(
      document.querySelector<HTMLInputElement>('input[aria-label="Fast SMA"]')
        ?.value,
    ).toBe('8');

    const finish = change === 'deletion' ? delayPreview() : undefined;
    await press('Review');
    if (finish) {
      expect(document.body.textContent).toContain('Checking configuration');
      strategies.pop();
    } else {
      expect(document.querySelector('.flow-facts')?.textContent).toContain(
        'v2',
      );
      strategies[0].strategy_version = 3;
    }
    window.dispatchEvent(new Event('strategies-reloaded'));
    await flushPromises();
    finish?.();
    await flushPromises();
    expect(document.querySelector('.bot-fields')?.textContent).toContain(
      'SMA crossover · v2 is unavailable.',
    );
    await press('Review');
    expect(document.querySelector('.flow-facts')).toBeNull();
    await press('Create Bot');
    expect(records).toHaveLength(0);
    await press('Setup');
    if (finish) {
      strategies.push({ ...strategy, strategy_version: 3 });
      window.dispatchEvent(new Event('strategies-reloaded'));
      await flushPromises();
    }
    const select = drawer
      .findAllComponents(BaseSelect)
      .find((s) => s.props('inputProps')?.['aria-label'] === 'Strategy')!;
    expect(select.props('value')).toBeNull();
    select.vm.$emit('update:value', strategy.strategy_id);
    await press('Review');
    await press('Create Bot');
    expect(records).toMatchObject([
      {
        name: 'Morning',
        configuration: { strategy_version: 3, parameters: { fast_window: 5 } },
      },
    ]);
  },
);

it('clears a missing Setup selection even when another strategy shares its version', async () => {
  const { strategies } = await setup('broker');
  strategies[0].strategy_id = 'another_strategy';
  window.dispatchEvent(new Event('strategies-reloaded'));
  await flushPromises();
  const fields = document.querySelector('.bot-fields')?.textContent;
  expect(fields).toContain('Choose strategy');
  expect(fields).toContain('SMA crossover · v2 is unavailable.');
});

it('starts RSI with both strategy exits and hides only inactive parameters', async () => {
  const { drawer, strategies } = await setup('broker');
  const rsi = {
    strategy_id: 'rsi_momentum',
    strategy_version: 1,
    display_name: 'RSI Momentum with ATR Exits',
    provides: ['stop_loss', 'take_profit'],
    parameters: [
      { name: 'atr_stop_multiple', type: 'float', default: 1.5 },
      {
        name: 'target_multiple',
        type: 'float',
        default: 2,
        purpose: 'take_profit',
      },
    ],
  };
  strategies.push(Object.assign({ ...strategy }, rsi));
  window.dispatchEvent(new Event('strategies-reloaded'));
  await flushPromises();
  await edit('Bot name', 'Momentum');
  drawer
    .findAllComponents(BaseSelect)
    .find((s) => s.props('inputProps')?.['aria-label'] === 'Strategy')!
    .vm.$emit('update:value', rsi.strategy_id);
  await press('Parameters');
  expect(document.body.textContent).toContain('target_multiple');
  await press('Execution');
  const select = (label: string) =>
    drawer
      .findAllComponents(BaseSelect)
      .find((s) => s.attributes('aria-label') === label)!;
  select('Stop-loss source').vm.$emit('update:value', 'ticks');
  await press('Parameters');
  expect(document.body.textContent).toContain('atr_stop_multiple');
  await press('Execution');
  select('Take-profit source').vm.$emit('update:value', 'none');
  await press('Parameters');
  expect(document.body.textContent).not.toContain('target_multiple');
  expect(document.body.textContent).not.toContain('atr_stop_multiple');
});
