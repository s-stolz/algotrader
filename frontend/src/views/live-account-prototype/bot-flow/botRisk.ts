import { registration } from './strategyCatalog';
import type {
  RiskSettings,
  StrategySources,
} from '@/views/creation/setup/strategySources';
import {
  effectiveProtection,
  reconcileStrategySizing,
} from '@/views/creation/setup/strategySources';
import {
  sizingModes,
  protectionModes,
} from '@/views/creation/setup/riskSettings';

export function sampleRisk(): Required<RiskSettings> {
  return {
    sizing: { mode: 'equity_exposure', value: 1, leverage: 1 },
    stop_loss: { mode: 'percent', value: 0.5 },
    take_profit: { mode: 'percent', value: 1 },
  };
}

export function riskFromRun(execution: RiskSettings): Required<RiskSettings> {
  return {
    sizing: {
      ...(execution.sizing ?? { mode: 'strategy', value: null, leverage: 1 }),
    },
    stop_loss: {
      mode: execution.stop_loss?.mode ?? 'strategy',
      value: execution.stop_loss?.value ?? null,
    },
    take_profit: {
      mode: execution.take_profit?.mode ?? 'strategy',
      value: execution.take_profit?.value ?? null,
    },
  };
}

// Capabilities declared by the two strategy registrations represented in the preview.
export function strategySources(strategy: string): StrategySources {
  const entry = registration(strategy);
  if (entry) return entry;
  return {
    provides: ['Opening Range Breakout', 'opening_range_breakout'].includes(
      strategy,
    )
      ? ['stop_loss', 'take_profit']
      : [],
  };
}
export function applyStrategySources(
  risk: Required<RiskSettings>,
  strategy: string,
) {
  const sources = strategySources(strategy);
  reconcileStrategySizing(risk, sources);
  for (const key of ['stop_loss', 'take_profit'] as const) {
    risk[key] = effectiveProtection(risk, key, sources) ?? risk[key];
  }
}

function settingSummary(
  options: typeof sizingModes,
  setting: { mode: string; value: number | null },
) {
  const label =
    options.find((option) => option.value === setting.mode)?.label ??
    setting.mode;
  return setting.value === null ? label : label + ' · ' + setting.value;
}
export function riskRows(risk: Required<RiskSettings>) {
  return [
    ['Sizing', settingSummary(sizingModes, risk.sizing)],
    ['Leverage', String(risk.sizing.leverage)],
    ['Stop-loss', settingSummary(protectionModes, risk.stop_loss)],
    ['Take-profit', settingSummary(protectionModes, risk.take_profit)],
  ];
}
