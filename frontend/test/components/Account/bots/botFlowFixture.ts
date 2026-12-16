import { mount, flushPromises, enableAutoUnmount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { expect, vi, afterEach } from 'vitest';
import TheTopBar from '@/components/TopBar/TheTopBar.vue';
import AccountDrawer from '@/components/Account/AccountDrawer.vue';
import { useCurrentMarketStore } from '@/stores/currentMarketStore';
import { useMarketsStore } from '@/stores/marketsStore';
import { useCurrentTimeframeStore } from '@/stores/currentTimeframeStore';

enableAutoUnmount(afterEach);
afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});
const defaultAccount = {
  environment: 'demo',
  account_id: '2048',
  broker_name: 'Northbank',
  mode: 'hedged',
};
export const strategy = {
  strategy_id: 'sma_crossover',
  strategy_version: 2,
  display_name: 'SMA crossover',
  provides: [],
  parameters: [
    { name: 'fast_window', type: 'int', default: 5 },
    { name: 'slow_window', type: 'int', default: 20 },
  ],
};
export async function setup(
  source_type: 'broker' | 'custom',
  required_inputs: string[] = [],
  demoOrders = false,
  pendingList?: Promise<void>,
  startRestriction?: string,
  environment: 'demo' | 'live' = 'demo',
  executionMode: 'targets' | 'orders' = 'targets',
) {
  const account = { ...defaultAccount, environment };
  const orders: { instrumentId: string }[] = [];
  const active = { ...strategy };
  const strategies = [active];
  let pendingPreview: Promise<void> | undefined;
  const records: unknown[] = [];
  const history: {
    execution_id: number;
    started_ms: number;
    ended_ms: number | null;
  }[] = [];
  vi.stubGlobal('fetch', async (path: string, init?: RequestInit) => {
    if (path.includes('/live/account'))
      return Response.json({
        accountId: '2048',
        cursor: '1-0',
        permission: 'Trading',
        environment,
        time: Date.now(),
        positions: [],
        orders,
        deals: [],
      });
    if (path.endsWith('/strategies/reload')) {
      active.strategy_version++;
      return Response.json([]);
    }
    if (path.endsWith('/catalog'))
      return Response.json({ accounts: [account], strategies });
    if (path.endsWith('/instruments'))
      return Response.json([{ id: '42', symbol: 'BTCUSD' }]);
    if (path.endsWith('/start')) {
      const start = JSON.parse(String(init?.body));
      expect(start.request_id).toEqual(expect.any(String));
      expect(start).not.toHaveProperty('execution_id');
      history.unshift({
        ...start,
        execution_id: history.length + 1,
        started_ms: Date.now(),
        ended_ms: null,
      });
      return Response.json(history[0]);
    }
    if (path.endsWith('/stop')) {
      expect(JSON.parse(String(init?.body)).execution_id).toBe(
        history[0].execution_id,
      );
      Object.assign(history[0], JSON.parse(String(init?.body)));
      history[0].ended_ms = Date.now();
      return Response.json(history[0]);
    }
    if (init?.method === 'POST') {
      const { name, instrument_id, ...settings } = JSON.parse(
        String(init.body),
      );
      const bot = {
        required_inputs,
        [environment + '_orders']: demoOrders,
        start_restriction: startRestriction,
        name,
        instrument_id,
        history,
        id: records.length + 1,
        ...account,
        configuration: {
          ...settings,
          execution_mode: executionMode,
          display_name: 'SMA crossover',
          symbol: 'BTCUSD',
        },
      };
      if (path.endsWith('/preview')) await pendingPreview;
      else records.push(bot);
      return Response.json(bot);
    }
    await pendingList;
    return Response.json(records);
  });
  const pinia = createPinia();
  setActivePinia(pinia);
  const market = {
    symbol_id: 1,
    source_type,
    broker_provider: 'ctrader' as const,
    broker_account_id: '2048',
    broker_environment: environment,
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
  return {
    orders,
    drawer,
    account,
    records,
    strategies,
    delayPreview() {
      let finish!: () => void;
      pendingPreview = new Promise((resolve) => {
        finish = resolve;
      });
      return finish;
    },
  };
}
export async function press(text: string) {
  const button = Array.from(
    document.querySelectorAll<HTMLButtonElement>('.base-step-modal button'),
  ).find((b) => b.textContent?.trim() === text);
  expect(button, text).toBeDefined();
  button!.click();
  await flushPromises();
}
export async function edit(label: string, value: string) {
  const input = document.querySelector<HTMLInputElement>(
    'input[aria-label="' + label + '"]',
  )!;
  input.value = value;
  input.dispatchEvent(new Event('input', { bubbles: true }));
  input.dispatchEvent(new Event('blur'));
  await flushPromises();
}
