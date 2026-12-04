import type {
  BacktestExecutionPayload,
  ProtectionSetting,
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

export function effectiveProtection(
  execution: BacktestExecutionPayload,
  source: 'stop_loss' | 'take_profit',
  strategy: StrategyCatalogEntry | undefined,
): ProtectionSetting | undefined {
  if (
    usesStrategySource(execution, source) &&
    !supportsStrategySource(strategy, source)
  )
    return { mode: 'none', value: null };
  return execution[source];
}

export function reconcileStrategySizing(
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
}
