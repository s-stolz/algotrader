import type {
  BacktestExecutionPayload,
  ProtectionSetting,
  SetupSource,
  StrategyCatalogEntry,
} from '@/types/backtest/requests';
export type RiskSettings = Pick<BacktestExecutionPayload, SetupSource>;
export type StrategySources = Pick<StrategyCatalogEntry, 'provides'>;

export function supportsStrategySource(
  strategy: StrategySources | undefined,
  source: SetupSource,
) {
  return strategy?.provides?.includes(source) ?? true;
}

export function usesStrategySource(
  execution: RiskSettings,
  source: SetupSource,
) {
  return (execution[source]?.mode ?? 'strategy') === 'strategy';
}

export function effectiveProtection(
  execution: RiskSettings,
  source: 'stop_loss' | 'take_profit',
  strategy: StrategySources | undefined,
): ProtectionSetting | undefined {
  if (
    usesStrategySource(execution, source) &&
    !supportsStrategySource(strategy, source)
  )
    return { mode: 'none', value: null };
  return execution[source];
}

export function reconcileStrategySizing(
  execution: RiskSettings,
  strategy: StrategySources,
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
