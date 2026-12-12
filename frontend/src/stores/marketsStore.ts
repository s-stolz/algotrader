import { useCurrentMarketStore } from './currentMarketStore';
import { fetchMarkets } from '@/api/marketClient';
import type { Market } from '@/types/contracts';
import { defineStore } from 'pinia';
import { computed, ref } from 'vue';
import type { ViewedAccount } from '@/types/brokerContracts';

export const useMarketsStore = defineStore('markets', () => {
  const all = ref<Market[]>([]);

  const viewed = ref<ViewedAccount | null>(null);
  const visible = computed(() =>
    all.value.filter(
      (market) =>
        market.source_type !== 'broker' ||
        (viewed.value !== null &&
          market.broker_account_id === viewed.value.account_id &&
          market.broker_environment === viewed.value.environment),
    ),
  );
  function selectAccount(account: ViewedAccount) {
    viewed.value = account;
    if (all.value.length) alignChart();
  }
  let pendingMarketId: number | undefined;
  function alignChart() {
    const current = useCurrentMarketStore();
    const preferredId = current.symbol_id ?? pendingMarketId;
    const saved = all.value.find((row) => row.symbol_id === preferredId);
    if (saved && saved.source_type !== 'broker') {
      pendingMarketId = undefined;
      current.setMarket(saved);
      return;
    }
    const instruments = visible.value.filter(
      (market) => market.source_type === 'broker',
    );
    const next =
      instruments.find((item) => item.symbol_id === preferredId) ??
      instruments.find((item) => item.symbol === saved?.symbol) ??
      instruments[0];
    if (next) {
      pendingMarketId = undefined;
      current.setMarket(next);
    } else if (
      saved ||
      (!viewed.value &&
        all.value.some((market) => market.source_type === 'broker'))
    ) {
      pendingMarketId = saved?.symbol_id;
      current.hideMarket();
    } else if (visible.value.length) {
      current.setMarket(visible.value[0]);
    } else {
      current.clear();
    }
  }
  let generation = 0;
  const fetchError = ref<string | null>(null);

  async function fetch(): Promise<void> {
    const request = ++generation;
    fetchError.value = null;
    try {
      const list = await fetchMarkets();
      if (request !== generation) return;
      all.value = list;
      alignChart();
    } catch (err) {
      if (request !== generation) return;
      fetchError.value = 'Couldn’t load markets.';
      console.error('Failed to fetch markets:', err);
    }
  }

  return {
    all,
    viewed,
    visible,
    selectAccount,
    fetchError,
    fetch,
  };
});
