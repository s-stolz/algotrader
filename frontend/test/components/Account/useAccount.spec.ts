import { mount, flushPromises } from '@vue/test-utils';
import { afterEach, expect, it, vi } from 'vitest';
import { useAccount } from '@/components/Account/useAccount';
import { wsService } from '@/utils/websocketService';

afterEach(() => {
  wsService.close();
  vi.unstubAllGlobals();
});

it('recovers on an open socket and discards obsolete updates', async () => {
  const sends: Record<string, string>[] = [];
  let socket!: Socket;
  class Socket {
    static OPEN = 1;
    readyState = 1;
    onopen!: () => void;
    onmessage!: (event: { data: string }) => void;
    constructor() {
      socket = this;
    }
    send(data: string) {
      sends.push(JSON.parse(data));
    }
    close() {}
    receive(message: object) {
      this.onmessage({
        data: JSON.stringify({ type: 'workspace', ...message }),
      });
    }
  }
  vi.stubGlobal('WebSocket', Socket);
  wsService.connect('ws://example.test');
  socket.onopen();
  const initial = {
    accountId: '42',
    environment: 'demo',
    permission: 'Trading',
    balance: '42',
    time: Date.now(),
    deals: [],
    orders: [],
    positions: [],
    cursor: '1-0',
  };
  const fetch = vi
    .fn()
    .mockResolvedValueOnce(Response.json(initial))
    .mockResolvedValueOnce(
      Response.json({ ...initial, cursor: '4-0', balance: '51' }),
    );
  vi.stubGlobal('fetch', fetch);
  let state!: ReturnType<typeof useAccount>;
  const wrapper = mount({
    setup() {
      state = useAccount();
    },
    template: '<div/>',
  });
  await flushPromises();
  expect(sends[0]).toMatchObject({
    type: 'subscribeWorkspace',
    accountId: '42',
    cursor: '1-0',
  });
  const subscription = sends[0].subscription;
  expect(state.stale.value).toBe(true);
  socket.receive({ subscription, kind: 'ready', cursor: '1-0' });
  expect(state.status.value.label).toBe('Ready');
  const fill = {
    subscription,
    kind: 'deal',
    cursor: '2-0',
    previous: '1-0',
    id: '8',
    symbol: 'BTCUSD',
    instrumentId: '7',
    side: 'BUY',
    quantity: '1.23',
    price: '101.2',
    time: '1750000000000',
  };
  socket.receive(fill);
  socket.receive(fill);
  expect(state.account.value?.deals).toHaveLength(1);
  expect(fetch).toHaveBeenCalledTimes(1);
  const revision = state.botRevision.value;
  const change = {
    subscription,
    kind: 'bot',
    id: '42',
    previous: '2-0',
    cursor: '3-0',
  };
  socket.receive(change);
  socket.receive(change);
  expect(state.botRevision.value).toBe(revision + 1);
  const position = {
    ...fill,
    kind: 'position',
    previous: '3-0',
    cursor: '4-0',
  };
  socket.receive({ ...position, stopLoss: '99.68', takeProfit: '104.24' });
  expect(state.account.value?.positions[0]).toMatchObject({
    stopLoss: '99.68',
    takeProfit: '104.24',
  });
  socket.receive({ ...position, previous: '4-0', cursor: '5-0' });
  expect(state.account.value?.positions[0].stopLoss).toBeUndefined();
  socket.receive({ subscription, kind: 'gap' });
  expect(state.stale.value).toBe(true);
  expect(state.account.value?.balance).toBe('42');
  await flushPromises();
  socket.receive({ ...fill, previous: '4-0', cursor: '5-0' });
  const next = sends.at(-1)!.subscription;
  expect(next).not.toBe(subscription);
  socket.receive({ subscription: next, kind: 'ready', cursor: '4-0' });
  expect(state.botRevision.value).toBe(revision + 2);
  expect(state.account.value?.balance).toBe('51');
  expect(state.account.value?.deals).toHaveLength(0);
  expect(state.stale.value).toBe(false);
  const valuation = {
    subscription: next,
    kind: 'valuation',
    previous: '4-0',
    cursor: '5-0',
    equity: '49.98',
    time: String(Date.now()),
    unrealized: '-1.02',
    usedMargin: '3.45',
    freeMargin: '46.53',
    stale: '1',
  };
  socket.receive(valuation);
  socket.receive({ subscription: next, kind: 'ready', cursor: '5-0' });
  expect(state.status.value.label).toBe('Stale');
  expect(state.account.value?.equity).toBe('49.98');
  socket.receive({
    ...valuation,
    previous: '5-0',
    cursor: '6-0',
    stale: '0',
    equity: '50.67',
    unrealized: '-0.33',
    freeMargin: '47.22',
  });
  socket.receive({ subscription: next, kind: 'ready', cursor: '6-0' });
  expect(state.status.value.label).toBe('Ready');
  expect(state.account.value).toMatchObject({
    equity: '50.67',
    usedMargin: '3.45',
    freeMargin: '47.22',
    unrealized: '-0.33',
    time: Number(valuation.time),
  });
  expect(fetch).toHaveBeenCalledTimes(2);
  wrapper.unmount();
});
