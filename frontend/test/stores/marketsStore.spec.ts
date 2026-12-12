import { createPinia, setActivePinia } from 'pinia';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { fetchMarkets } from '@/api/marketClient';
import { useCurrentMarketStore } from '@/stores/currentMarketStore';
import { useMarketsStore } from '@/stores/marketsStore';
import type { Market } from '@/types/contracts';

vi.mock('@/api/marketClient', () => ({
  fetchMarkets: vi.fn(),
}));

const marketA: Market = {
  symbol_id: 1,
  symbol: 'EURUSD',
  exchange: 'FX',
  market_type: 'Forex',
  min_move: 0.00001,
  timezone: 'UTC',
};

const marketB: Market = {
  symbol_id: 2,
  symbol: 'EURUSD',
  exchange: 'ALT',
  market_type: 'Forex',
  min_move: 0.0001,
  timezone: 'UTC',
};

describe('marketsStore', () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    vi.mocked(fetchMarkets).mockReset();
  });

  it('hides a saved broker chart until the directory confirms its account', async () => {
    const broker: Market = {
      ...marketA,
      source_type: 'broker',
      broker_account_id: '23',
      broker_environment: 'live',
    };
    const custom = { ...marketA, symbol_id: 3 };
    useCurrentMarketStore().setMarket(broker);
    setActivePinia(createPinia());
    const store = useMarketsStore();
    const current = useCurrentMarketStore();
    expect(current.symbol_id).toBe(1);
    vi.mocked(fetchMarkets).mockResolvedValue([
      broker,
      { ...broker, symbol_id: 2, broker_account_id: '42' },
      custom,
    ]);
    await store.fetch();
    expect(store.visible).toEqual([custom]);
    expect(current.symbol_id).toBeNull();
    store.selectAccount({
      account_id: '42',
      environment: 'live',
      broker_name: 'FX',
      ready: true,
      mode: 'hedged',
      can_trade: false,
    });
    expect(current.symbol_id).toBe(2);
    expect(store.visible.map((row) => row.symbol_id)).toEqual([2, 3]);
  });

  it('fetches markets through the typed client and stores the market list', async () => {
    vi.mocked(fetchMarkets).mockResolvedValue([marketA, marketB]);

    const store = useMarketsStore();
    await store.fetch();

    expect(fetchMarkets).toHaveBeenCalledOnce();
    expect(store.all).toEqual([marketA, marketB]);
  });
});
