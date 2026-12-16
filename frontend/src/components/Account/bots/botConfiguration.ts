import type {
  StrategyCatalogEntry,
  StrategyParameterSchema,
} from '@/types/backtest/requests';
import type { Market } from '@/types/contracts';
import type { RiskSettings } from '@/views/creation/setup/strategySources';
import { defaults } from '@/views/creation/creationParameters';
import { defaultRisk } from './botRisk';
import { rulesFromRun, type TradingRules } from './tradingRules';

export interface Account {
  account_id: string;
  environment: string;
  broker_name: string;
  mode: string;
}
export interface Catalog {
  accounts: Account[];
  strategies: StrategyCatalogEntry[];
}
export interface Instrument {
  id: string;
  symbol: string;
}
type Risk = Required<RiskSettings<string>>;
type Execution = Risk & {
  allowed_directions: TradingRules['directions'];
  max_entries_per_day: number | null;
  max_position_quantity: string | null;
  daily_schedule: TradingRules['schedule'];
};
export interface BotExecution {
  retain_entries?: boolean;
  trades?: {
    command_id: string;
    boundary_ms: number;
    side: string;
    status: string;
    reason?: string;
    quantity: string;
    close_id?: string;
    equity?: string;
    currency?: string;
    valuation_ms?: number;
    order_id?: string;
    oco_group?: string;
    remaining?: string;
    resting?: {
      action: 'submit' | 'update' | 'cancel' | 'protect';
      kind?: 'LIMIT' | 'STOP';
      price?: string;
      target?: string;
      remaining?: string;
      expiry?: number;
    };
    fills: {
      deal_id: string;
      position_id: string;
      order_id: string;
      quantity: string;
      price: string;
      time: number;
    }[];
  }[];
  execution_id: number;
  started_ms: number;
  start_reason: string;
  ended_ms: number | null;
  end_reason: string | null;
}
interface Source {
  market_id: number;
  instrument_id: string;
  timeframe: string;
}
export interface Bot {
  demo_orders?: boolean;
  live_orders?: boolean;
  netted_verified?: boolean;
  start_restriction?: string;
  managed_positions?: string[];
  open_positions?: { id: string; side: string; quantity: string }[];
  required_inputs?: string[];
  history?: BotExecution[];
  reason?: string;
  unplaced_exit?: string;
  id: number;
  name: string;
  instrument_id: string;
  configuration: {
    inputs?: Record<string, Source>;
    symbol: string;
    timeframe: string;
    additional_inputs?: string[];
    strategy_id: string;
    strategy_version: number;
    execution_mode?: string;
    display_name: string;
    parameter_labels?: Record<string, string>;
    parameters: ReturnType<typeof defaults>;
    execution: Execution;
  };
}
export function running(bot: Bot) {
  return bot.history?.[0]?.ended_ms === null;
}

export function confirmedStart(bot: Bot, requestId: string) {
  return {
    request_id: requestId,
    demo_orders: bot.demo_orders,
    live_orders: bot.live_orders,
  };
}

export function accountKey(a: Account) {
  return a.environment + '/' + a.account_id;
}
export function identity(a: Account) {
  return [a.broker_name, a.account_id, a.environment].join(' · ');
}
export function parameterLabel(
  key: string,
  strategy: string,
  parameter?: StrategyParameterSchema,
) {
  if (strategy === 'sma_crossover' && key === 'fast_window') return 'Fast SMA';
  if (strategy === 'sma_crossover' && key === 'slow_window') return 'Slow SMA';
  return parameter?.display_name ?? key;
}
export async function botRequest<T>(
  path: string,
  body?: unknown,
  method = body ? 'POST' : 'GET',
): Promise<T> {
  const response = await fetch('/api/live/bots/' + path, {
    method,
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!response.ok) {
    const detail = (await response.json().catch(() => null))?.detail;
    throw new Error(
      typeof detail === 'string'
        ? detail
        : 'Unable to load or save this Bot. Check the account and configuration.',
    );
  }
  return response.json();
}
export function draftFrom(
  account: Account,
  strategies: StrategyCatalogEntry[],
  timeframe: string,
  market?: Market,
  original?: Bot,
) {
  const saved = original?.configuration;
  const strategy = saved
    ? strategies.find(
        (s) =>
          s.strategy_id === saved.strategy_id &&
          s.strategy_version === saved.strategy_version,
      )
    : (strategies.find((s) => s.strategy_id === 'sma_crossover') ??
      strategies[0]);
  const compatible =
    market?.source_type === 'broker' &&
    market.broker_provider === 'ctrader' &&
    market.broker_environment === account.environment &&
    market.broker_account_id === account.account_id &&
    Number.isSafeInteger(market.broker_symbol_id);
  const execution = saved?.execution;
  const risk: Risk = execution
    ? {
        sizing: { ...execution.sizing },
        stop_loss: { ...execution.stop_loss },
        take_profit: { ...execution.take_profit },
      }
    : initialRisk(strategy);
  return {
    account,
    inputs: Object.fromEntries(
      Object.entries(saved?.inputs ?? {}).map(([name, value]) => [
        name,
        { ...value },
      ]),
    ),
    instrument_id:
      original?.instrument_id ??
      (compatible ? String(market.broker_symbol_id) : ''),
    name: original ? original.name + ' copy' : '',
    timeframe: saved?.timeframe ?? timeframe,
    strategy,
    unavailable:
      saved && !strategy
        ? saved.display_name + ' · v' + saved.strategy_version
        : '',
    parameters: saved
      ? { ...(strategy ? defaults(strategy) : {}), ...saved.parameters }
      : strategy
        ? defaults(strategy)
        : {},
    risk,
    rules: rulesFromRun(execution ?? { allowed_directions: 'long_and_short' }),
  };
}
export type Draft = ReturnType<typeof draftFrom>;
export function initialRisk(strategy?: StrategyCatalogEntry) {
  const risk = defaultRisk();
  if (strategy?.strategy_id === 'rsi_momentum') {
    risk.stop_loss = { mode: 'strategy', value: null };
    risk.take_profit = { mode: 'strategy', value: null };
  }
  return risk;
}
export function activeParameter(d: Draft, p: StrategyParameterSchema) {
  if (
    d.strategy?.strategy_id === 'rsi_momentum' &&
    p.name === 'atr_stop_multiple'
  )
    return (
      d.risk.stop_loss.mode === 'strategy' ||
      d.risk.take_profit.mode === 'strategy'
    );
  return !p.purpose || d.risk[p.purpose].mode === 'strategy';
}
export function submission(d: Draft) {
  const { risk, rules, strategy } = d;
  const parameters = Object.fromEntries(
    (strategy?.parameters ?? [])
      .filter((p) => activeParameter(d, p))
      .map((p) => [p.name, d.parameters[p.name]]),
  );
  return {
    name: d.name.trim(),
    inputs: d.inputs,
    instrument_id: d.instrument_id,
    timeframe: d.timeframe,
    strategy_id: strategy?.strategy_id,
    strategy_version: strategy?.strategy_version,
    parameters,
    execution: {
      ...risk,
      allowed_directions: rules.directions,
      max_entries_per_day: rules.entryLimit,
      max_position_quantity: rules.maxQuantity,
      daily_schedule: rules.schedule,
    },
  };
}

export function botWarnings(bot: Bot, restriction: string) {
  if (restriction) return [{ label: 'Start blocked', detail: restriction }];
  const warnings = [];
  if (bot.history?.[0]?.ended_ms === null && bot.unplaced_exit) {
    warnings.push({ label: 'Exit not placed', detail: bot.unplaced_exit });
  }
  if (bot.reason) {
    const recording =
      bot.reason === 'Recording targets' || bot.reason === 'Recording orders';
    warnings.push({
      label: recording ? 'Recording' : 'Waiting',
      detail: bot.reason,
    });
  }
  return warnings;
}
