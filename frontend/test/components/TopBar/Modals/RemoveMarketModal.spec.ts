import { flushPromises, mount } from '@vue/test-utils';
import { NButton } from 'naive-ui';
import { createPinia, setActivePinia } from 'pinia';
import { defineComponent, h } from 'vue';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { useMarketsStore } from '@/stores/marketsStore';
import { seedBrokerMarket } from '../../../fixtures/brokerMarket';
import { deferred } from '../../../executionLogFixtures';
import { deleteCandles } from '@/api/candleClient';
import { deleteMarket, fetchMarkets } from '@/api/marketClient';
import type { Market } from '@/types/contracts';

import RemoveMarketModal from '@/components/TopBar/Modals/RemoveMarketModal.vue';

vi.mock('@/api/candleClient', () => ({
  deleteCandles: vi.fn(),
}));

vi.mock('@/api/marketClient', () => ({
  deleteMarket: vi.fn(),
  fetchMarkets: vi.fn(),
}));

const market: Market = {
  symbol_id: 1,
  symbol: 'EURUSD',
  exchange: 'FX',
  market_type: 'Forex',
  min_move: 0.00001,
  timezone: 'UTC',
};

const BaseModalStub = defineComponent({
  name: 'BaseModal',
  setup(_, { expose, slots }) {
    expose({ close: vi.fn() });
    return () => h('div', [slots.default?.(), slots.footer?.()]);
  },
});

function mountModal() {
  return mount(RemoveMarketModal, {
    props: { market },
    global: {
      stubs: {
        BaseModal: BaseModalStub,
        'base-modal': BaseModalStub,
      },
    },
  });
}

describe('RemoveMarketModal', () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    vi.mocked(deleteCandles).mockReset();
    vi.mocked(deleteCandles).mockResolvedValue({
      status: 'deleted',
      deleted_count: 10,
    });
    vi.mocked(deleteMarket).mockReset();
    vi.mocked(deleteMarket).mockResolvedValue({
      status: 'deleted',
      deleted_count: 1,
    });
    vi.mocked(fetchMarkets).mockReset();
    vi.mocked(fetchMarkets).mockResolvedValue([]);
  });

  it.each(['candles', 'market'] as const)(
    'shows progress only for %s and releases both actions after failure',
    async (action) => {
      const client = action === 'candles' ? deleteCandles : deleteMarket;
      let fail!: (reason: Error) => void;
      vi.mocked(client).mockReturnValueOnce(
        new Promise((_, reject) => {
          fail = reject;
        }),
      );
      const wrapper = mountModal();
      const buttons = wrapper.findAllComponents(NButton);
      const selected = buttons[action === 'candles' ? 0 : 1];
      const other = buttons[action === 'candles' ? 1 : 0];

      await selected.trigger('click');
      expect(selected.props('loading')).toBe(true);
      expect(other.props('loading')).toBe(false);
      expect(other.element).toHaveProperty('disabled', true);
      expect(
        wrapper.getComponent(BaseModalStub).attributes('close-disabled'),
      ).toBe('true');

      fail(new Error('Deletion failed'));
      await flushPromises();
      expect(wrapper.get('[role=alert]').text()).toBe('Deletion failed');
      expect(selected.element).toHaveProperty('disabled', false);
      expect(other.element).toHaveProperty('disabled', false);
    },
  );

  it('does not reopen the previous account chart after a delayed deletion', async () => {
    const broker = seedBrokerMarket();
    const result = deferred<Awaited<ReturnType<typeof deleteCandles>>>();
    vi.mocked(deleteCandles).mockReturnValueOnce(result.promise);
    const wrapper = mountModal();
    await wrapper.setProps({ market: broker });
    await wrapper.find('.button-remove').trigger('click');
    const markets = useMarketsStore();
    markets.selectAccount({ ...markets.viewed!, account_id: '23' });
    result.resolve({ status: 'deleted', deleted_count: 1 });
    await flushPromises();
    expect(wrapper.emitted('market-removed')).toBeUndefined();
  });

  it('deletes candle data through the typed client and emits market-removed', async () => {
    const wrapper = mountModal();

    await wrapper.findAll('.button-remove')[0].trigger('click');
    await flushPromises();

    expect(deleteCandles).toHaveBeenCalledWith('EURUSD', {
      exchange: 'FX',
      marketId: 1,
    });
    expect(wrapper.emitted('market-removed')).toEqual([[market]]);
  });

  it('deletes a market through the typed client and refreshes markets', async () => {
    const wrapper = mountModal();

    await wrapper.findAll('.button-remove')[1].trigger('click');
    await flushPromises();

    expect(deleteMarket).toHaveBeenCalledWith('EURUSD', {
      exchange: 'FX',
      marketId: 1,
    });
    expect(fetchMarkets).toHaveBeenCalledOnce();
    expect(wrapper.emitted('market-removed')).toBeUndefined();
  });
});
