import { mount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { createMemoryHistory, createRouter } from 'vue-router';
import { vi } from 'vitest';
import AccountDrawer from '@/components/Account/AccountDrawer.vue';
import ExecutionLogPanel from '@/components/Backtest/execution-log/ExecutionLogPanel.vue';

export const routes = [
  {
    provider: 'ctrader',
    account_id: '42',
    broker_name: 'Northbank',
    environment: 'demo',
    mode: 'hedged',
    can_trade: true,
    ready: true,
  },
  {
    provider: 'ctrader',
    account_id: '23',
    broker_name: 'Northbank',
    environment: 'live',
    mode: 'netted',
    can_trade: false,
    ready: true,
  },
];

export async function drawer(
  fetcher: typeof fetch = async () => new Response(null, { status: 503 }),
) {
  vi.stubGlobal('fetch', fetcher);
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
