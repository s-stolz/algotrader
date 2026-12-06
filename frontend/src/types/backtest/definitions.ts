import {
  type JsonValue,
  isRecord,
  isNonEmptyString,
  isJsonValue,
  isFiniteNumber,
} from '../transportValues';
import {
  type BacktestAllowedDirections,
  type BacktestRequestPayload,
  BACKTEST_ALLOWED_DIRECTIONS_SET,
  isBacktestRequestPayload,
} from './requests';
import {
  type DailyTradingSchedule,
  type DailyScheduleDraft,
  isDailyTradingSchedule,
  isDailyScheduleList,
} from './schedule';

type TimeStepUnit = 'minutes' | 'hours';
export type ParameterRange<Numeric = number> =
  | { start: Numeric; stop: Numeric; step: Numeric }
  | { start: string; stop: string; step: number; unit: TimeStepUnit };

export type ParameterAxis =
  | { mode: 'constant'; value: JsonValue }
  | { mode: 'values'; values: JsonValue[] }
  | ({ mode: 'range' } & ParameterRange);

export interface ParameterDraft {
  mode: 'constant' | 'values' | 'range';
  valuesText: string;
  stringValues?: string[];
  choiceIndexes: number[];
  selectedChoiceValues?: JsonValue[];
  includeNull: boolean;
  rangeStart: number | null;
  rangeStop: number | null;
  rangeStep: number | null;
  timeRange?: {
    start: string | null;
    stop: string | null;
    step: number | null;
    unit: TimeStepUnit;
  };
}

export interface BacktestSelectionsDraft {
  marketIds: number[];
  timeframes: string[];
  allowedDirections: BacktestAllowedDirections[];
  parameters: Record<string, ParameterDraft>;
  dailySchedule: DailyScheduleDraft;
}

export interface BacktestPreviewRequest extends Omit<
  BacktestRequestPayload,
  'symbols' | 'timeframe' | 'exchange' | 'strategy' | 'market_min_move'
> {
  strategy: { strategy_id: string; strategy_version: number };
  markets: number[];
  timeframes: string[];
  parameter_axes: Record<string, ParameterAxis>;
  allowed_directions: BacktestAllowedDirections[];
  daily_schedules?: DailyTradingSchedule[];
}

export interface BacktestPreviewIssue {
  code: string;
  fields: string[];
  message: string;
}

export interface BacktestPreviewCandidate {
  candidate_ordinal: number;
  market: {
    symbol_id: number;
    symbol: string;
    exchange: string;
    min_move?: number;
  };
  timeframe: string;
  parameters: Record<string, JsonValue>;
  allowed_directions: BacktestAllowedDirections;
  daily_schedule?: DailyTradingSchedule;
  status: 'ready' | 'excluded';
  run_ordinal?: number;
  request?: BacktestRequestPayload;
  issues?: BacktestPreviewIssue[];
}

export interface BacktestPreview {
  max_backtest_candidate_count: number;
  normalized_selections: {
    markets: BacktestPreviewCandidate['market'][];
    timeframes: string[];
    parameters: Record<
      string,
      {
        mode: string;
        values: JsonValue[];
        range?: ParameterRange<number | string>;
      }
    >;
    allowed_directions: BacktestAllowedDirections[];
    daily_schedules?: DailyTradingSchedule[];
  };
  raw_count: number;
  ready_count: number;
  excluded_count: number;
  candidates: BacktestPreviewCandidate[];
}

function isRangeNumber(value: unknown): value is number | string {
  return (
    isFiniteNumber(value) ||
    (typeof value === 'string' &&
      value.trim() !== '' &&
      Number.isFinite(Number(value)))
  );
}

function isClockMinute(value: unknown): value is string {
  return typeof value === 'string' && /^(?:[01]\d|2[0-3]):[0-5]\d$/.test(value);
}

function isParameterRange(
  value: unknown,
): value is ParameterRange<number | string> {
  if (!isRecord(value)) return false;
  const { start, stop, step } = value;
  if ('unit' in value) {
    return (
      (value.unit === 'hours' || value.unit === 'minutes') &&
      isClockMinute(start) &&
      isClockMinute(stop) &&
      isFiniteNumber(step) &&
      Number.isInteger(step) &&
      step > 0
    );
  }
  return (
    isRangeNumber(start) &&
    isRangeNumber(stop) &&
    isRangeNumber(step) &&
    Number(start) <= Number(stop) &&
    Number(step) > 0
  );
}

export function isSavedParameterAxis(axis: unknown): boolean {
  if (
    !isRecord(axis) ||
    !Array.isArray(axis.values) ||
    axis.values.length === 0 ||
    !axis.values.every(isJsonValue)
  )
    return false;
  if (axis.mode === 'range') return isParameterRange(axis.range);
  return (
    (axis.mode === 'constant' ||
      axis.mode === 'values' ||
      axis.mode === 'default') &&
    !('range' in axis)
  );
}

export function isBacktestPreview(value: unknown): value is BacktestPreview {
  if (
    !isRecord(value) ||
    !Number.isInteger(value.max_backtest_candidate_count) ||
    !Number.isInteger(value.raw_count) ||
    !Number.isInteger(value.ready_count) ||
    !Number.isInteger(value.excluded_count) ||
    !isRecord(value.normalized_selections) ||
    (value.normalized_selections.daily_schedules !== undefined &&
      !isDailyScheduleList(value.normalized_selections.daily_schedules)) ||
    !Array.isArray(value.normalized_selections.markets) ||
    !value.normalized_selections.markets.every(isBacktestMarket) ||
    !Array.isArray(value.normalized_selections.timeframes) ||
    !value.normalized_selections.timeframes.every(isNonEmptyString) ||
    !isRecord(value.normalized_selections.parameters) ||
    !Object.values(value.normalized_selections.parameters).every(
      isSavedParameterAxis,
    ) ||
    !Array.isArray(value.normalized_selections.allowed_directions) ||
    !value.normalized_selections.allowed_directions.every(
      (direction: unknown) =>
        typeof direction === 'string' &&
        BACKTEST_ALLOWED_DIRECTIONS_SET.has(direction),
    ) ||
    !Array.isArray(value.candidates) ||
    value.candidates.length !== value.raw_count ||
    (value.max_backtest_candidate_count as number) <= 0 ||
    (value.raw_count as number) <= 0 ||
    (value.raw_count as number) >
      (value.max_backtest_candidate_count as number) ||
    (value.ready_count as number) <= 0 ||
    (value.ready_count as number) + (value.excluded_count as number) !==
      value.raw_count
  )
    return false;
  let ready = 0;
  return (
    value.candidates.every((row: unknown, index: number) => {
      if (
        !isRecord(row) ||
        (row.daily_schedule !== undefined &&
          !isDailyTradingSchedule(row.daily_schedule)) ||
        row.candidate_ordinal !== index ||
        !isBacktestMarket(row.market) ||
        !isNonEmptyString(row.timeframe) ||
        !isRecord(row.parameters) ||
        !Object.values(row.parameters).every(isJsonValue) ||
        typeof row.allowed_directions !== 'string' ||
        !BACKTEST_ALLOWED_DIRECTIONS_SET.has(row.allowed_directions)
      )
        return false;
      if (row.status === 'ready') {
        return (
          row.run_ordinal === ready++ && isBacktestRequestPayload(row.request)
        );
      }
      return (
        row.status === 'excluded' &&
        Array.isArray(row.issues) &&
        row.issues.length > 0 &&
        row.issues.every(
          (issue: unknown) =>
            isRecord(issue) &&
            isNonEmptyString(issue.code) &&
            isNonEmptyString(issue.message) &&
            Array.isArray(issue.fields) &&
            issue.fields.every(isNonEmptyString),
        )
      );
    }) && ready === value.ready_count
  );
}

export function isBacktestMarket(
  value: unknown,
): value is BacktestPreviewCandidate['market'] {
  return (
    isRecord(value) &&
    Number.isInteger(value.symbol_id) &&
    isNonEmptyString(value.symbol) &&
    isNonEmptyString(value.exchange) &&
    (value.min_move === undefined ||
      (isFiniteNumber(value.min_move) && value.min_move > 0))
  );
}
