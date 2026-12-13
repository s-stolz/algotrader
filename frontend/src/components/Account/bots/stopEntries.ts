import type { Bot, BotExecution } from './botConfiguration';

export function reviewAfterRefresh(original: Bot, updated?: Bot) {
  const run = updated?.history?.[0];
  return run?.ended_ms === null &&
    run.execution_id === original.history?.[0].execution_id
    ? updated
    : undefined;
}

export function pendingEntries(run: BotExecution) {
  return (run.trades ?? []).filter(
    (trade) =>
      trade.resting?.action === 'submit' &&
      !['cancelled', 'expired', 'filled', 'rejected'].includes(trade.status),
  );
}

export function cancellationResults(run: BotExecution) {
  if (run.ended_ms === null) return [];
  return pendingEntries(run).flatMap((entry) => {
    const cancel = run.trades
      ?.slice()
      .reverse()
      .find(
        (trade) =>
          trade.resting?.action === 'cancel' &&
          trade.resting.target === entry.order_id &&
          entry.order_id,
      );
    if (run.retain_entries && (!entry.oco_group || !cancel)) return [];
    const outcome = cancel?.status ?? 'unresolved';
    const reason = cancel?.reason ? ' · ' + cancel.reason : '';
    return 'Cancel ' + (entry.order_id ?? 'entry') + ' · ' + outcome + reason;
  });
}
