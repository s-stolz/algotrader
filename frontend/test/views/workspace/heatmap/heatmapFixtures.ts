import {
  backtest,
  member,
} from '../../../components/Backtest/backtestOverviewFixtures';
import type { BacktestRun } from '@/types/backtesterContracts';
export function savedHeatmap() {
  const accepted = structuredClone(backtest);
  const runs: BacktestRun[] = [member(0), member(1), member(2)];
  accepted.status = 'completed';
  accepted.completed_at_ms = 1_780_000_002_000;
  accepted.accepted_definition.shared_request.end_ms = 1_714_608_000_000;
  accepted.excluded_count = 9;
  accepted.executed_count = 3;
  accepted.strategy_metadata.parameters = [
    { name: 'fast', type: 'int', nullable: true, required: true },
    { name: 'slow', type: 'float', nullable: false, required: true },
    { name: 'choice', type: 'str', nullable: false, required: true },
  ];
  accepted.accepted_definition.normalized_selections.parameters = {
    fast: { mode: 'values', values: [10, null, 1] },
    slow: { mode: 'values', values: [20, 70] },
    choice: { mode: 'values', values: ['1', 'two'] },
  };
  accepted.raw_count = 12;
  accepted.member_count = accepted.total_count = accepted.settled_count = 3;
  accepted.outcome_counts = {
    queued: 0,
    running: 0,
    cancelling: 0,
    succeeded: 3,
    failed: 0,
    cancelled: 0,
  };
  runs.forEach((run, index) => {
    run.status = 'succeeded';
    run.request.strategy.parameters = {
      fast: index === 0 ? 10 : index === 1 ? 1 : null,
      slow: index === 2 ? 70 : 20,
      choice: index === 2 ? 'two' : '1',
    };
    run.metrics = {
      profit_factor: index === 0 ? 'infinity' : index === 1 ? 0 : null,
      total_return_pct: [-10.12345, 0, 1000][index],
      max_drawdown_pct: -index,
      ending_equity: 10000 + index,
    };
  });
  return { accepted, runs };
}

export function savedOpeningRangeHeatmap() {
  const { accepted } = savedHeatmap();
  const strategy = {
    strategy_id: 'opening_range_breakout',
    strategy_version: 2,
  };
  const market = accepted.accepted_definition.normalized_selections.markets[0];
  market.min_move = 0.00001;
  Object.assign(accepted, strategy);
  accepted.strategy_metadata = {
    ...strategy,
    display_name: 'Opening Range Breakout',
    execution_mode: 'orders',
    parameters: [
      ['start_time', 'Range start (UTC)'],
      ['end_time', 'Range end (UTC)'],
      ['close_time', 'Session cutoff (UTC)'],
    ].map(([name, display_name]) => ({
      name,
      display_name,
      type: 'str',
      input_format: 'time',
      nullable: false,
      required: true,
    })),
  };
  accepted.accepted_definition.normalized_selections.parameters = {
    start_time: { mode: 'values', values: ['10:00', '09:30'] },
    end_time: { mode: 'values', values: ['10:30', '09:45'] },
    close_time: { mode: 'values', values: ['10:15', '00:00'] },
  };
  const runs = [
    ['10:00', '10:30', '00:00'],
    ['09:30', '10:30', '00:00'],
    ['09:30', '09:45', '10:15'],
    ['09:30', '09:45', '00:00'],
  ].map(([start_time, end_time, close_time], index) => {
    const run = member(index);
    run.request.execution.execution_mode = 'orders';
    run.request.execution.candle_quote = 'mid';
    run.request.execution.spread = 0;
    run.request.market_min_move = market.min_move;
    run.request.run_metadata = null;
    run.request.strategy = {
      ...strategy,
      parameters: { start_time, end_time, close_time },
    };
    run.status = 'succeeded';
    run.metrics = { total_return_pct: index + 1, profit_factor: null };
    return run;
  });
  accepted.raw_count = 8;
  accepted.excluded_count = 4;
  accepted.total_count =
    accepted.member_count =
    accepted.settled_count =
    accepted.executed_count =
    accepted.outcome_counts.succeeded =
      runs.length;
  return { accepted, runs };
}
