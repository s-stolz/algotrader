import { flushPromises, enableAutoUnmount } from '@vue/test-utils';
import { afterEach, expect, it, vi } from 'vitest';
import { readFileSync } from 'node:fs';
import BaseSelect from '@/components/Common/BaseSelect.vue';
import { useExecutionLogStore } from '@/stores/executionLogStore';
import { useTradeNavigationStore } from '@/stores/tradeNavigationStore';
import { drawer, routes } from './accountDrawerFixture';
import { useMarketsStore } from '@/stores/marketsStore';
import { listBacktests, listBacktestMembers } from '@/api/backtesterClient';
import { backtestRun } from '../../api/backtesterClient.fixtures';
import { deferred, logPage } from '../../executionLogFixtures';

vi.mock('@/api/executionLogClient', () => ({
  fetchExecutionLog: async (id: string) => logPage(id, 1, 1),
}));
vi.mock('@/api/backtesterClient', () => ({
  listBacktests: vi.fn(),
  listBacktestMembers: vi.fn(),
  getBacktestRun: async (id: string) => backtestRun({ run_id: id }),
  fetchBacktestClosedTrades: async () => [],
  fetchBacktestFills: async () => [],
}));
enableAutoUnmount(afterEach);
afterEach(() => {
  vi.unstubAllGlobals();
  vi.resetAllMocks();
});

const first = backtestRun();
const second = backtestRun({ run_id: 'second', run_ordinal: 1 });
const groups = [
  { backtest_id: first.backtest_id, name: 'Alpha' },
  { backtest_id: 'other', name: 'Beta' },
] as Awaited<ReturnType<typeof listBacktests>>;
it.each([first, second])(
  'restores the log and chart jumps when opening $run_id after browsing another backtest',
  async (run) => {
    vi.mocked(listBacktests).mockResolvedValue(groups);
    vi.mocked(listBacktestMembers).mockImplementation(async (id) =>
      id === first.backtest_id ? [first, second] : [],
    );
    const wrapper = await drawer();
    useMarketsStore().all = [
      {
        symbol_id: 1,
        symbol: 'EURUSD',
        exchange: 'FX',
        market_type: 'forex',
        min_move: 0.0001,
        timezone: 'UTC',
      },
    ];
    const log = useExecutionLogStore();
    log.selectRun(first);
    await flushPromises();
    const group = wrapper.getComponent(BaseSelect);
    group.vm.$emit('update:value', 'other');
    await flushPromises();
    expect(wrapper.get('#execution-log-panel').isVisible()).toBe(false);
    log.selectRun(run);
    await flushPromises();
    expect(group.props('value')).toBe(first.backtest_id);
    const navigation = useTradeNavigationStore();
    for (const [endpoint, timestampMs] of [
      ['entry', 1700000000000],
      ['exit', 1700000060000],
    ] as const) {
      const button = wrapper.get('[aria-label="Go to ' + endpoint + '"]');
      expect(button.isVisible()).toBe(true);
      await button.trigger('click');
      await vi.waitFor(() =>
        expect(navigation.destination).toMatchObject({
          runId: run.run_id,
          timestampMs,
        }),
      );
    }
  },
);

async function toggleTrades(wrapper: Awaited<ReturnType<typeof drawer>>) {
  await wrapper
    .get('[data-section="Trades"] .n-menu-item-content')
    .trigger('click');
  await flushPromises();
}

it('offers newly completed runs when Trades reopens', async () => {
  const initial = deferred<typeof groups>();
  vi.mocked(listBacktests)
    .mockReturnValueOnce(initial.promise)
    .mockResolvedValue(groups);
  vi.mocked(listBacktestMembers)
    .mockResolvedValueOnce([backtestRun({ status: 'running' })])
    .mockResolvedValue([first]);
  const wrapper = await drawer();
  await toggleTrades(wrapper);
  const [group, run] = wrapper.findAllComponents(BaseSelect);
  expect(wrapper.text()).toContain('Loading backtests…');
  initial.resolve([]);
  await flushPromises();
  expect(wrapper.text()).toContain('No backtests available.');
  expect(group.props('disabled')).toBe(true);
  expect(group.props('options')).toEqual([]);
  await toggleTrades(wrapper);
  await toggleTrades(wrapper);
  expect(wrapper.text()).toContain('Choose a backtest to see its trades.');
  expect(group.props('disabled')).toBe(false);
  expect(group.props('options')).toContainEqual({
    label: 'Alpha',
    value: first.backtest_id,
  });
  group.vm.$emit('update:value', first.backtest_id);
  await flushPromises();
  expect(run.props('disabled')).toBe(true);
  await toggleTrades(wrapper);
  await toggleTrades(wrapper);
  expect(run.props('options')).toContainEqual({
    label: 'Run #1 · EURUSD',
    value: first.run_id,
  });
  run.vm.$emit('update:value', first.run_id);
  await flushPromises();
  expect(wrapper.get('#execution-log-panel').isVisible()).toBe(true);
});

it('distinguishes load failures from empty results during backtest and run retries', async () => {
  vi.mocked(listBacktests)
    .mockRejectedValueOnce(new Error())
    .mockResolvedValue(groups);
  vi.mocked(listBacktestMembers)
    .mockRejectedValueOnce(new Error())
    .mockResolvedValue([]);
  const wrapper = await drawer();
  await toggleTrades(wrapper);
  expect(wrapper.text()).toContain('Couldn’t load backtests.');
  expect(wrapper.text()).not.toContain('Choose a backtest to see its trades.');
  await wrapper.get('.notice button').trigger('click');
  await flushPromises();
  expect(wrapper.text()).toContain('Choose a backtest to see its trades.');
  wrapper.getComponent(BaseSelect).vm.$emit('update:value', first.backtest_id);
  await flushPromises();
  expect(wrapper.text()).toContain('Couldn’t load runs.');
  expect(wrapper.text()).not.toContain('No completed execution log available.');
  await wrapper.get('.notice button').trigger('click');
  await flushPromises();
  expect(wrapper.text()).not.toContain('Couldn’t load');
  expect(wrapper.text()).toContain('No completed execution log available.');
});

it('groups account totals without rounding away broker precision', async () => {
  const wrapper = await drawer(async () =>
    Response.json({
      broker: 'Example',
      environment: 'demo',
      accountId: '42',
      balance: '10000',
      equity: '10078.00001',
      unrealized: '78.00001',
      currency: 'USD',
      time: Date.UTC(2026, 11, 12, 9, 42, 18),
      positions: [],
      orders: [],
      deals: [],
    }),
  );
  await flushPromises();
  expect(wrapper.get('.account-trigger strong').text()).toBe('$10,078.00001');
  await wrapper.setProps({ modelValue: true });
  const totals = wrapper.get('.account-totals').text();
  expect(totals).toContain('10,000');
  expect(totals).toContain('USD · Stale 09:42:18 UTC');
});

it('reviews one external row, cancels locally and keeps an uncertain close locked', async () => {
  const { wsService } = await import('@/utils/websocketService');
  let socket!: Socket;
  let subscription = '';
  class Socket {
    static OPEN = 1;
    readyState = 1;
    onopen!: () => void;
    onmessage!: (event: { data: string }) => void;
    constructor() {
      socket = this;
    }
    send(raw: string) {
      const msg = JSON.parse(raw);
      subscription = msg.subscription;
      if (msg.type === 'subscribeWorkspace')
        this.onmessage({
          data: JSON.stringify({ ...msg, type: 'workspace', kind: 'ready' }),
        });
    }
    close() {}
  }
  vi.stubGlobal('WebSocket', Socket);
  wsService.connect('ws://example.test');
  socket.onopen();
  const wrapper = await drawer();
  const markets = useMarketsStore();
  markets.selectAccount({ ...routes[0], environment: 'demo' });
  const row = {
    id: '9007199254740993',
    symbol: 'BTCUSD',
    side: 'BUY',
    quantity: '2.50',
    instrumentId: '7',
    price: '90000',
    stopLoss: '89995.00001',
    time: 1750000000123,
  };
  const state = {
    accountId: '42',
    broker: 'Northbank',
    environment: 'demo',
    mode: 'HEDGED',
    cursor: '1-0',
    time: Date.now(),
    permission: 'Trading',
    positions: [row],
    orders: [{ ...row, id: '5' }],
    deals: [],
  };
  const delayed = deferred<Response>();
  const requests: Record<string, string>[] = [];
  const fetch = vi.fn(async (url: string, options: RequestInit) => {
    if (url === '/api/broker/connections')
      return Response.json([{ ...routes[0], account_id: state.accountId }]);
    if (url.startsWith('/api/live/account')) return Response.json(state);
    if (url === '/api/live/bots/demo/42')
      return Response.json([
        {
          name: 'Opening',
          history: [
            {
              ended_ms: null,
              trades: [
                {
                  order_id: '5',
                  resting: { action: 'submit', kind: 'LIMIT' },
                  status: 'partial',
                  fills: [],
                },
              ],
            },
          ],
        },
      ]);
    const intent = JSON.parse(String(options.body));
    requests.push(intent);
    if (intent.action === 'cancel') return delayed.promise;
    return Response.json({ ...intent, status: 'unknown' });
  });
  vi.stubGlobal('fetch', fetch);
  await flushPromises();
  await wrapper.get('[aria-label="Refresh account"]').trigger('click');
  await wrapper.setProps({ modelValue: true });
  await flushPromises();
  const close = wrapper.get('[aria-label="Close 9007199254740993"]');
  function expectPinnedAction(button: Element) {
    const styles = document.createElement('style');
    styles.textContent = readFileSync(
      'src/components/Account/drawer.css',
      'utf8',
    );
    document.head.append(styles);
    try {
      const table = button.closest('table')!;
      expect(getComputedStyle(table).overflow).toBe('visible');
      expect(getComputedStyle(table.parentElement!).overflowX).toBe('auto');
      const cell = getComputedStyle(button.closest('td')!);
      expect(cell.position).toBe('sticky');
      expect(cell.right).toBe('0px');
    } finally {
      styles.remove();
    }
  }
  expectPinnedAction(close.element);
  expect(wrapper.text()).toContain('89995.00001');
  expect(wrapper.text()).toContain('Take-profit');
  await close.trigger('click');
  await flushPromises();
  const dialog = () => document.querySelector('.command-dialog')!;
  expect(dialog().textContent).toContain('Northbank · 42 · demo');
  expect(dialog().textContent).toContain('BTCUSD');
  expect(dialog().textContent).toContain('BUY');
  const click = async (label: string) => {
    Array.from(dialog().querySelectorAll('button'))
      .find((b) => b.textContent === label)!
      .click();
    await flushPromises();
  };
  await click('Back');
  expect(requests).toEqual([]);
  await close.trigger('click');
  await flushPromises();
  const input = dialog().querySelector('input')!;
  input.value = '1.25';
  input.dispatchEvent(new Event('input', { bubbles: true }));
  await flushPromises();
  await click('Confirm close');
  expect(requests).toEqual([
    {
      commandId: expect.any(String),
      action: 'close',
      targetId: row.id,
      instrumentId: '7',
      accountId: '42',
      environment: 'demo',
      remaining: '2.50',
      quantity: '1.25',
      side: 'BUY',
    },
  ]);
  expect(wrapper.text()).toContain('Outcome unknown');
  expect(close.attributes('disabled')).toBeDefined();
  await wrapper
    .get('[data-section="Pending orders"] .n-menu-item-content')
    .trigger('click');
  await flushPromises();
  expect(wrapper.text()).toContain('Opening · Run 1');
  expect(wrapper.text()).toContain('Buy limit');
  expect(wrapper.text()).toContain('partially filled');
  const cancel = wrapper.get('[aria-label="Cancel 5"]');
  expectPinnedAction(cancel.element);
  await cancel.trigger('click');
  await flushPromises();
  expect(dialog().textContent).toContain('O-5 · Buy limit');
  await click('Confirm cancellation');
  expect(requests[1]).toMatchObject({
    action: 'cancel',
    targetId: '5',
    quantity: null,
    accountId: '42',
  });
  expect(wrapper.text()).toContain('Pending');
  socket.onmessage({
    data: JSON.stringify({
      type: 'workspace',
      kind: 'action',
      subscription,
      previous: '1-0',
      cursor: '2-0',
      commandId: requests[1].commandId,
      targetId: '5',
      action: 'cancel',
      status: 'rejected',
      reason: 'Order already filled',
    }),
  });
  await flushPromises();
  expect(wrapper.text()).toContain('Rejected · Order already filled');
  state.accountId = '43';
  markets.selectAccount({
    ...routes[0],
    account_id: '43',
    environment: 'demo',
  });
  await flushPromises();
  delayed.resolve(Response.json({ ...requests[1], status: 'unknown' }));
  await flushPromises();
  expect(wrapper.text()).not.toContain('Order already filled');
  expect(
    wrapper.get('[aria-label="Cancel 5"]').attributes('disabled'),
  ).toBeUndefined();
  await wrapper
    .get('[data-section="Positions"] .n-menu-item-content')
    .trigger('click');
  await wrapper.get('[aria-label="Close 9007199254740993"]').trigger('click');
  await flushPromises();
  await click('Confirm close');
  expect(requests[2]).toMatchObject({
    accountId: '43',
    quantity: '2.50',
    action: 'close',
  });
  wsService.close();
});
