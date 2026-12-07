import { rulesFromRun, rulesIssue, rulesRows } from './tradingRules';
import { riskIssues } from '@/views/creation/setup/riskSettings';
import { riskFromRun, riskRows, sampleRisk, strategySources } from './botRisk';
import type { InjectionKey } from 'vue';
import type { Account, Bot, BotParameter } from '../accounts';
import { hasUnsettledBotInstrumentCommand } from '../commands';
import type { BacktestRun } from '@/types/backtesterContracts';

import {
  demoStrategies as strategies,
  demoRevisions as revisions,
  registration,
  installedRevision,
  revisionFor,
  parametersFromRun,
} from './strategyCatalog';

export const installedVersion = 2;
export function strategyLabel(name: string, version: number) {
  const label = registration(name)?.display_name ?? name;
  return version ? label + ' · v' + version : label;
}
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
    tradingRules: null,
    source: 'Chart',
    predecessor: '',
    parameters: defaults(strategies[0]),
    running: false,
    waiting: false,
    run: 0,
    history: [],
  };
}
export function runDraft(run?: BacktestRun, backtestName?: string): Bot {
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
  const { strategy, execution, timeframe, symbols } = run.request;
  const entry = registration(strategy.strategy_id);
  const version = strategy.strategy_version ?? 0;
  const exact = entry?.strategy_version === version ? entry : undefined;
  const label = 'Run #' + (run.run_ordinal + 1);
  return {
    ...draft,
    name:
      (backtestName || entry?.display_name || strategy.strategy_id) +
      ' · ' +
      label,
    timeframe,
    strategy: strategy.strategy_id,
    version,
    revision: revisionFor(strategy.strategy_id, version),
    source:
      (backtestName || 'Backtest') + ' · ' + label + ' · ' + symbols.join(', '),
    parameters: parametersFromRun(strategy.parameters, exact),
    execution: riskFromRun(execution),
    tradingRules: rulesFromRun(execution),
  };
}
export function startReason(account: Account, bot: Bot) {
  if (bot.revision !== installedRevision(bot.strategy))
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
export type Screen = 'draft' | 'configuration' | 'stop';
export const botFlowKey: InjectionKey<{
  fromChart: () => void;
  inspect: (bot: Bot, screen: 'configuration' | 'start' | 'stop') => void;
  fromRun: (run?: BacktestRun, backtestName?: string) => void;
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
    ...(bot.tradingRules ? rulesRows(bot.tradingRules) : []),
  ];
}

export function draftIssue(draft: Bot, account: Account) {
  if (!draft.name.trim() || !draft.symbol || !draft.timeframe.trim())
    return 'Choose a name, broker instrument and timeframe.';
  if (account.bots.some((b) => b.name === draft.name.trim()))
    return 'Choose a distinct name for this sample Bot.';
  if (draft.revision !== installedRevision(draft.strategy))
    return 'Select and review an installed strategy revision.';
  if (draft.parameters.some((p) => !p.value.trim()))
    return 'Complete the strategy parameters.';
  return (
    (draft.tradingRules && rulesIssue(draft.tradingRules)) ??
    Object.values(
      riskIssues(draft.execution, strategySources(draft.strategy)),
    )[0] ??
    ''
  );
}
