import { flushPromises, enableAutoUnmount } from '@vue/test-utils';
import { afterEach, expect, it, vi } from 'vitest';
import BaseSelect from '@/components/Common/BaseSelect.vue';
import { useCurrentMarketStore } from '@/stores/currentMarketStore';
import { useMarketsStore } from '@/stores/marketsStore';
import { listBacktests } from '@/api/backtesterClient';
import { deferred } from '../../executionLogFixtures';
import { drawer, routes } from './accountDrawerFixture';

vi.mock('@/api/backtesterClient', () => ({ listBacktests: vi.fn() }));
enableAutoUnmount(afterEach);
afterEach(() => {
  vi.unstubAllGlobals();
  vi.resetAllMocks();
});

it('keeps equal symbols and late balances isolated across rapid switches', async () => {
  const delayed = deferred<Response>();
  let count = 0;
  const wrapper = await drawer(async (input) => {
    const url = new URL(String(input), 'http://test');
    if (url.pathname === '/api/broker/connections')
      return Response.json(routes);
    if (url.searchParams.get('account_id') === '23') {
      if (++count === 1) return delayed.promise;
      return new Response(null, { status: 403 });
    }
    return Response.json({
      accountId: '42',
      broker: 'Northbank',
      environment: 'demo',
      equity: '120',
      currency: 'USD',
      mode: 'HEDGED',
      time: Date.now(),
      positions: [],
      orders: [],
      deals: [],
    });
  });
  await flushPromises();
  const markets = useMarketsStore();
  const current = useCurrentMarketStore();
  markets.all = routes.map((item, index) => ({
    symbol: 'BTCUSD',
    exchange: 'Northbank',
    symbol_id: index + 1,
    source_type: 'broker',
    broker_account_id: item.account_id,
    broker_environment: index ? 'live' : 'demo',
    broker_symbol_id: 7,
    broker_provider: 'ctrader',
    min_move: 0.01,
    timezone: 'UTC',
    market_type: 'Crypto',
  }));
  current.setMarket(markets.all[0]);
  const trigger = wrapper.get('button.viewed-trigger');
  expect(trigger.attributes('aria-label')).toBe(
    'Northbank · 42 · Demo, Stale equity 120 USD',
  );
  await trigger.trigger('click');
  await flushPromises();
  const picker = wrapper.getComponent(BaseSelect);
  expect(picker.props('options')?.map((item) => item.label)).toEqual([
    'Northbank · 42 · Demo · Hedged',
    'Northbank · 23 · Live · Netted',
  ]);
  picker.vm.$emit('update:value', '23');
  await flushPromises();
  expect(current.symbol_id).toBe(2);
  expect(trigger.attributes('aria-label')).toBe('Northbank · 23 · Live');
  expect(wrapper.text()).not.toContain('120 USD');
  picker.vm.$emit('update:value', '42');
  picker.vm.$emit('update:value', '23');
  await flushPromises();
  delayed.resolve(
    Response.json({
      accountId: '23',
      environment: 'live',
      equity: '999',
      currency: 'USD',
    }),
  );
  await flushPromises();
  expect(wrapper.text()).toContain('Northbank · 23 · Live');
  expect(wrapper.text()).toContain('Unauthorized');
  expect(wrapper.text()).not.toContain('999 USD');
  expect(wrapper.get('.status-tag').attributes('aria-label')).toContain(
    'Reconnect',
  );
  const custom = {
    ...markets.all[0],
    source_type: 'custom' as const,
    symbol_id: 3,
  };
  markets.all.push(custom);
  current.setMarket(custom);
  picker.vm.$emit('update:value', '42');
  expect(current.symbol_id).toBe(3);
});

it.each([
  { status: 200, detail: 'Loading account activity.' },
  {
    status: 403,
    detail: 'Reconnect this account in cTrader setup to renew access.',
  },
  { status: 503, detail: 'Refresh to reconnect.' },
])(
  'keeps Viewed Account and status accessible across sections after a $status switch in Bot',
  async ({ status, detail }) => {
    vi.mocked(listBacktests).mockResolvedValue([]);
    const pending = deferred<Response>();
    const wrapper = await drawer(async (input) => {
      const url = new URL(String(input), 'http://test');
      if (url.pathname === '/api/broker/connections')
        return Response.json(routes);
      if (url.pathname === '/api/live/bots/catalog')
        return Response.json({
          accounts: status === 200 ? routes : [routes[0]],
          strategies: [],
        });
      if (url.pathname === '/api/live/bots/demo/42') return Response.json([]);
      if (url.searchParams.get('account_id') === '23') return pending.promise;
      return Response.json({
        accountId: '42',
        environment: 'demo',
        currency: 'USD',
        equity: '120',
        cursor: '1',
      });
    });
    await flushPromises();
    async function toggle(section: string) {
      await wrapper
        .get('[data-section="' + section + '"]')
        .trigger('keydown', { key: 'Enter' });
      await flushPromises();
    }
    await toggle('Bot');
    expect(wrapper.text()).toContain('No Bots');
    const trigger = wrapper.get('button.viewed-trigger');
    await trigger.trigger('click');
    await flushPromises();
    wrapper
      .getComponent({ name: 'AccountPicker' })
      .getComponent(BaseSelect)
      .vm.$emit('update:value', '23');
    await flushPromises();
    expect(wrapper.get('button.viewed-trigger').attributes('aria-label')).toBe(
      'Northbank · 23 · Live',
    );
    expect(wrapper.get('.status-tag').text()).toBe('Connecting');
    pending.resolve(
      status === 200
        ? Response.json({
            accountId: '23',
            environment: 'live',
            currency: 'USD',
            equity: '250',
            cursor: '2',
            positions: [],
            orders: [],
            deals: [],
          })
        : new Response(null, { status }),
    );
    await flushPromises();
    const expected =
      status === 200
        ? 'Northbank · 23 · Live, Stale equity 250 USD'
        : 'Northbank · 23 · Live';
    function checkViewedAccount() {
      const button = wrapper.get('button.viewed-trigger');
      expect(button.element).toBe(trigger.element);
      expect(button.attributes('aria-label')).toBe(expected);
      expect(wrapper.get('.status-tag').attributes('aria-label')).toContain(
        detail,
      );
    }
    checkViewedAccount();
    expect(wrapper.get('.drawer-scroll').text()).toContain('Trading Account');
    expect(wrapper.get('.drawer-scroll').text()).toContain(
      'Northbank · 42 · demo',
    );
    for (const section of [
      'Bot',
      'Positions',
      'Pending orders',
      'Deals',
      'Trades',
      'Bot',
    ]) {
      await toggle(section);
      checkViewedAccount();
    }
  },
);
