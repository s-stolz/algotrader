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

export function demoNotice(configuration: Bot['configuration']) {
  if (configuration.execution_mode === 'orders')
    return 'Places demo limit and stop orders on a hedged account.';
  const risk = configuration.execution;
  const notes = ['Places demo market orders on this hedged account.'];
  if (risk.stop_loss.mode === 'none')
    notes.push('No stop-loss will be attached.');
  if (risk.take_profit.mode === 'none')
    notes.push('No take-profit will be attached.');
  return notes.join(' ');
}

export function recordingNotice(risk: Bot['configuration']['execution']) {
  const message =
    'Records strategy decisions only. No broker orders will be placed.';
  if (risk.stop_loss.mode === 'percent' || risk.take_profit.mode === 'percent')
    return (
      message +
      ' Use price or tick distances instead of percentages for native entry protection.'
    );
  return message;
}
