import { isCandle, type Candle } from './candleContracts';
import { isFiniteNumber, isRecord } from './transportValues';

interface SnapshotIdentity {
  generation: string;
  market_id: number;
  symbol: string;
  timeframe: string;
  cursor: string;
}

export type ChartSnapshot =
  | (SnapshotIdentity & { type: 'candleSnapshot'; points: Candle[] })
  | (SnapshotIdentity & {
      type: 'indicatorSnapshot';
      clientIndicatorId: string;
      streamId: string;
      points: {
        timestamp_ms: number;
        replay?: boolean;
        values: Record<string, number | null>;
      }[];
    });

export function isChartSnapshot(value: unknown): value is ChartSnapshot {
  if (
    !isRecord(value) ||
    typeof value.generation !== 'string' ||
    !value.generation ||
    !Number.isInteger(value.market_id) ||
    Number(value.market_id) < 1 ||
    typeof value.timeframe !== 'string' ||
    typeof value.symbol !== 'string' ||
    typeof value.cursor !== 'string' ||
    !/^\d+-\d+$/.test(value.cursor) ||
    !Array.isArray(value.points) ||
    value.points.length > 2 ||
    (value.points.length === 2 &&
      !(value.points[0]?.timestamp_ms < value.points[1]?.timestamp_ms))
  )
    return false;
  if (value.type === 'candleSnapshot') return value.points.every(isCandle);
  return (
    value.type === 'indicatorSnapshot' &&
    typeof value.clientIndicatorId === 'string' &&
    typeof value.streamId === 'string' &&
    value.points.every(
      (p) =>
        isRecord(p) &&
        isFiniteNumber(p.timestamp_ms) &&
        p.timestamp_ms > 0 &&
        (p.replay === undefined || typeof p.replay === 'boolean') &&
        isRecord(p.values) &&
        Object.values(p.values).every((v) => v === null || isFiniteNumber(v)),
    )
  );
}
