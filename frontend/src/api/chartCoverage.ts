import { isRecord } from '@/types/transportValues';
import type { ChartSessionKey } from '@/components/Chart/chartSessionIdentity';
import type { CoverageInterval } from '@/components/Chart/chartCoverage';
import { timeframeToMinutes } from '@/utils/timeframes';
import { fetchCandles } from './candleClient';
import { parseJsonResponse, withQuery } from './http';
import type { ChartCandle } from '@/types/contracts';

export async function readChartCoverage(
  key: ChartSessionKey,
  interval: CoverageInterval,
  signal: AbortSignal,
) {
  const step = timeframeToMinutes(key.timeframe) * 60000;
  const page = async () => {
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
  };
  if (step === 60000) {
    const stored = await page();
    if (stored.length === (interval.endMs - interval.startMs) / step)
      return stored;
  }
  // An aggregate row alone cannot prove its constituent minutes reached storage.
  // A sparse DB page can mean either ingestion lag or a genuine market closure.
  const day = 1440 * 60000;
  for (let start = interval.startMs; start < interval.endMs; start += day) {
    const end = Math.min(start + day, interval.endMs);
    const confirmation = await parseJsonResponse(
      await fetch(
        withQuery(`/api/ingestion/chart-coverage/${key.market_id}`, {
          start_ms: start,
          end_ms: end,
        }),
        { method: 'POST', signal },
      ),
      'Could not verify chart history',
    );
    if (
      !isRecord(confirmation) ||
      confirmation.start_ms !== start ||
      confirmation.end_ms !== end
    )
      throw new Error('Incomplete chart history confirmation');
  }
  return page();
}
