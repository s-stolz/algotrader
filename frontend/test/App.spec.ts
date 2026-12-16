import { mount, flushPromises } from '@vue/test-utils';
import { createPinia } from 'pinia';
import { defineComponent, h, onMounted } from 'vue';
import { createMemoryHistory, createRouter } from 'vue-router';
import { describe, expect, it, vi } from 'vitest';
import { NAlert, NSplit } from 'naive-ui';
import App from '@/App.vue';
import { designTokens } from '@/design/tokens';
import { wsService } from '@/utils/websocketService';
import { useExecutionLogStore } from '@/stores/executionLogStore';
import { backtestRun } from './api/backtesterClient.fixtures';
import { logPage } from './executionLogFixtures';
vi.mock('@/utils/websocketService', () => {
  let receive: (event: unknown) => void;
  return {
    wsService: {
      close: vi.fn(),
      on(type: string, listener: typeof receive) {
        if (type === 'workspace') receive = listener;
      },
      off: vi.fn(),
      send(type: string, data: { subscription: string; cursor: string }) {
        if (type === 'subscribeWorkspace')
          receive({ ...data, kind: 'ready', type: 'workspace' });
      },
    },
  };
});
vi.mock('@/api/executionLogClient', () => ({
  fetchExecutionLog: vi.fn(async () => logPage()),
}));

describe('docked execution workspace', () => {
  it(
    'preserves mounted pages and panel owner through ' +
      'toggles, resize and route changes',
    async () => {
      const mounted = vi.fn();
      const fetchSnapshot = vi
        .fn()
        .mockResolvedValueOnce(new Response(null, { status: 503 }))
        .mockResolvedValueOnce(
          Response.json({
            broker: 'Demo broker',
            cursor: '1-0',
            accountId: '9007199254740993',
            environment: 'demo',
            mode: 'HEDGED',
            permission: 'Monitoring only',
            currency: 'USD',
            time: Date.now(),
            balance: '100.00',
            equity: '100.000000000001',
            unrealized: '0.000000000001',
            usedMargin: '5',
            freeMargin: '95.000000000001',
            positions: [
              {
                id: '9007199254740995',
                instrumentId: '2',
                symbol: 'BTCUSD',
                side: 'BUY',
                quantity: '0.01',
                price: '90000.00000000001',
                time: 1750000000123,
              },
            ],
            orders: [],
            deals: [],
          }),
        );
      vi.stubGlobal('fetch', (input: string) =>
        input === '/api/broker/connections'
          ? Promise.resolve(new Response(null, { status: 503 }))
          : fetchSnapshot(),
      );
      const workspaceMounted = vi.fn();
      vi.mocked(wsService.close).mockClear();
      const chart = defineComponent({
        setup() {
          onMounted(mounted);
          return () => h(NAlert, { type: 'error' }, () => 'Upload failed');
        },
      });
      const router = createRouter({
        history: createMemoryHistory(),
        routes: [
          { path: '/', component: chart },
          {
            path: '/backtests',
            component: defineComponent({
              setup() {
                onMounted(workspaceMounted);
              },
              template: '<div>Backtests</div>',
            }),
          },
        ],
      });
      await router.push('/');
      const pinia = createPinia();
      const wrapper = mount(App, {
        global: { plugins: [pinia, router], stubs: { BacktestActivity: true } },
        attachTo: document.body,
      });
      try {
        await flushPromises();
        expect(wrapper.text()).toContain('Disconnected');
        await wrapper.get('[aria-label="Refresh account"]').trigger('click');
        await flushPromises();
        expect(wrapper.text()).toContain('9007199254740993');
        expect(wrapper.text()).toContain('100.000000000001');
        await wrapper
          .get('[data-section="Positions"] .n-menu-item-content')
          .trigger('click');
        expect(wrapper.text()).toContain('Monitoring only');
        expect(wrapper.text()).toContain('90000.00000000001');
        expect(wrapper.text()).toContain('9007199254740995');
        expect(wrapper.text()).toContain('2025-06-15 15:06:40.123');
        await wrapper
          .get('[data-section="Pending orders"] .n-menu-item-content')
          .trigger('click');
        expect(wrapper.text()).toContain('No pending orders');
        await wrapper
          .get('[data-section="Deals"] .n-menu-item-content')
          .trigger('click');
        expect(wrapper.text()).toContain('No deals');
        await wrapper
          .get('[data-section="Bot"] .n-menu-item-content')
          .trigger('click');
        await wrapper
          .get('[data-section="Bot"] .n-menu-item-content')
          .trigger('click');
        const alert = wrapper.get('[role="alert"]').element as HTMLElement;
        expect(alert.style.getPropertyValue('--n-icon-color')).toBe(
          designTokens.color.error,
        );
        expect(wrapper.get('.design-scope').attributes('style')).toContain(
          '--design-font-ui: Tektur, sans-serif',
        );
        const store = useExecutionLogStore(pinia);
        expect(wrapper.find('[role="separator"]').exists()).toBe(false);
        const split = wrapper.getComponent(NSplit);
        expect(split.props('size')).toBe('calc(100% - var(--rail-height))');
        store.selectRun(backtestRun(), false);
        await flushPromises();
        expect(wrapper.find('#execution-log-panel').exists()).toBe(false);
        store.isOpen = true;
        await flushPromises();
        await vi.dynamicImportSettled();
        await flushPromises();
        const panel = wrapper.get('#execution-log-panel').element;
        expect(split.props('size')).toBe(0.65);
        split.vm.$emit('update:size', 0.65);
        await flushPromises();
        expect(store.splitSize).toBe(0.65);
        await wrapper
          .get('[role="separator"]')
          .trigger('keydown', { key: 'ArrowUp' });
        expect(store.splitSize).toBeCloseTo(0.6);
        store.isOpen = false;
        await flushPromises();
        expect(split.props('size')).toBe('calc(100% - var(--rail-height))');
        await router.push('/backtests');
        store.isOpen = true;
        await router.push('/');
        await flushPromises();
        expect(mounted).toHaveBeenCalledTimes(1);
        expect(workspaceMounted).toHaveBeenCalledTimes(1);
        expect(wrapper.get('#execution-log-panel').element).toBe(panel);
        expect(split.props('size')).toBeCloseTo(0.6);
      } finally {
        vi.unstubAllGlobals();
        wrapper.unmount();
        expect(wsService.close).toHaveBeenCalledOnce();
      }
    },
  );
});
