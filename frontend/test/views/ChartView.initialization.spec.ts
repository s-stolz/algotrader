import { flushPromises, mount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { defineComponent, h, KeepAlive, ref } from 'vue';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { fetchAccounts } from '@/api/brokerClient';
import AccountPicker from '@/components/Account/AccountPicker.vue';
import { useCurrentMarketStore } from '@/stores/currentMarketStore';
import { useMarketsStore } from '@/stores/marketsStore';
import type { Market } from '@/types/contracts';
import type { ViewedAccount } from '@/types/brokerContracts';
import { fetchMarkets } from '@/api/marketClient';
import { useIndicatorsStore } from '@/stores/indicatorsStore';
import BaseAsyncState from '@/components/Common/BaseAsyncState.vue';
import ChartView from '@/views/ChartView.vue';
import { deferred } from '../executionLogFixtures';

vi.mock('@/api/brokerClient', () => ({ fetchAccounts: vi.fn() }));
vi.mock('@/api/marketClient', () => ({ fetchMarkets: vi.fn() }));
const stubs = { ChartArea: true, TheTopBar: true };
beforeEach(() => {
  setActivePinia(createPinia());
  localStorage.clear();
  vi.mocked(fetchMarkets).mockReset();
  vi.mocked(fetchMarkets).mockResolvedValue([]);
});
afterEach(() => vi.restoreAllMocks());

it('keeps loading feedback through initialization and defers hidden chart mounting', async () => {
  let finish!: () => void;
  vi.spyOn(useIndicatorsStore(), 'restorePersistedIndicators').mockReturnValue(
    new Promise((resolve) => {
      finish = resolve;
    }),
  );
  const chartMounted = vi.fn();
  const ChartAreaStub = defineComponent({
    setup() {
      chartMounted();
      return () => h('chart-area-stub');
    },
  });
  const visible = ref(true);
  const host = defineComponent({
    setup: () => () =>
      h(KeepAlive, null, {
        default: () => (visible.value ? h(ChartView) : null),
      }),
  });
  const wrapper = mount(host, {
    global: { stubs: { ...stubs, ChartArea: ChartAreaStub } },
  });
  await flushPromises();
  expect(
    wrapper.get('[aria-label="Loading Chart"]').attributes('aria-busy'),
  ).toBe('true');
  expect(wrapper.find('chart-area-stub').exists()).toBe(false);
  visible.value = false;
  await flushPromises();
  finish();
  await flushPromises();
  expect(chartMounted).not.toHaveBeenCalled();
  visible.value = true;
  await flushPromises();
  expect(wrapper.find('chart-area-stub').exists()).toBe(true);
  expect(wrapper.findComponent(BaseAsyncState).exists()).toBe(false);
  expect(fetchMarkets).toHaveBeenCalledOnce();
  expect(chartMounted).toHaveBeenCalledOnce();
  wrapper.unmount();
});

it.each(['markets', 'indicators'])(
  'shows a retryable error when %s initialization fails',
  async (owner) => {
    vi.spyOn(console, 'error').mockImplementation(() => {});
    if (owner === 'markets')
      vi.mocked(fetchMarkets).mockRejectedValueOnce(new Error('offline'));
    else
      vi.spyOn(useIndicatorsStore(), 'restorePersistedIndicators')
        .mockRejectedValueOnce(new Error('offline'))
        .mockResolvedValue();
    const wrapper = mount(ChartView, { global: { stubs } });
    await flushPromises();
    expect(wrapper.get('[role="alert"]').text()).toContain(
      'Couldn’t initialize Chart.',
    );
    expect(wrapper.find('chart-area-stub').exists()).toBe(false);
    await wrapper
      .get('[aria-label="Retry: Chart unavailable"]')
      .trigger('click');
    await flushPromises();
    expect(wrapper.find('[role="alert"]').exists()).toBe(false);
    expect(wrapper.find('chart-area-stub').exists()).toBe(true);
    wrapper.unmount();
  },
);

const demo: ViewedAccount = {
  account_id: '42',
  environment: 'demo',
  broker_name: 'Northbank',
  mode: 'hedged',
  ready: true,
  can_trade: true,
};
const custom: Market = {
  symbol_id: 2,
  symbol: 'BTCUSD',
  exchange: 'Northbank',
  source_type: 'custom',
  market_type: 'Crypto',
  min_move: 0.01,
  timezone: 'UTC',
};
const broker: Market = {
  ...custom,
  symbol_id: 1,
  source_type: 'broker',
  broker_provider: 'ctrader',
  broker_account_id: demo.account_id,
  broker_environment: demo.environment,
  broker_symbol_id: 7,
};

function startChart() {
  const directory = deferred<ViewedAccount[]>();
  const catalog = deferred<Market[]>();
  vi.mocked(fetchAccounts).mockReturnValueOnce(directory.promise);
  vi.mocked(fetchMarkets).mockReturnValueOnce(catalog.promise);
  const wrapper = mount(
    defineComponent({
      setup: () => () => [
        h(ChartView),
        h(AccountPicker, { account: null, stale: true, amount: String }),
      ],
    }),
    { global: { stubs } },
  );
  return { wrapper, directory, catalog };
}

it.each(['catalog', 'directory'])(
  'restores the saved broker chart when the %s loads first',
  async (first) => {
    useCurrentMarketStore().setMarket(broker);
    setActivePinia(createPinia());
    const current = useCurrentMarketStore();
    const { wrapper, directory, catalog } = startChart();
    const markets = [
      custom,
      { ...broker, symbol: 'EURUSD', symbol_id: 3 },
      broker,
    ];
    if (first === 'catalog') {
      catalog.resolve(markets);
      await flushPromises();
      expect(useMarketsStore().visible).toEqual([custom]);
      expect(current.symbol_id).toBeNull();
      directory.resolve([demo]);
    } else {
      directory.resolve([demo]);
      await flushPromises();
      catalog.resolve(markets);
    }
    await flushPromises();
    expect(current.symbol_id).toBe(broker.symbol_id);
    expect(current.source_type).toBe('broker');
    wrapper.unmount();
  },
);

it('keeps an explicit Custom Market choice made while accounts load', async () => {
  const current = useCurrentMarketStore();
  current.setMarket(broker);
  const { wrapper, directory, catalog } = startChart();
  catalog.resolve([custom, broker]);
  await flushPromises();
  current.setMarket(custom);
  directory.resolve([demo]);
  await flushPromises();
  expect(current.symbol_id).toBe(custom.symbol_id);
  expect(current.source_type).toBe('custom');
  wrapper.unmount();
});

it('retains the saved broker chart across a directory failure and reload', async () => {
  const current = useCurrentMarketStore();
  current.setMarket(broker);
  const { wrapper, directory, catalog } = startChart();
  directory.reject(new Error('offline'));
  catalog.resolve([custom, broker]);
  await flushPromises();
  expect(current.symbol_id).toBeNull();
  expect(useMarketsStore().visible).toEqual([custom]);
  wrapper.unmount();

  setActivePinia(createPinia());
  const retry = startChart();
  retry.directory.resolve([demo]);
  retry.catalog.resolve([
    custom,
    { ...broker, symbol: 'EURUSD', symbol_id: 3 },
    broker,
  ]);
  await flushPromises();
  expect(useCurrentMarketStore().symbol_id).toBe(broker.symbol_id);
  retry.wrapper.unmount();
});
