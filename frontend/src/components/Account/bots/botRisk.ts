import type { RiskSettings } from '@/views/creation/setup/strategySources';
import type { Bot } from './botConfiguration';
import {
  sizingModes,
  protectionModes,
} from '@/views/creation/setup/riskSettings';

export function defaultRisk(): Required<RiskSettings<string>> {
  return {
    sizing: { mode: 'equity_exposure', value: '1', leverage: '1' },
    stop_loss: { mode: 'percent', value: '0.5' },
    take_profit: { mode: 'percent', value: '1' },
  };
}

function settingSummary(
  options: typeof sizingModes,
  setting: { mode: string; value: string | null },
) {
  const label =
    options.find((option) => option.value === setting.mode)?.label ??
    setting.mode;
  return setting.value === null ? label : label + ' · ' + setting.value;
}
export function riskRows(risk: Bot['configuration']['execution']) {
  return [
    ['Sizing', settingSummary(sizingModes, risk.sizing)],
    ['Leverage', String(risk.sizing.leverage)],
    ['Stop-loss', settingSummary(protectionModes, risk.stop_loss)],
    ['Take-profit', settingSummary(protectionModes, risk.take_profit)],
  ];
}
