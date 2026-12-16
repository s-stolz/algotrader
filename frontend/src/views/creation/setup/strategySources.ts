import type {
  BacktestExecutionPayload,
  ProtectionSetting,
  SetupSource,
  StrategyCatalogEntry,
} from '@/types/backtest/requests';
type Protection<Amount> = {
  mode: ProtectionSetting['mode'];
  value: Amount | null;
};
export type RiskSettings<Amount extends number | string = number | string> = {
  sizing?: {
    mode: NonNullable<BacktestExecutionPayload['sizing']>['mode'];
    value: Amount | null;
    leverage: Amount;
  };
  stop_loss?: Protection<Amount>;
  take_profit?: Protection<Amount>;
};
export function unitAmount(leverage: number | string) {
  return typeof leverage === 'string' ? '1' : 1;
}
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

export function effectiveProtection<Amount extends number | string>(
  execution: RiskSettings<Amount>,
  source: 'stop_loss' | 'take_profit',
  strategy: StrategySources | undefined,
): Protection<Amount> | undefined {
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
      value: unitAmount(execution.sizing?.leverage ?? 1),
      leverage: execution.sizing?.leverage ?? 1,
    };
  }
}
