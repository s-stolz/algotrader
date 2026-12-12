import type { BacktestRun } from '@/types/backtesterContracts';
import type { Market } from '@/types/contracts';
import { runName } from '@/views/backtestWorkspaceRuns';
import {
  draftFrom,
  type Account,
  type Catalog,
  type Draft,
} from './botConfiguration';
import { rulesFromRun } from './tradingRules';

export interface RunSource {
  run: BacktestRun;
  backtestName?: string | null;
  market?: Market;
}

export function runSourceLabel({ run, backtestName, market }: RunSource) {
  return [
    backtestName || 'Backtest',
    runName(run),
    run.request.symbols.join(', '),
    market?.source_type === 'custom' ? 'Historical only' : '',
  ]
    .filter(Boolean)
    .join(' · ');
}

export function draftFromRun(
  { run, backtestName, market }: RunSource,
  catalog: Catalog,
  viewed: Account,
): Draft {
  const { strategy, execution, timeframe } = run.request;
  const account =
    market?.source_type === 'broker' && market.broker_provider === 'ctrader'
      ? catalog.accounts.find(
          (a) =>
            a.environment === market.broker_environment &&
            a.account_id === market.broker_account_id,
        )
      : undefined;
  const draft = draftFrom(
    account ?? viewed,
    catalog.strategies,
    timeframe,
    market,
  );
  draft.strategy = catalog.strategies.find(
    (s) =>
      run.request_schema_version === 3 &&
      s.strategy_id === strategy.strategy_id &&
      s.strategy_version === strategy.strategy_version,
  );
  draft.name = [
    backtestName || draft.strategy?.display_name || strategy.strategy_id,
    runName(run),
  ].join(' · ');
  draft.parameters = draft.strategy
    ? ({ ...strategy.parameters } as Draft['parameters'])
    : {};
  const { sizing, stop_loss, take_profit, max_position_quantity } = execution;
  draft.risk = {
    sizing: {
      mode: sizing?.mode ?? 'strategy',
      value: sizing?.value?.toString() ?? null,
      leverage: String(sizing?.leverage ?? 1),
    },
    stop_loss: {
      mode: stop_loss?.mode ?? 'strategy',
      value: stop_loss?.value?.toString() ?? null,
    },
    take_profit: {
      mode: take_profit?.mode ?? 'strategy',
      value: take_profit?.value?.toString() ?? null,
    },
  };
  draft.rules = rulesFromRun({
    ...execution,
    max_position_quantity: max_position_quantity?.toString() ?? null,
  });
  return draft;
}
