import { flushPromises, mount } from '@vue/test-utils';
import { expect, it, onTestFinished, vi } from 'vitest';
import AccountDrawer from '@/components/Account/AccountDrawer.vue';
import { useMarketsStore } from '@/stores/marketsStore';
import {
  mountWorkspace,
  pinia,
  run,
  seedBacktest,
  setupWorkspaceTests,
} from './backtestWorkspaceFixtures';

setupWorkspaceTests();

async function sweep() {
  const members = ['first', 'second'].map((id, index) => {
    const member = run(id, { request_schema_version: 3 });
    member.request.instrument = {
      symbol_id: 1,
      settlement_currency: 'USD',
      contract_multiplier: 1,
      minimum_quantity: 1,
      quantity_step: 1,
      min_move: 0.00001,
    };
    member.request.strategy = {
      strategy_id: 'sma_crossover',
      strategy_version: 2,
      parameters: { fast_window: index ? 8 : 5, slow_window: 21 },
    };
    Object.assign(member.request.execution, {
      sizing: { mode: 'units', value: 1.75, leverage: 3 },
      stop_loss: { mode: 'distance', value: 0.012 },
      take_profit: { mode: 'ticks', value: 70 },
      allowed_directions: 'short_only',
      max_entries_per_day: 2,
      max_position_quantity: 4.5,
      daily_schedule: {
        entry_start_minute_utc: 480,
        last_entry_minute_utc: 780,
        exit_minute_utc: 900,
      },
    });
    return member;
  });
  seedBacktest(members).name = 'London';
  Object.assign(useMarketsStore().all[0], {
    source_type: 'broker',
    broker_provider: 'ctrader',
    broker_environment: 'demo',
    broker_account_id: '88',
    broker_symbol_id: 42,
  });
  const accounts = ['77', '88'].map((account_id) => ({
    account_id,
    environment: 'demo',
    broker_name: 'Northbank',
    mode: 'HEDGED',
  }));
  const records: unknown[] = [];
  vi.stubGlobal('fetch', async (path: string, init?: RequestInit) => {
    if (path.split('?')[0].endsWith('/account'))
      return Response.json({
        accountId: '77',
        environment: 'demo',
        time: Date.now(),
        positions: [],
        orders: [],
        deals: [],
      });
    if (path.endsWith('/catalog'))
      return Response.json({
        accounts,
        strategies: [
          {
            strategy_id: 'sma_crossover',
            strategy_version: 2,
            display_name: 'SMA crossover',
            parameters: [
              { name: 'fast_window', type: 'int', default: 5 },
              { name: 'slow_window', type: 'int', default: 20 },
            ],
          },
        ],
      });
    if (path.endsWith('/instruments'))
      return Response.json([{ id: '42', symbol: 'EURUSD' }]);
    if (init?.method === 'POST') {
      const { name, instrument_id, ...settings } = JSON.parse(
        String(init.body),
      );
      const bot = {
        id: 1,
        name,
        instrument_id,
        configuration: {
          ...settings,
          additional_inputs: ['GBPUSD', 'USDJPY'],
          symbol: 'EURUSD',
          display_name: 'SMA crossover',
        },
      };
      if (!path.endsWith('/preview')) records.push({ path, bot });
      return Response.json(bot);
    }
    return Response.json(
      records.map((record) => (record as { bot: unknown }).bot),
    );
  });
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
  onTestFinished(() => drawer.unmount());
  const workspace = mountWorkspace(true);
  await flushPromises();
  await workspace
    .get('[data-testid="workspace-backtest-first"]')
    .trigger('click');
  await flushPromises();
  async function open(row: number) {
    const button = workspace.get(
      '[aria-label="Create Bot from Run #' + row + '"]',
    );
    expect(button.attributes('title')).toBe('Create Bot');
    await button.trigger('click');
    await flushPromises();
  }
  return { members, open, records, drawer };
}
async function press(name: string) {
  const button = Array.from(
    document.querySelectorAll<HTMLButtonElement>('.base-step-modal button'),
  ).find((b) => b.textContent?.trim() === name);
  expect(button, name).toBeDefined();
  button!.click();
  await flushPromises();
}
it('reviews the second sweep member and saves it stopped on its broker account', async () => {
  const { members, open, records, drawer } = await sweep();
  const before = structuredClone(members);
  await open(2);
  expect(document.querySelector('.bot-source')?.textContent).toContain(
    'London · Run #2 · EURUSD',
  );
  await press('Review');
  const review = document.querySelector('.flow-facts')?.textContent;
  for (const fact of [
    'London · Run #2',
    'Northbank · 88 · demo',
    'EURUSD',
    'M15',
    'Additional inputsGBPUSD, USDJPY',
    'SMA crossover · v2',
    'Fast SMA8',
    'Slow SMA21',
    'Fixed quantity · 1.75',
    'Leverage3',
    'Price distance · 0.012',
    'Tick distance · 70',
    'Short only',
    'Daily entry limit2',
    'Maximum position quantity4.5',
    '08:00',
    '13:00',
    '15:00',
  ])
    expect(review).toContain(fact);
  await press('Create Bot');
  expect(records).toMatchObject([
    {
      path: '/api/live/bots/demo/88',
      bot: {
        instrument_id: '42',
        configuration: { parameters: { fast_window: 8, slow_window: 21 } },
      },
    },
  ]);
  expect(drawer.text()).toContain('Stopped');
  expect(members).toEqual(before);
});

it('discards parameter edits when switching Runs and reopening', async () => {
  const { members, open, records } = await sweep();
  const before = structuredClone(members);
  for (const row of [2, 1, 2]) {
    await open(row);
    await press('Parameters');
    const input = document.querySelector<HTMLInputElement>(
      'input[aria-label="Fast SMA"]',
    )!;
    expect(input.value).toBe(row === 2 ? '8' : '5');
    input.value = '12';
    input.dispatchEvent(new Event('input', { bubbles: true }));
    input.dispatchEvent(new Event('blur'));
    await press('Review');
    expect(document.querySelector('.flow-facts')?.textContent).toContain(
      'Fast SMA12',
    );
    document
      .querySelector<HTMLButtonElement>(
        '.base-step-modal .n-card-header__close',
      )!
      .click();
    await flushPromises();
  }
  expect(members).toEqual(before);
  expect(records).toHaveLength(0);
});

it.each([
  'custom',
  'different market',
  'missing instrument',
  'unknown account',
])(
  'requires a broker choice for %s despite identical symbols',
  async (reason) => {
    const { open, members, records } = await sweep();
    const market = useMarketsStore().all[0];
    if (reason === 'custom') market.source_type = 'custom';
    if (reason === 'different market') market.symbol_id = 3;
    if (reason === 'missing instrument') delete members[1].request.instrument;
    if (reason === 'unknown account') market.broker_account_id = '99';
    await open(2);
    expect(document.querySelector('.bot-fields')?.textContent).toContain(
      'Choose on this account',
    );
    await press('Review');
    expect(
      document.querySelector('.bot-setup [role="alert"]')?.textContent,
    ).toContain('broker instrument');
    expect(records).toHaveLength(0);
  },
);

it('requires explicit selection when an archived version is unavailable', async () => {
  const { open, members, records } = await sweep();
  members[1].request.strategy.strategy_version = 1;
  await open(2);
  expect(document.querySelector('.bot-fields')?.textContent).toContain(
    'Choose strategy',
  );
  await press('Parameters');
  expect(document.querySelector('input[aria-label="Fast SMA"]')).toBeNull();
  await press('Review');
  expect(
    document.querySelector('.bot-setup [role="alert"]')?.textContent,
  ).toContain('installed strategy version');
  expect(records).toHaveLength(0);
});
