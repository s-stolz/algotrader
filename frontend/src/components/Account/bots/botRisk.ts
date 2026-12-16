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

export function placesOrders(bot: Bot) {
  return bot.demo_orders || bot.live_orders;
}

export function orderNotice(bot: Bot, mode?: string) {
  const { configuration } = bot;
  const environment = bot.live_orders ? 'live' : 'demo';
  const account = mode === 'netted' ? 'netted' : 'hedged';
  if (configuration.execution_mode === 'orders')
    return `May place ${environment} market, limit or stop orders on this ${account} account.`;
  const risk = configuration.execution;
  const notes = [
    `Places ${environment} market orders on this ${account} account.`,
  ];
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

export function modeRestriction(
  bot: Bot,
  mode: string | undefined,
  active?: import('../useAccount').Account | null,
) {
  if (mode === 'netted') {
    if (
      active &&
      [...active.orders, ...active.positions].some(
        (row) => row.instrumentId === bot.instrument_id,
      )
    )
      return bot.configuration.symbol + ' must be flat with no pending orders.';
    if (placesOrders(bot) && !bot.netted_verified)
      return (
        'Netted orders are unavailable until ownership and ' +
        'protection continuity are verified.'
      );
    return '';
  }
  if (placesOrders(bot) && mode !== 'hedged')
    return 'Bot orders require a hedged account.';
  return '';
}
