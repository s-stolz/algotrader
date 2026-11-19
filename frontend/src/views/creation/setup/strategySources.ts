import type {
  BacktestExecutionPayload,
  SetupSource,
  StrategyCatalogEntry,
} from '@/types/backtest/requests';
export function supportsStrategySource(
  strategy: StrategyCatalogEntry | undefined,
  source: SetupSource,
) {
  return strategy?.provides?.includes(source) ?? true;
}

export function usesStrategySource(
  execution: BacktestExecutionPayload,
  source: SetupSource,
) {
  return (execution[source]?.mode ?? 'strategy') === 'strategy';
}

export function reconcileStrategySources(
  execution: BacktestExecutionPayload,
  strategy: StrategyCatalogEntry,
) {
  if (
    usesStrategySource(execution, 'sizing') &&
    !supportsStrategySource(strategy, 'sizing')
  ) {
    execution.sizing = {
      mode: 'units',
      value: 1,
      leverage: execution.sizing?.leverage ?? 1,
    };
  }
  for (const source of ['stop_loss', 'take_profit'] as const) {
    if (
      usesStrategySource(execution, source) &&
      !supportsStrategySource(strategy, source)
    ) {
      execution[source] = { mode: 'none', value: null };
    }
  }
}
