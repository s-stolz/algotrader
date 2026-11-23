import type {
  IndicatorDataPoint,
  IndicatorUpdateMessage,
} from '@/types/contracts';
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
  private pending?: { start: number; end: number };
  private active?: {
    start: number;
    end: number;
    replays: Map<number, IndicatorDataPoint>;
  };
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
    this.recover(last, time);
  }

  recover(start: number, end: number) {
    this.pending = {
      start: Math.min(start, this.pending?.start ?? start),
      end: Math.max(end, this.pending?.end ?? end),
    };
    this.indicator.coveredThrough = Math.min(
      this.indicator.coveredThrough ?? start,
      start,
    );
    void this.load();
  }

  recordReplay(message: IndicatorUpdateMessage) {
    if (
      this.active &&
      message.timestamp_ms >= this.active.start &&
      message.timestamp_ms < this.active.end
    )
      this.active.replays.set(message.timestamp_ms, {
        timestamp_ms: message.timestamp_ms,
        ...message.values,
      });
  }

  private async load() {
    if (!this.pending || this.active || this.timer) return;
    const { start, end } = this.pending;
    this.pending = undefined;
    const replays = new Map<number, IndicatorDataPoint>();
    this.active = { start, end, replays };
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
          [...replays.values()],
        ),
      );
      this.indicator.coveredThrough = this.nextStart();
      this.delay = 500;
    } catch {
      if (!signal.aborted) {
        this.recover(start, end);
        this.timer = setTimeout(() => {
          this.timer = undefined;
          void this.load();
        }, this.delay);
        this.delay = Math.min(this.delay * 2, 30000);
      }
    } finally {
      this.active = undefined;
    }
    if (!signal.aborted && !this.timer && this.indicator.coveredThrough != null)
      void this.load();
  }

  private nextStart() {
    return this.pending?.start;
  }

  stop() {
    this.controller.abort();
    clearTimeout(this.timer);
    this.indicator.coveredThrough = undefined;
  }
}
