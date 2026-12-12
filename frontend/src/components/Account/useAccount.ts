import { useManualActions } from './useManualActions';
import type {
  ActionResult,
  WorkspaceMessage,
} from '@/types/workspaceContracts';
import { wsService } from '@/utils/websocketService';
import type { ViewedAccount } from '@/types/brokerContracts';
import { withQuery } from '@/api/http';
import {
  watch,
  type Ref,
  computed,
  onBeforeUnmount,
  onMounted,
  ref,
  shallowRef,
} from 'vue';

export interface Activity {
  id: string;
  instrumentId: string;
  symbol: string;
  side: string;
  quantity: string;
  price: string | null;
  stopLoss?: string | null;
  takeProfit?: string | null;
  time: number | null;
}
export interface Account {
  actions?: ActionResult[];
  cursor: string;
  accountId: string;
  broker: string;
  mode: string;
  environment: string;
  permission: 'Trading' | 'Monitoring only';
  currency: string | null;
  balance: string;
  stale?: boolean;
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

export function useAccount(
  viewed?: Ref<ViewedAccount | null>,
  reloadAccounts?: (signal: AbortSignal) => Promise<void> | undefined,
) {
  const account = shallowRef<Account | null>(null);
  const actions = useManualActions(account);
  const botRevision = ref(0);
  const connection = ref('Connecting');
  const stale = ref(true);
  let subscription = '';
  let controller: AbortController | undefined;
  let watchdog: ReturnType<typeof setTimeout> | undefined;
  let expiry: ReturnType<typeof setTimeout> | undefined;
  let retry: ReturnType<typeof setTimeout> | undefined;

  function invalidate() {
    if (subscription) void wsService.send('unsubscribeWorkspace');
    subscription = '';
    controller?.abort();
    clearTimeout(watchdog);
    clearTimeout(expiry);
    clearTimeout(retry);
    stale.value = true;
  }

  function disconnected() {
    invalidate();
    connection.value = 'Disconnected';
  }

  function recover() {
    disconnected();
    retry = setTimeout(refresh, 2000);
  }

  function refresh() {
    void join(true);
  }
  if (viewed)
    watch(
      viewed,
      (next, previous) => {
        if (
          next?.account_id === previous?.account_id &&
          next?.environment === previous?.environment
        )
          return;
        if (
          account.value?.accountId !== next?.account_id ||
          account.value?.environment !== next?.environment
        )
          account.value = null;
        refresh();
      },
      { flush: 'sync' },
    );
  async function join(force: boolean) {
    const selection = viewed?.value;
    invalidate();
    connection.value = 'Connecting';
    controller = new AbortController();
    const { signal } = controller;
    try {
      const response = await fetch(
        withQuery('/api/live/account', {
          refresh: force ? 'true' : undefined,
          environment: selection?.environment,
          account_id: selection?.account_id,
        }),
        { signal },
      );
      if (signal.aborted) return;
      if (response.status === 403) {
        connection.value = 'Unauthorized';
        return;
      }
      if (!response.ok) throw new Error();
      const snapshot: Account = await response.json();
      if (signal.aborted) return;
      if (
        selection &&
        (selection.account_id !== snapshot.accountId ||
          selection.environment !== snapshot.environment)
      )
        throw new Error();
      if (selection && reloadAccounts) {
        await reloadAccounts(signal);
        if (signal.aborted) return;
      }
      account.value = snapshot;
      actions.restore(snapshot);
      botRevision.value++;
      if (!snapshot.cursor) throw new Error();
      subscription = crypto.randomUUID();
      watchdog = setTimeout(recover, 10000);
      await wsService.send('subscribeWorkspace', {
        subscription,
        accountId: snapshot.accountId,
        environment: snapshot.environment,
        cursor: snapshot.cursor,
      });
    } catch {
      if (!signal.aborted) recover();
    }
  }

  function receive(message: WorkspaceMessage) {
    const current = account.value;
    if (!current || message.subscription !== subscription) return;
    if (!('cursor' in message)) {
      void join(message.kind === 'gap');
      return;
    }
    if (message.kind === 'ready') {
      if (message.cursor !== current.cursor) return refresh();
      clearTimeout(watchdog);
      watchdog = setTimeout(recover, 10000);
      connection.value = 'Connected';
      const lifetime = current.time + 60000 - Date.now();
      const expires = current.positions.length > 0;
      stale.value = !!current.stale || (expires && lifetime <= 0);
      clearTimeout(expiry);
      if (expires && lifetime > 0)
        expiry = setTimeout(() => {
          stale.value = true;
        }, lifetime);
      return;
    }
    if (message.cursor === current.cursor) return;
    if (message.previous !== current.cursor) return refresh();
    const next = { ...current, cursor: message.cursor };
    if (message.kind === 'action') actions.update(current, message);
    else if (message.kind === 'bot') botRevision.value++;
    else if (message.kind === 'balance') next.balance = message.balance;
    else if (message.kind === 'valuation') {
      next.time = Number(message.time);
      next.equity = message.equity;
      next.unrealized = message.unrealized;
      next.usedMargin = message.usedMargin ?? null;
      next.freeMargin = message.freeMargin ?? null;
      next.stale = message.stale === '1';
      stale.value = next.stale;
    } else {
      const collection =
        message.kind === 'deal'
          ? 'deals'
          : message.kind === 'order' || message.kind === 'removeOrder'
            ? 'orders'
            : 'positions';
      const rows = next[collection].filter((row) => row.id !== message.id);
      if ('instrumentId' in message) {
        const { id, instrumentId, symbol, side, quantity, price, time } =
          message;
        rows.unshift({
          id,
          instrumentId,
          symbol,
          side,
          quantity,
          price: price ?? null,
          stopLoss: message.stopLoss,
          takeProfit: message.takeProfit,
          time: Number(time),
        });
      }
      next[collection] = rows;
    }
    account.value = next;
  }
  onMounted(() => {
    wsService.on('workspace', receive);
    wsService.on('ready', refresh);
    wsService.on('disconnected', disconnected);
    refresh();
  });
  onBeforeUnmount(() => {
    wsService.off('workspace', receive);
    wsService.off('ready', refresh);
    wsService.off('disconnected', disconnected);
    invalidate();
  });
  const status = computed(() => {
    if (connection.value === 'Unauthorized')
      return {
        label: 'Unauthorized',
        detail: 'Reconnect this account in cTrader setup to renew access.',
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
    if (
      account.value?.permission === 'Monitoring only' ||
      viewed?.value?.can_trade === false
    )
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
  const canTrade = computed(
    () =>
      connection.value === 'Connected' &&
      !stale.value &&
      account.value?.permission === 'Trading' &&
      (!viewed || !!viewed.value?.can_trade),
  );
  return {
    account,
    connection,
    stale,
    refresh,
    status,
    canTrade,
    botRevision,
    ...actions,
  };
}
