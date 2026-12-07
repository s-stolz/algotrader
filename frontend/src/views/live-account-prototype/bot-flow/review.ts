import { riskIssues } from '@/views/creation/setup/riskSettings';
import { riskFromRun, riskRows, sampleRisk, strategySources } from './botRisk';
import type { InjectionKey } from 'vue';
import type { Account, Bot, BotParameter } from '../accounts';
import { hasUnsettledBotInstrumentCommand } from '../commands';
import type { BacktestRun } from '@/types/backtesterContracts';

export const strategies = ['SMA crossover', 'Opening Range Breakout'];
export const installedVersion = 2;
export function strategyLabel(name: string, version: number) {
  return version ? name + ' · v' + version : name;
}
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
    version: installedVersion,
    revision: revisions[strategies[0]],
    execution: sampleRisk(),
    source: 'Chart',
    predecessor: '',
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
    execution: riskFromRun(execution),
  };
}
export function startReason(account: Account, bot: Bot) {
  if (bot.revision !== revisions[bot.strategy])
    return 'Revision unavailable. Copy the configuration to choose the current revision.';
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
export type Screen = 'draft' | 'configuration' | 'stop' | 'executions';
export const botFlowKey: InjectionKey<{
  fromChart: () => void;
  inspect: (bot: Bot, screen: 'configuration' | 'start' | 'stop') => void;
  fromRun: (run?: BacktestRun) => void;
}> = Symbol('Bot flow');

export function configurationRows(account: Account, bot: Bot) {
  return [
    ['Bot', bot.name || 'Unnamed Bot'],
    ['Trading Account', account.identity + ' · ' + account.mode],
    ['Instrument', bot.symbol || 'Choose a broker instrument'],
    ['Timeframe', bot.timeframe],
    ['Strategy', strategyLabel(bot.strategy, bot.version)],
    ...bot.parameters.map((p) => [p.label, p.value]),
    ...riskRows(bot.execution),
  ];
}

export function draftIssue(draft: Bot, account: Account) {
  if (!draft.name.trim() || !draft.symbol || !draft.timeframe.trim())
    return 'Choose a name, broker instrument and timeframe.';
  if (account.bots.some((b) => b.name === draft.name.trim()))
    return 'Choose a distinct name for this sample Bot.';
  if (draft.revision !== revisions[draft.strategy])
    return 'Select and review an installed strategy revision.';
  if (draft.parameters.some((p) => !p.value.trim()))
    return 'Complete the strategy parameters.';
  return (
    Object.values(
      riskIssues(draft.execution, strategySources(draft.strategy)),
    )[0] ?? ''
  );
}
