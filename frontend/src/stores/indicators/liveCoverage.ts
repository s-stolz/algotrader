import { readChartCoverage } from '@/api/chartCoverage';
import { requestIndicator } from '@/api/indicatorClient';
import { timeframeToMinutes } from '@/utils/timeframes';
import {
  mergeRecoveredIndicatorData,
  replaceIndicatorData,
} from './historyData';
import type { IndicatorLiveSubscription, StoreIndicator } from './types';

// Own outstanding reads for the lifetime of one indicator subscription.
export class IndicatorLiveCoverage {
  private controller = new AbortController();
  private timer?: ReturnType<typeof setTimeout>;
  private through = 0;
  private running = false;
  private delay = 500;

  constructor(
    private indicator: StoreIndicator,
    private subscription: IndicatorLiveSubscription,
    private historyEndMs?: number | null,
  ) {}

  observe(time: number) {
    const step = timeframeToMinutes(this.subscription.timeframe) * 60000;
    const last =
      this.indicator.data.at(-1)?.timestamp_ms ??
      (this.historyEndMs == null ? undefined : this.historyEndMs - step);
    if (last === undefined || time <= last + step) return;
    this.indicator.coveredThrough ??= last;
    this.through = Math.max(this.through, time);
    void this.load();
  }

  private async load() {
    const start = this.indicator.coveredThrough;
    if (start == null || this.running || this.timer) return;
    this.running = true;
    const end = this.through;
    const { signal } = this.controller;
    try {
      const { indicatorId, parameters, symbol, timeframe, exchange } =
        this.subscription;
      await readChartCoverage(
        { market_id: this.subscription.market_id, symbol, timeframe, exchange },
        { startMs: start, endMs: end },
        signal,
      );
      const response = await requestIndicator(
        indicatorId,
        { symbol, timeframe, exchange, startMs: start, endMs: end },
        { parameters },
        signal,
      );
      signal.throwIfAborted();
      replaceIndicatorData(
        this.indicator,
        mergeRecoveredIndicatorData(
          this.indicator.data,
          response.data.indicator_data,
          [],
        ),
      );
      this.indicator.coveredThrough = this.through > end ? end : undefined;
      this.delay = 500;
    } catch {
      if (!signal.aborted) {
        this.timer = setTimeout(() => {
          this.timer = undefined;
          void this.load();
        }, this.delay);
        this.delay = Math.min(this.delay * 2, 30000);
      }
    } finally {
      this.running = false;
    }
    if (!signal.aborted && !this.timer && this.indicator.coveredThrough != null)
      void this.load();
  }

  stop() {
    this.controller.abort();
    clearTimeout(this.timer);
    this.indicator.coveredThrough = undefined;
  }
}
