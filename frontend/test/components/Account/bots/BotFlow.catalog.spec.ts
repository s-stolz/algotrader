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
