import type { InjectionKey } from 'vue';
import type { Account, Bot, BotParameter } from '../accounts';
import { hasUnsettledBotInstrumentCommand } from '../commands';
import type { BacktestRun } from '@/types/backtesterContracts';

export const strategies = ['SMA crossover', 'Opening Range Breakout'];
export const symbols = [
  'EUR/USD',
  'GBP/USD',
  'USD/JPY',
  'USD/CAD',
  'AUD/USD',
  'EUR/GBP',
];
export const revisions: Record<string, string> = {
  'SMA crossover': 'sma_crossover · r2.13b6',
  'Opening Range Breakout': 'opening_range_breakout · r2.7c91',
};
export function defaults(strategy: string): BotParameter[] {
  return strategy === strategies[0]
    ? [
        { label: 'Fast SMA', value: '5', kind: 'number' },
        { label: 'Slow SMA', value: '20', kind: 'number' },
      ]
    : [
        { label: 'Range start (UTC)', value: '09:30', kind: 'time' },
        { label: 'Range end (UTC)', value: '10:00', kind: 'time' },
        { label: 'Session cutoff (UTC)', value: '16:00', kind: 'time' },
      ];
}
export function chartDraft(symbol: string, timeframe: string): Bot {
  return {
    name: '',
    symbol,
    timeframe,
    strategy: strategies[0],
    version: 2,
    revision: revisions[strategies[0]],
    protection: 'Stop loss 0.5% · Take profit 1.0%',
    source: 'Chart',
    predecessor: '',
    sizing: '1% of whole-account equity',
    parameters: defaults(strategies[0]),
    running: false,
    waiting: false,
    run: 0,
    history: [],
  };
}
export function runDraft(run?: BacktestRun): Bot {
  const draft = chartDraft('', 'M15');
  if (!run)
    return {
      ...draft,
      source: 'Sample backtest · Run 3',
      symbol: 'EUR/GBP',
      name: 'Morning crossover',
      parameters: [
        { label: 'Fast SMA', value: '8', kind: 'number' },
        { label: 'Slow SMA', value: '34', kind: 'number' },
      ],
    };
  const { strategy, execution, timeframe, symbols: instruments } = run.request;
  const sized = execution.sizing;
  const setting = (s?: { mode: string; value: number | null }) =>
    s ? [s.mode, s.value].filter((v) => v != null).join(' ') : 'Unspecified';
  return {
    ...draft,
    name: 'Bot from Run ' + (run.run_ordinal + 1),
    symbol: '',
    timeframe,
    strategy: strategy.strategy_id,
    version: strategy.strategy_version ?? 0,
    revision: 'Select an installed revision',
    source:
      'Run ' +
      (run.run_ordinal + 1) +
      ' · ' +
      run.run_id +
      ' · ' +
      instruments.join(', ') +
      ' · ' +
      strategy.strategy_id +
      ' v' +
      (strategy.strategy_version ?? '?'),
    parameters: Object.entries(strategy.parameters).map(([label, v]) => ({
      label,
      kind:
        typeof v === 'number'
          ? 'number'
          : typeof v === 'boolean'
            ? 'boolean'
            : 'text',
      value: typeof v === 'string' ? v : JSON.stringify(v),
    })),
    sizing: sized
      ? setting(sized) + ' · leverage ' + sized.leverage
      : 'Strategy sizing',
    protection:
      'Stop loss ' +
      setting(execution.stop_loss) +
      ' · Take profit ' +
      setting(execution.take_profit),
  };
}
export function startReason(account: Account, bot: Bot) {
  if (bot.revision !== revisions[bot.strategy])
    return 'Saved revision unavailable. Review the installed revision in a successor.';
  if (account.connection === 'Disconnected')
    return 'Trading Account disconnected. Waiting for reconnection.';
  if (account.connection === 'Monitoring only')
    return 'Monitoring only. Trading permission is required.';
  if (
    account.connection === 'Checking ownership' &&
    account.recoverySymbol === bot.symbol
  )
    return 'Checking ownership on ' + bot.symbol + '.';
  const active = account.bots.find(
    (b) => b.running && b !== bot && b.symbol === bot.symbol,
  );
  if (active) return active.name + ' already controls ' + bot.symbol + '.';
  if (hasUnsettledBotInstrumentCommand(account, bot.symbol))
    return 'Waiting for the broker to confirm outstanding commands.';
  if (
    account.mode === 'Netted' &&
    [...account.positions, ...account.orders].some(
      (r) => r.symbol === bot.symbol,
    )
  )
    return 'Netted Start requires a flat instrument with no pending orders.';
  return '';
}
export type Screen =
  'draft' | 'configuration' | 'start' | 'stop' | 'executions';
export const botFlowKey: InjectionKey<{
  fromChart: () => void;
  inspect: (bot: Bot, screen: Screen) => void;
  fromRun: (run?: BacktestRun) => void;
}> = Symbol('Bot flow');

export function configurationRows(account: Account, bot: Bot) {
  return [
    ['Bot', bot.name || 'Unnamed Bot'],
    ['Trading Account', account.identity + ' · ' + account.mode],
    ['Instrument', bot.symbol || 'Choose a broker instrument'],
    ['Timeframe', bot.timeframe],
    ['Strategy', bot.strategy],
    ['Revision', bot.revision],
    ...bot.parameters.map((p) => [p.label, p.value]),
    ['Sizing', bot.sizing],
    ['Protections', bot.protection],
  ];
}

export function draftIssue(draft: Bot, account: Account) {
  if (!draft.name.trim() || !draft.symbol || !draft.timeframe.trim())
    return 'Choose a name, broker instrument and timeframe.';
  if (account.bots.some((b) => b.name === draft.name.trim()))
    return 'Choose a distinct name for this sample Bot.';
  if (draft.revision !== revisions[draft.strategy])
    return 'Select and review an installed strategy revision.';
  if (
    draft.parameters.some((p) => !p.value.trim()) ||
    !draft.sizing.trim() ||
    !draft.protection.trim()
  )
    return 'Complete the strategy and execution settings.';
  return '';
}
