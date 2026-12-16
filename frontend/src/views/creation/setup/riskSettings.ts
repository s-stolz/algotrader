import {
  effectiveProtection,
  type RiskSettings,
  type StrategySources,
} from './strategySources';

export const sizingModes = [
  { label: 'Strategy-provided', value: 'strategy' },
  { label: 'Fixed quantity', value: 'units' },
  { label: 'Fixed exposure', value: 'exposure' },
  { label: 'Exposure (% of equity)', value: 'equity_exposure' },
  { label: 'Risk per entry', value: 'risk' },
  { label: 'Risk per entry (% of equity)', value: 'equity_risk' },
];
export const protectionModes = [
  { label: 'Strategy-provided', value: 'strategy' },
  { label: 'None', value: 'none' },
  { label: 'Percent of entry', value: 'percent' },
  { label: 'Price distance', value: 'distance' },
  { label: 'Tick distance', value: 'ticks' },
];

export function isPositiveAmount(value: number | string | null) {
  const amount = Number(value);
  return Number.isFinite(amount) && amount > 0;
}

function isValidLeverage(value: number | string) {
  if (typeof value === 'number') return Number.isFinite(value) && value >= 1;
  const match = /^(\d+)(?:\.(\d+))?(?:[eE]([+-]?\d+))?$/.exec(value);
  if (!match || !isPositiveAmount(value)) return false;
  const [, whole, fraction = '', exponent = '0'] = match;
  const firstNonzero = (whole + fraction).search(/[1-9]/);
  return firstNonzero < whole.length + Number(exponent);
}

export function riskIssues(
  execution: RiskSettings,
  strategy?: StrategySources,
): Record<string, string> {
  const issues: Record<string, string> = {};
  const sizing = execution.sizing;
  if (sizing) {
    if (!isValidLeverage(sizing.leverage))
      issues.sizing = 'Leverage must be at least 1.';
    if (sizing.mode !== 'strategy' && !isPositiveAmount(sizing.value))
      issues.sizing = 'Enter a positive sizing amount.';
    if (['risk', 'equity_risk'].includes(sizing.mode)) {
      const stopMode =
        effectiveProtection(execution, 'stop_loss', strategy)?.mode ??
        'strategy';
      if (stopMode === 'none')
        issues.stop_loss =
          'Risk sizing requires an initial stop. ' +
          'Set a stop-loss distance or configure the strategy stop.';
    }
  }
  for (const key of ['stop_loss', 'take_profit'] as const) {
    const exit = execution[key];
    if (
      exit &&
      !['none', 'strategy'].includes(exit.mode) &&
      !isPositiveAmount(exit.value)
    )
      issues[key] = 'Enter a positive protective distance.';
  }
  return issues;
}
