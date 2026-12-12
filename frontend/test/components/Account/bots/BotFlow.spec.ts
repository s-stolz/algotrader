import { mount, flushPromises, enableAutoUnmount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { it, expect, vi, afterEach } from 'vitest';
import type { WorkspaceMessage } from '@/types/workspaceContracts';
import { wsService } from '@/utils/websocketService';
import TheTopBar from '@/components/TopBar/TheTopBar.vue';
import BaseSelect from '@/components/Common/BaseSelect.vue';
import AccountDrawer from '@/components/Account/AccountDrawer.vue';
import { useCurrentMarketStore } from '@/stores/currentMarketStore';
import { useMarketsStore } from '@/stores/marketsStore';
import { useCurrentTimeframeStore } from '@/stores/currentTimeframeStore';

enableAutoUnmount(afterEach);
afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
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
async function setup(
  source_type: 'broker' | 'custom',
  required_inputs: string[] = [],
) {
  const records: unknown[] = [];
  const history: {
    execution_id: string;
    started_ms: number;
    ended_ms: number | null;
  }[] = [];
  vi.stubGlobal('fetch', async (path: string, init?: RequestInit) => {
    if (path.includes('/live/account'))
      return Response.json({
        accountId: '2048',
        cursor: '1-0',
        permission: 'Trading',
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
    if (path.endsWith('/start')) {
      history.unshift({
        ...JSON.parse(String(init?.body)),
        started_ms: Date.now(),
        ended_ms: null,
      });
      return Response.json(history[0]);
    }
    if (path.endsWith('/stop')) {
      expect(JSON.parse(String(init?.body)).execution_id).toBe(
        history[0].execution_id,
      );
      history[0].ended_ms = Date.now();
      return Response.json(history[0]);
    }
    if (init?.method === 'POST') {
      const { name, instrument_id, ...settings } = JSON.parse(
        String(init.body),
      );
      const bot = {
        required_inputs,
        name,
        instrument_id,
        history,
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

it('dismisses Start and preserves collapsed history on Stop', async () => {
  const send = vi.spyOn(wsService, 'send').mockResolvedValue(undefined);
  const on = vi.spyOn(wsService, 'on');
  const { drawer, records } = await setup('broker');
  await edit('Bot name', 'Morning');
  await press('Review');
  await press('Create Bot');
  const receive = on.mock.calls.find(
    ([event]) => event === 'workspace',
  )![1] as (message: WorkspaceMessage) => void;
  async function workspace(kind: 'ready' | 'gap') {
    const data = send.mock.calls
      .filter(([event]) => event === 'subscribeWorkspace')
      .at(-1)![1]!;
    receive({
      type: 'workspace',
      subscription: String(data.subscription),
      ...(kind === 'ready' ? { kind, cursor: '1-0' } : { kind }),
    });
    await flushPromises();
  }
  expect(
    drawer.findAll('button').find((b) => b.text() === 'Start Bot')!.element
      .disabled,
  ).toBe(true);
  await workspace('ready');
  async function start() {
    const button = drawer
      .findAll('button')
      .find((b) => b.text() === 'Start Bot');
    expect(button).toBeDefined();
    await button!.trigger('click');
    await flushPromises();
  }
  await start();
  expect(document.querySelector('.flow-facts')?.textContent).toContain(
    'Morning',
  );
  document
    .querySelector<HTMLButtonElement>('.base-step-modal .n-card-header__close')!
    .click();
  await flushPromises();
  expect(records[0]).toMatchObject({ history: [] });
  await start();
  await workspace('gap');
  await press('Confirm Start');
  expect(records[0]).toMatchObject({ history: [] });
  await workspace('ready');
  await press('Confirm Start');
  expect(drawer.text()).toContain('Running');
  await workspace('gap');
  await drawer
    .findAll('button')
    .find((b) => b.text() === 'Stop Bot')!
    .trigger('click');
  await flushPromises();
  expect(document.body.textContent).toContain(
    'Active strategy management ends.',
  );
  await press('Confirm Stop');
  expect(drawer.text()).toContain('Stopped');
  expect(document.querySelector<HTMLDetailsElement>('.run-history')?.open).toBe(
    false,
  );
  expect(document.body.textContent).toContain('Times in UTC');
});

it('requires a matching Broker Market and preserves its timeframe through Review', async () => {
  const { drawer, records } = await setup('broker', ['EURUSD']);
  const markets = useMarketsStore();
  const eur = {
    ...markets.all[0],
    symbol_id: 2,
    symbol: 'EURUSD',
    broker_symbol_id: 78,
  };
  markets.all.push(
    eur,
    { ...eur, symbol_id: 3, source_type: 'custom' },
    { ...eur, symbol_id: 4, broker_account_id: '20' },
  );
  await edit('Bot name', 'Basket');
  await press('Review');
  const create = () =>
    document.querySelector<HTMLButtonElement>(
      '.base-step-modal .n-button--primary-type',
    )!;
  expect(create().disabled).toBe(true);
  const field = (name: string) =>
    drawer
      .findAllComponents(BaseSelect)
      .find((c) => c.props('inputProps')?.['aria-label'] === name)!;
  const market = field('EURUSD Broker Market');
  expect(market.props('options')).toMatchObject([{ value: 2 }]);
  market.vm.$emit('update:value', 2);
  await flushPromises();
  field('EURUSD timeframe').vm.$emit('update:value', 'M10');
  await press('Back');
  await press('Review');
  expect(document.querySelector('.flow-facts')?.textContent).toContain(
    'EURUSD · M10',
  );
  await press('Create Bot');
  expect(records[0]).toMatchObject({
    configuration: {
      inputs: {
        EURUSD: { market_id: 2, instrument_id: '78', timeframe: 'M10' },
      },
    },
  });
});
