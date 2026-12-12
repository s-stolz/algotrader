import { computed, ref, type Ref } from 'vue';
import type { ActionResult } from '@/types/workspaceContracts';
import type { Account, Activity } from './useAccount';

type Scope = Pick<Account, 'accountId' | 'environment'>;
interface Result extends ActionResult, Scope {
  quantity?: string | null;
  remaining?: string;
  symbol?: string;
}
export interface Review extends Scope {
  row: Activity;
  action: ActionResult['action'];
  quantity: string | null;
}
export const labels = {
  pending: 'Pending',
  confirmed: 'Confirmed',
  unknown: 'Outcome unknown',
  rejected: 'Rejected',
};
export const unresolved = (result: ActionResult) =>
  result.status === 'pending' || result.status === 'unknown';

function sameAccount(a: Scope, b: Scope) {
  return a.accountId === b.accountId && a.environment === b.environment;
}

export function useManualActions(account: Ref<Account | null>) {
  const records = ref<Result[]>([]);
  const results = computed(() =>
    records.value.filter(
      (item) => account.value && sameAccount(item, account.value),
    ),
  );
  function update(scope: Scope, result: ActionResult) {
    const previous = records.value.find(
      (item) => item.commandId === result.commandId,
    );
    if (previous) {
      if (!sameAccount(previous, scope) || !unresolved(previous)) return;
      if (previous.status === 'unknown' && result.status === 'pending') return;
      Object.assign(previous, result);
      return;
    }
    const rows =
      result.action === 'close'
        ? account.value?.positions
        : account.value?.orders;
    const row = rows?.find((r) => r.id === result.targetId);
    records.value.unshift({
      accountId: scope.accountId,
      environment: scope.environment,
      symbol: row?.symbol,
      ...result,
    });
  }

  async function request(record: Result, body?: object) {
    try {
      const response = await fetch(
        '/api/live/actions' + (body ? '' : '/' + record.commandId),
        body
          ? {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify(body),
            }
          : { cache: 'no-store' },
      );
      const data = await response.json();
      if (body && [403, 409, 422].includes(response.status)) {
        update(record, {
          ...record,
          status: 'rejected',
          reason:
            typeof data.detail === 'string' ? data.detail : 'Invalid quantity.',
        });
        return;
      }
      if (
        !response.ok ||
        data.commandId !== record.commandId ||
        !sameAccount(data, record) ||
        !Object.hasOwn(labels, data.status)
      )
        throw new Error();
      update(record, data);
    } catch {
      update(record, { ...record, status: 'unknown' });
    }
  }

  function submit(review: Review) {
    if (!account.value || !sameAccount(review, account.value)) return;
    const { row, quantity, action, accountId, environment } = review;
    const intent = {
      accountId,
      environment,
      action,
      quantity,
      targetId: row.id,
      instrumentId: row.instrumentId,
      side: row.side,
      remaining: row.quantity,
      commandId: crypto.randomUUID(),
    };
    const pending: Result = {
      ...intent,
      status: 'pending',
      symbol: row.symbol,
    };
    update(review, pending);
    void request(pending, intent);
  }

  function check(item: Result) {
    return request(item);
  }

  function restore(view: Account) {
    for (const result of view.actions ?? []) update(view, result);
    for (const item of results.value.filter(unresolved)) void check(item);
  }
  return { results, update, check, restore, submit };
}
