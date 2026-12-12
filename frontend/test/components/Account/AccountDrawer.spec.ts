import { mount, flushPromises, enableAutoUnmount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { createMemoryHistory, createRouter } from 'vue-router';
import { afterEach, expect, it, vi } from 'vitest';
import AccountDrawer from '@/components/Account/AccountDrawer.vue';
import BaseSelect from '@/components/Common/BaseSelect.vue';
import ExecutionLogPanel from '@/components/Backtest/execution-log/ExecutionLogPanel.vue';
import { useExecutionLogStore } from '@/stores/executionLogStore';
import { useTradeNavigationStore } from '@/stores/tradeNavigationStore';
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
async function drawer() {
  vi.stubGlobal('fetch', async () => new Response(null, { status: 503 }));
  const pinia = createPinia();
  setActivePinia(pinia);
  const router = createRouter({
    history: createMemoryHistory(),
    routes: ['/', '/backtests'].map((path) => ({
      path,
      component: { template: '<div/>' },
    })),
  });
  await router.push('/backtests');
  const wrapper = mount(AccountDrawer, {
    props: {
      modelValue: false,
      'onUpdate:modelValue': (value: boolean) => {
        void wrapper.setProps({ modelValue: value });
      },
    },
    slots: { default: ExecutionLogPanel },
    global: { plugins: [pinia, router] },
    attachTo: document.body,
  });
  return wrapper;
}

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
