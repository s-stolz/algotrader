import type { BacktestExecutionPayload } from '@/types/backtest/requests';
import { dailyEntryLimitIssue } from '@/types/backtest/entryLimit';
import {
  dailyScheduleIssue,
  formatScheduleMinute,
} from '@/types/backtest/schedule';
import { isPositiveAmount } from '@/views/creation/setup/riskSettings';
import { directionOptions } from '@/views/creation/creationOptions';

export function rulesFromRun(
  execution: Pick<
    BacktestExecutionPayload,
    'allowed_directions' | 'daily_schedule' | 'max_entries_per_day'
  > & { max_position_quantity?: string | null },
) {
  return {
    directions: execution.allowed_directions,
    entryLimit: execution.max_entries_per_day ?? null,
    maxQuantity: execution.max_position_quantity ?? null,
    schedule: execution.daily_schedule ? { ...execution.daily_schedule } : null,
  };
}
export type TradingRules = ReturnType<typeof rulesFromRun>;

export const scheduleFields = [
  { key: 'entry_start_minute_utc', label: 'Entry start (UTC)' },
  { key: 'last_entry_minute_utc', label: 'Last entry (UTC)' },
  { key: 'exit_minute_utc', label: 'Exit time (UTC)' },
] as const;

export function rulesIssue(rules: TradingRules) {
  return (
    dailyEntryLimitIssue(rules.entryLimit) ??
    dailyScheduleIssue(rules.schedule) ??
    (rules.maxQuantity !== null && !isPositiveAmount(rules.maxQuantity)
      ? 'Maximum position quantity must be positive.'
      : null)
  );
}
export function rulesRows(rules: TradingRules) {
  return [
    [
      'Allowed directions',
      String(directionOptions.find((o) => o.value === rules.directions)?.label),
    ],
    ...(rules.entryLimit === null
      ? []
      : [['Daily entry limit', String(rules.entryLimit)]]),
    ...(rules.maxQuantity === null
      ? []
      : [['Maximum position quantity', String(rules.maxQuantity)]]),
    ...scheduleFields.flatMap(({ key, label }) =>
      rules.schedule
        ? [[label, formatScheduleMinute(rules.schedule[key])]]
        : [],
    ),
  ];
}
