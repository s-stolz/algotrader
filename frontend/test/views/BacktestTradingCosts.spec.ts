import { mount } from '@vue/test-utils';
import { describe, expect, it } from 'vitest';
import BacktestTradingCosts from '@/views/BacktestTradingCosts.vue';
import { initialDraft } from '@/views/creation/creationRequest';

const stubs = {
  BaseSelect: {
    props: ['value', 'options'],
    emits: ['update:value'],
    template: `
      <select :value="value" @change="$emit('update:value', $event.target.value)">
        <option v-for="option in options" :key="option.value" :value="option.value">
          {{ option.label }}
        </option>
      </select>`,
  },
  NInputNumber: { props: ['value'], template: '<input :value="value" />' },
};
describe('trading cost controls', () => {
  it('reveals the midpoint quote when spread is enabled', async () => {
    const execution = initialDraft().execution;
    const wrapper = mount(BacktestTradingCosts, {
      props: { execution, errors: {} },
      global: { stubs },
    });
    expect(wrapper.text()).toContain('Spread (price units)');
    expect(wrapper.find('[aria-label="Candle quote"]').exists()).toBe(false);
    execution.execution_mode = 'orders';
    execution.spread = 0.1;
    await wrapper.setProps({ execution: { ...execution } });
    expect(wrapper.text()).toContain('Spread (price units)');
    expect(execution.candle_quote).toBe('mid');
    expect(wrapper.get('[aria-label="Candle quote"]').element).toHaveProperty(
      'value',
      'mid',
    );
  });
  it('places saved quote settings before slippage', async () => {
    const execution = initialDraft().execution;
    Object.assign(execution, {
      execution_mode: 'orders',
      candle_quote: 'ask',
      spread: 0.0002,
    });
    const wrapper = mount(BacktestTradingCosts, {
      props: { execution, errors: {} },
      global: { stubs },
    });
    expect(wrapper.get('[aria-label="Candle quote"]').element).toHaveProperty(
      'value',
      'ask',
    );
    for (const [commission, expectedFields] of [
      [{ commission_bps: 0 }, []],
      [{ commission_bps: 2 }, ['commission_bps']],
      [
        {
          commission_bps: 0,
          round_turn_commission: { rate: 3.5, units_per_lot: 1 },
        },
        ['rate', 'units_per_lot'],
      ],
    ] as const) {
      await wrapper.setProps({ execution: { ...execution, ...commission } });
      const rows = wrapper.findAll('.settings-grid');
      const fields = rows.map((row) =>
        row
          .findAll('[data-setup-field]')
          .map((field) => field.attributes('data-setup-field')),
      );
      expect(fields).toEqual([
        expectedFields,
        ['spread', 'candle_quote', 'slippage_bps'],
      ]);
    }
    for (const [field, name] of [
      ['rate', 'round-turn fee'],
      ['units_per_lot', 'units per lot'],
    ]) {
      const control = wrapper.get(`[data-setup-field="${field}"]`);
      expect(control.attributes('title')).toBeUndefined();
      expect(control.find('label[title]').exists()).toBe(false);
      expect(control.find(`button[aria-label="About ${name}"]`).exists()).toBe(
        true,
      );
    }
    expect(
      wrapper.get('[data-setup-field="spread"] input').element,
    ).toHaveProperty('value', '0.0002');
  });
});
