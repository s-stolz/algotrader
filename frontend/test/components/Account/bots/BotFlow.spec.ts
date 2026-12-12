import { mount, flushPromises, enableAutoUnmount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { it, expect, vi, afterEach } from 'vitest';
import TheTopBar from '@/components/TopBar/TheTopBar.vue';
import AccountDrawer from '@/components/Account/AccountDrawer.vue';
import { useCurrentMarketStore } from '@/stores/currentMarketStore';
import { useMarketsStore } from '@/stores/marketsStore';
import { useCurrentTimeframeStore } from '@/stores/currentTimeframeStore';

enableAutoUnmount(afterEach);
afterEach(() => {
  vi.unstubAllGlobals();
});
const account = {
  environment: 'demo',
  account_id: '2048',
  broker_name: 'Northbank',
  mode: 'HEDGED',
};
const strategy = {
  strategy_id: 'sma_crossover',
  strategy_version: 2,
  display_name: 'SMA crossover',
  provides: [],
  parameters: [
    { name: 'fast_window', type: 'int', default: 5 },
    { name: 'slow_window', type: 'int', default: 20 },
  ],
};
async function setup(source_type: 'broker' | 'custom') {
  const records: unknown[] = [];
  vi.stubGlobal('fetch', async (path: string, init?: RequestInit) => {
    if (path.endsWith('/account'))
      return Response.json({
        accountId: '2048',
        environment: 'demo',
        time: Date.now(),
        positions: [],
        orders: [],
        deals: [],
      });
    if (path.endsWith('/catalog'))
      return Response.json({ accounts: [account], strategies: [strategy] });
    if (path.endsWith('/instruments'))
      return Response.json([{ id: '42', symbol: 'BTCUSD' }]);
    if (init?.method === 'POST') {
      const { name, instrument_id, ...settings } = JSON.parse(
        String(init.body),
      );
      const bot = {
        name,
        instrument_id,
        id: records.length + 1,
        ...account,
        configuration: {
          ...settings,
          display_name: 'SMA crossover',
          symbol: 'BTCUSD',
        },
      };
      if (!path.endsWith('/preview')) records.push(bot);
      return Response.json(bot);
    }
    return Response.json(records);
  });
  const pinia = createPinia();
  setActivePinia(pinia);
  const market = {
    symbol_id: 1,
    source_type,
    broker_provider: 'ctrader' as const,
    broker_account_id: '2048',
    broker_environment: 'demo' as const,
    broker_symbol_id: 42,
    symbol: 'BTCUSD',
    exchange: 'FX',
    market_type: 'Forex',
    min_move: 0.01,
    timezone: 'UTC',
  };
  useMarketsStore().all = [market];
  useCurrentMarketStore().setMarket(market);
  useCurrentTimeframeStore().setCurrentTimeframe({ label: 'M5', value: 'M5' });
  const drawer = mount(AccountDrawer, {
    attachTo: document.body,
    props: {
      modelValue: false,
      'onUpdate:modelValue': (value: boolean) => {
        void drawer.setProps({ modelValue: value });
      },
    },
    global: { plugins: [pinia] },
  });
  const bar = mount(TheTopBar, {
    global: {
      plugins: [pinia],
      stubs: { TimeframeDropdown: true, TopBarModals: true },
    },
  });
  await flushPromises();
  const buttons = bar.findAll('button');
  const create =
    buttons[buttons.findIndex((b) => b.text() === 'Indicator') + 1];
  expect(create.text()).toBe('Create Bot');
  await create.trigger('click');
  await flushPromises();
  return { drawer, records };
}
async function press(text: string) {
  const button = Array.from(
    document.querySelectorAll<HTMLButtonElement>('.base-step-modal button'),
  ).find((b) => b.textContent?.trim() === text);
  expect(button, text).toBeDefined();
  button!.click();
  await flushPromises();
}
async function edit(label: string, value: string) {
  const input = document.querySelector<HTMLInputElement>(
    'input[aria-label="' + label + '"]',
  )!;
  input.value = value;
  input.dispatchEvent(new Event('input', { bubbles: true }));
  input.dispatchEvent(new Event('blur'));
  await flushPromises();
}
it('reviews the selected broker identity, preserves edits and copies independently', async () => {
  const { records, drawer } = await setup('broker');
  await edit('Bot name', 'Morning');
  await press('Continue');
  await edit('Fast SMA', '8');
  await press('Continue');
  await press('Back');
  expect(
    document.querySelector<HTMLInputElement>('input[aria-label="Fast SMA"]')!
      .value,
  ).toBe('8');
  await press('Review');
  expect(document.querySelector('.flow-facts')?.textContent).toContain(
    'BTCUSD',
  );
  expect(records).toHaveLength(0);
  await press('Create Bot');
  expect(records[0]).toMatchObject({
    name: 'Morning',
    instrument_id: '42',
    configuration: { timeframe: 'M5', parameters: { fast_window: 8 } },
  });
  expect(drawer.text()).toContain('Stopped');
  await drawer
    .findAll('button')
    .find((b) => b.text() === 'View configuration')!
    .trigger('click');
  await press('Copy configuration');
  await edit('Bot name', 'Evening');
  await press('Review');
  await press('Create Bot');
  expect(records).toMatchObject([
    { id: 1, name: 'Morning' },
    { id: 2, name: 'Evening' },
  ]);
});
it('does not prefill a Custom Market with an identical symbol', async () => {
  const { records } = await setup('custom');
  expect(document.querySelector('.bot-fields')?.textContent).toContain(
    'Choose on this account',
  );
  document
    .querySelector<HTMLButtonElement>('.base-step-modal .n-card-header__close')!
    .click();
  await flushPromises();
  expect(records).toHaveLength(0);
});

it('shows the saved Bot first and leaves row actions available on reopening', async () => {
  const { drawer } = await setup('broker');
  await edit('Bot name', 'First');
  await press('Review');
  await press('Create Bot');
  await drawer
    .findAll('button')
    .find((b) => b.text() === 'View configuration')!
    .trigger('click');
  await press('Copy configuration');
  await press('Review');
  await press('Create Bot');
  expect(drawer.get('tbody tr').text()).toContain('First copy');
  await drawer
    .findAll('button')
    .find((b) => b.text() === 'Rename')!
    .trigger('click');
  await drawer.setProps({ modelValue: false });
  await drawer.setProps({ modelValue: true });
  await flushPromises();
  expect(
    drawer
      .findAll('button')
      .find((b) => b.text() === 'Rename')!
      .attributes('disabled'),
  ).toBeUndefined();
});

it('preserves exact execution amounts through review, reopening and edits to a copy', async () => {
  const { drawer, records } = await setup('broker');
  const first = '0.123456789012345678';
  const second = '0.123456789012345679';
  const leverage = '1.000000000000000001';
  const maximum = '2.123456789012345678';
  await edit('Bot name', 'Precise');
  await press('Execution');
  await edit('Sizing amount', first);
  await edit('Leverage', leverage);
  await edit('Stop-loss distance', second);
  await edit('Take-profit distance', first);
  await edit('Maximum position quantity', maximum);
  await press('Review');
  const facts = () => document.querySelector('.flow-facts')?.textContent;
  for (const value of [first, second, leverage, maximum])
    expect(facts()).toContain(value);
  await press('Create Bot');
  const execution = {
    sizing: { value: first, leverage },
    stop_loss: { value: second },
    take_profit: { value: first },
    max_position_quantity: maximum,
  };
  expect(records[0]).toMatchObject({ configuration: { execution } });
  await drawer
    .findAll('button')
    .find((b) => b.text() === 'View configuration')!
    .trigger('click');
  await flushPromises();
  expect(facts()).toContain(first);
  await press('Copy configuration');
  await press('Execution');
  expect(
    document.querySelector<HTMLInputElement>(
      'input[aria-label="Sizing amount"]',
    )?.value,
  ).toBe(first);
  await edit('Sizing amount', second);
  await edit('Maximum position quantity', '2.123456789012345679');
  await press('Review');
  expect(facts()).toContain('2.123456789012345679');
  await press('Create Bot');
  expect(records).toMatchObject([
    { configuration: { execution } },
    {
      configuration: {
        execution: {
          ...execution,
          sizing: { value: second, leverage },
          max_position_quantity: '2.123456789012345679',
        },
      },
    },
  ]);
});

it('blocks review until the exact leverage reaches 1', async () => {
  await setup('broker');
  await edit('Bot name', 'Boundary');
  await press('Execution');
  for (const value of ['0.999999999999999999', '999999999999999999e-18']) {
    await edit('Leverage', value);
    await press('Review');
    expect(document.querySelector('[role="alert"]')?.textContent).toContain(
      'Leverage must be at least 1.',
    );
    expect(document.querySelector('.flow-facts')).toBeNull();
    await press('Back');
  }
  await edit('Leverage', '0.1e1');
  await press('Review');
  expect(document.querySelector('.flow-facts')?.textContent).toContain('0.1e1');
});
