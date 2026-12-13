import { flushPromises } from '@vue/test-utils';
import { it, expect, vi } from 'vitest';
import type { WorkspaceMessage } from '@/types/workspaceContracts';
import { reloadPrivateStrategies } from '@/api/backtesterClient';
import { wsService } from '@/utils/websocketService';
import BaseSelect from '@/components/Common/BaseSelect.vue';
import { useMarketsStore } from '@/stores/marketsStore';
import { edit, press, setup, strategy } from './botFlowFixture';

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

const scenarios = [
  'cancel',
  'retain',
  'netted',
  'live',
  'demo mixed orders',
  'live mixed orders',
];
it.each(scenarios)('Start and Stop with %s', async (scenario) => {
  const retain = scenario === 'retain';
  const environment = scenario.startsWith('live') ? 'live' : 'demo';
  const mixed = scenario.endsWith('mixed orders');
  const send = vi.spyOn(wsService, 'send').mockResolvedValue(undefined);
  const on = vi.spyOn(wsService, 'on');
  let finishList!: () => void;
  const pendingList = new Promise<void>((resolve) => {
    finishList = resolve;
  });
  const { drawer, records, account, orders } = await setup(
    'broker',
    [],
    true,
    pendingList,
    undefined,
    environment,
    mixed ? 'orders' : 'targets',
  );
  if (scenario === 'netted') Object.assign(account, { netted_verified: true });
  await edit('Bot name', 'Morning');
  await press('Parameters');
  await edit('Fast SMA', '8');
  await edit('Slow SMA', '21');
  await press('Execution');
  const select = (label: string) =>
    drawer
      .findAllComponents(BaseSelect)
      .find((item) => item.attributes('aria-label') === label)!;
  select('Sizing mode').vm.$emit('update:value', 'units');
  select('Stop-loss source').vm.$emit('update:value', 'none');
  select('Take-profit source').vm.$emit('update:value', 'none');
  await flushPromises();
  await press('Review');
  await press('Create Bot');
  expect(records[0]).toMatchObject({
    configuration: {
      parameters: { fast_window: 8, slow_window: 21 },
      execution: {
        sizing: { mode: 'units', leverage: '1' },
        stop_loss: { mode: 'none' },
        take_profit: { mode: 'none' },
      },
    },
  });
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
  const notice = mixed
    ? `May place ${environment} market, limit or stop orders on this hedged account.`
    : `Places ${environment} market orders on this hedged account.`;
  expect(document.querySelector('.base-step-modal')?.textContent).toContain(
    notice,
  );
  finishList();
  await flushPromises();
  expect(document.querySelector('.base-step-modal')?.textContent).toContain(
    notice,
  );
  await workspace('gap');
  account.mode = 'netted';
  orders.push({ instrumentId: '23' });
  await workspace('ready');
  if (scenario === 'netted') {
    expect(document.body.textContent).toContain('on this netted account');
  } else {
    expect(
      drawer.findAll('button').find((b) => b.text() === 'Start Bot')!.element
        .disabled,
    ).toBe(true);
    expect(
      drawer.find('[aria-label*="Netted orders are unavailable"]').exists(),
    ).toBe(true);
    expect(document.body.textContent).toContain(
      'Netted orders are unavailable',
    );
    expect(
      Array.from(
        document.querySelectorAll<HTMLButtonElement>('.base-step-modal button'),
      ).find((b) => b.textContent?.trim() === 'Confirm Start')!.disabled,
    ).toBe(true);
    await press('Confirm Start');
    expect(records[0]).toMatchObject({ history: [] });
  }
  orders.push({ instrumentId: '42' });
  await workspace('gap');
  await workspace('ready');
  expect(document.body.textContent).toContain(
    'BTCUSD must be flat with no pending orders.',
  );
  orders.pop();
  if (scenario !== 'netted') account.mode = 'hedged';
  await workspace('gap');
  await press('Confirm Start');
  expect(records[0]).toMatchObject({ history: [] });
  await workspace('ready');
  await press('Confirm Start');
  expect(records[0]).toMatchObject({
    history: [{ [environment + '_orders']: true }],
  });
  expect(drawer.text()).toContain('Running');
  const current = records[0] as { history: object[] };
  Object.assign(current, {
    unplaced_exit: 'SELL at 105 was not placed. Limit price unverified.',
    open_positions: [{ id: '35', side: 'BUY', quantity: '0.03' }],
  });
  Object.assign(current.history[0], {
    trades: [
      {
        command_id: 'pending',
        oco_group: 'range',
        order_id: '117',
        resting: { action: 'submit', kind: 'LIMIT' },
        side: 'BUY',
        status: 'partial',
        quantity: '0.05',
        remaining: '0.02',
        fills: [],
      },
      {
        command_id: 'entry',
        equity: '123.4567890123456789',
        currency: 'EUR',
        valuation_ms: 1499000,
        side: 'BUY',
        status: 'filled',
        quantity: '0.03',
        fills: [
          {
            deal_id: '55',
            position_id: '35',
            quantity: '0.03',
            price: '90001.23',
            time: 1500000,
          },
        ],
      },
    ],
  });
  await workspace('gap');
  const warning = drawer.get('[aria-label^="Exit not placed."]');
  expect(warning.attributes('aria-label')).toContain('SELL at 105');
  expect(drawer.text()).toContain('Running');
  await warning.trigger('focus');
  await flushPromises();
  expect(document.body.textContent).toContain('Limit price unverified');
  await warning.trigger('blur');
  await drawer
    .findAll('button')
    .find((b) => b.text() === 'Stop Bot')!
    .trigger('click');
  await flushPromises();
  expect(document.body.textContent).toContain(
    '1 managed position stays open. Any existing broker protections remain unchanged.',
  );
  expect(document.body.textContent).toContain(
    'Active strategy management ends.',
  );
  expect(document.body.textContent).toContain('35 · BUY 0.03 BTCUSD');
  expect(document.body.textContent).toContain('117 · BUY 0.02');
  const box = document.querySelector<HTMLElement>(
    '.base-step-modal [role="checkbox"]',
  )!;
  expect(box.getAttribute('aria-checked')).toBe('true');
  if (retain) {
    box.click();
    await flushPromises();
    expect(document.body.textContent).toContain(
      'Retained entries can fill after Stop',
    );
    expect(document.body.textContent).toContain(
      'A fill still triggers a request to cancel linked orders',
    );
  }
  await press('Confirm Stop');
  expect(current.history[0]).toMatchObject({ retain_entries: retain });
  expect(document.body.textContent).toContain(
    retain ? 'Pending entries retained' : 'Cancel 117 · unresolved',
  );
  expect(drawer.text()).toContain('Stopped');
  expect(document.querySelector<HTMLDetailsElement>('.run-history')?.open).toBe(
    false,
  );
  expect(document.body.textContent).toContain('Times in UTC');
  expect(document.body.textContent).toContain(
    'Equity 123.4567890123456789 EUR',
  );
  expect(document.querySelector('.run-history')?.textContent).toContain(
    '0.03 @ 90001.23',
  );
});

it('blocks superseded Starts and requires an explicit selection on copy', async () => {
  const { drawer, records } = await setup('broker');
  await edit('Bot name', 'Morning');
  await press('Parameters');
  await edit('Fast SMA', '8');
  await press('Review');
  await press('Create Bot');
  await reloadPrivateStrategies();
  await flushPromises();
  await drawer
    .findAll('button')
    .find((b) => b.text() === 'View configuration')!
    .trigger('click');
  await flushPromises();
  expect(document.querySelector('.flow-hint')?.textContent).toContain(
    'Revision unavailable.',
  );
  expect(document.querySelector('.flow-facts')?.textContent).toContain(
    'Fast SMA8',
  );
  await press('Copy configuration');
  expect(document.querySelector('.bot-fields')?.textContent).toContain(
    'Choose strategy',
  );
  expect(document.querySelector('.bot-fields')?.textContent).toContain(
    'SMA crossover · v2 is unavailable.',
  );
  const select = drawer
    .findAllComponents({ name: 'BaseSelect' })
    .find((s) => s.props('inputProps')?.['aria-label'] === 'Strategy');
  select!.vm.$emit('update:value', strategy.strategy_id);
  await press('Parameters');
  expect(
    document.querySelector<HTMLInputElement>('input[aria-label="Fast SMA"]')!
      .value,
  ).toBe('5');
  await press('Review');
  expect(document.querySelector('.flow-facts')?.textContent).toContain('v3');
  await press('Create Bot');
  expect(records).toMatchObject([
    {
      id: 1,
      configuration: { strategy_version: 2, parameters: { fast_window: 8 } },
    },
    {
      id: 2,
      history: [],
      configuration: { strategy_version: 3, parameters: { fast_window: 5 } },
    },
  ]);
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

it('explains unavailable native tiers in Review and blocks Start', async () => {
  const reason = 'Native take-profit tiers are unavailable.';
  const { drawer } = await setup('broker', [], true, undefined, reason);
  await edit('Bot name', 'Tiers');
  await press('Review');
  expect(document.querySelector('.flow-facts')?.textContent).toContain(reason);
  expect(document.body.textContent).not.toContain('Start this Bot separately');
  await press('Create Bot');
  expect(drawer.find('[aria-label*="Native take-profit tiers"]').exists()).toBe(
    true,
  );
  expect(
    drawer.findAll('button').find((b) => b.text() === 'Start Bot')!.element
      .disabled,
  ).toBe(true);
});
