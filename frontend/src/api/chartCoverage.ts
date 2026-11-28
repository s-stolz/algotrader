import type { ChartSessionKey } from '@/components/Chart/chartSessionIdentity';
import type { CoverageInterval } from '@/components/Chart/chartCoverage';
import { timeframeToMinutes } from '@/utils/timeframes';
import { fetchCandles } from './candleClient';
import type { ChartCandle } from '@/types/contracts';

import { isRecord } from '@/types/transportValues';
import { parseJsonResponse, withQuery } from './http';

export async function checkChartRecovery(
  key: ChartSessionKey,
  interval: CoverageInterval,
  signal: AbortSignal,
) {
  const status = await parseJsonResponse(
    await fetch(
      withQuery(`/api/ingestion/chart-coverage/${key.market_id}`, {
        start_ms: interval.startMs,
        end_ms: interval.endMs,
      }),
      { signal },
    ),
    'Could not read recovery status',
  );
  if (!isRecord(status) || typeof status.recovering !== 'boolean')
    throw new Error('Invalid recovery status');
  if (status.recovering) throw new Error('History recovery in progress');
}

export async function readChartCoverage(
  key: ChartSessionKey,
  interval: CoverageInterval,
  signal: AbortSignal,
) {
  await checkChartRecovery(key, interval, signal);
  const step = timeframeToMinutes(key.timeframe) * 60000;
  const candles: ChartCandle[] = [];
  let startMs = interval.startMs;
  while (startMs < interval.endMs) {
    const rows = await fetchCandles(
      key.symbol,
      key.timeframe,
      {
        fromStart: true,
        limit: 500,
        marketId: key.market_id,
        exchange: key.exchange,
        startMs,
        endMs: interval.endMs,
      },
      signal,
    );
    candles.push(...rows);
    if (rows.length < 500) break;
    startMs = rows[rows.length - 1].timestamp_ms + step;
  }
  return candles;
}
