import { computed, onBeforeUnmount, onMounted, ref, shallowRef } from 'vue';

interface Activity {
  id: string;
  instrumentId: string;
  symbol: string;
  side: string;
  quantity: string;
  price: string | null;
  time: number | null;
}
interface Account {
  accountId: string;
  broker: string;
  mode: string;
  environment: string;
  permission: 'Trading' | 'Monitoring only';
  currency: string | null;
  balance: string;
  equity: string;
  unrealized: string;
  usedMargin: string | null;
  freeMargin: string | null;
  time: number;
  positions: Activity[];
  orders: Activity[];
  deals: Activity[];
  moreDeals: boolean;
}

export function utc(time: number | null) {
  return time == null
    ? '—'
    : new Date(time).toISOString().replace('T', ' ').replace('Z', ' UTC');
}

export function useAccount() {
  const account = shallowRef<Account | null>(null);
  const connection = ref('Connecting');
  const stale = ref(true);
  let expiry: ReturnType<typeof setTimeout> | undefined;
  const controller = new AbortController();
  async function refresh() {
    connection.value = 'Connecting';
    stale.value = true;
    clearTimeout(expiry);
    try {
      const response = await fetch('/api/live/account', {
        signal: controller.signal,
      });
      if (response.status === 403) {
        account.value = null;
        connection.value = 'Unauthorized';
        return;
      }
      if (!response.ok) throw new Error();
      const snapshot: Account = await response.json();
      if (controller.signal.aborted) return;
      account.value = snapshot;
      connection.value = 'Connected';
      const lifetime = snapshot.time + 60000 - Date.now();
      if (lifetime > 0) {
        stale.value = false;
        expiry = setTimeout(() => {
          stale.value = true;
        }, lifetime);
      }
    } catch {
      connection.value = 'Disconnected';
    }
  }
  onMounted(refresh);
  onBeforeUnmount(() => {
    controller.abort();
    clearTimeout(expiry);
  });
  const status = computed(() => {
    if (connection.value === 'Unauthorized')
      return {
        label: 'Unauthorized',
        detail: 'Authorize the configured cTrader account.',
        tone: 'error',
      } as const;
    if (connection.value === 'Disconnected')
      return {
        label: 'Disconnected',
        detail: 'Couldn’t load the account. Refresh to reconnect.',
        tone: 'error',
      } as const;
    if (connection.value === 'Connecting')
      return {
        label: 'Connecting',
        detail: 'Loading account activity.',
        tone: 'info',
      } as const;
    if (stale.value)
      return {
        label: 'Stale',
        detail: 'Refresh to see current account values.',
        tone: 'warning',
      } as const;
    if (account.value?.permission === 'Monitoring only')
      return {
        label: 'Monitoring only',
        detail: 'Connected with view access only.',
        tone: 'info',
      } as const;
    return {
      label: 'Ready',
      detail: 'Connected with trading permission.',
      tone: 'success',
    } as const;
  });
  return { account, connection, stale, refresh, status };
}
