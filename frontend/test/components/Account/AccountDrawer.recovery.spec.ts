import { enableAutoUnmount, flushPromises } from '@vue/test-utils';
import { afterEach, expect, it, vi } from 'vitest';
import BaseSelect from '@/components/Common/BaseSelect.vue';
import type { WorkspaceMessage } from '@/types/workspaceContracts';
import { wsService } from '@/utils/websocketService';
import { deferred } from '../../executionLogFixtures';
import { drawer, routes } from './accountDrawerFixture';

enableAutoUnmount(afterEach);
afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

it.each(routes)(
  'rechecks $environment permissions on broker recovery, refresh and switch',
  async (route) => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
    const on = vi.spyOn(wsService, 'on');
    vi.spyOn(wsService, 'send').mockImplementation(async (event, data) => {
      if (event !== 'subscribeWorkspace') return;
      const receive = on.mock.calls.find(
        ([name]) => name === 'workspace',
      )![1] as (message: WorkspaceMessage) => void;
      receive({
        type: 'workspace',
        kind: 'ready',
        subscription: String(data?.subscription),
        cursor: '1-0',
      });
    });
    const other = routes.find((row) => row !== route)!;
    const delayed = deferred<Response>();
    let pending = false;
    let available = false;
    let trading = false;
    const wrapper = await drawer(async (input) => {
      const url = new URL(String(input), 'http://test');
      if (url.pathname === '/api/broker/connections') {
        if (pending) return delayed.promise;
        return Response.json([
          {
            ...route,
            mode: available ? route.mode : null,
            ready: available,
            can_trade: trading,
          },
          { ...other, can_trade: false },
        ]);
      }
      if (!available) return new Response(null, { status: 503 });
      const selected =
        url.searchParams.get('account_id') === other.account_id ? other : route;
      return Response.json({
        accountId: selected.account_id,
        environment: selected.environment,
        permission: 'Trading',
        currency: 'USD',
        equity: '120',
        cursor: '1-0',
        time: Date.now(),
        positions: [{ id: '7', symbol: 'BTCUSD', quantity: '1' }],
        orders: [],
        deals: [],
      });
    });
    await flushPromises();
    await wrapper.setProps({ modelValue: true });
    const status = () => wrapper.get('.status-tag').text();
    const close = () =>
      wrapper.get<HTMLButtonElement>('[aria-label="Close 7"]');
    expect(status()).toBe('Disconnected');
    available = trading = true;
    await vi.advanceTimersByTimeAsync(2000);
    await flushPromises();
    expect(status()).toBe('Ready');
    expect(close().element.disabled).toBe(false);
    await wrapper.get('button.viewed-trigger').trigger('click');
    await flushPromises();
    const picker = wrapper.getComponent(BaseSelect);
    expect(picker.props('options')?.[0].label).toContain(
      route.environment === 'demo' ? 'Hedged' : 'Netted',
    );
    async function refresh() {
      await wrapper.get('[aria-label="Refresh account"]').trigger('click');
      await flushPromises();
    }
    trading = false;
    await refresh();
    expect(status()).toBe('Monitoring only');
    expect(close().element.disabled).toBe(true);
    trading = true;
    await refresh();
    expect(status()).toBe('Ready');
    pending = true;
    await refresh();
    expect(close().element.disabled).toBe(true);
    pending = false;
    picker.vm.$emit('update:value', other.account_id);
    await flushPromises();
    delayed.resolve(Response.json([{ ...other, can_trade: true }]));
    await flushPromises();
    expect(wrapper.get('button.viewed-trigger').text()).toContain(
      other.account_id,
    );
    expect(status()).toBe('Monitoring only');
    expect(close().element.disabled).toBe(true);
  },
);
