import { CoverageRetry } from '@/utils/chart/coverageRetry';
import type {
  IndicatorDataPoint,
  IndicatorUpdateMessage,
} from '@/types/contracts';
import { checkChartRecovery } from '@/api/chartCoverage';
import { requestIndicator } from '@/api/indicatorClient';
import { timeframeToMinutes } from '@/utils/timeframes';
import {
  mergeRecoveredIndicatorData,
  replaceIndicatorData,
} from './historyData';
import type { IndicatorLiveSubscription, StoreIndicator } from './types';
import { resolveIndicatorInputs } from './marketSource';

// Own outstanding reads for the lifetime of one indicator subscription.
export class IndicatorLiveCoverage {
  private controller = new AbortController();
  private readonly retry = new CoverageRetry();
  private pending?: { start: number; end: number };
  private active?: {
    start: number;
    end: number;
    replays: Map<number, IndicatorDataPoint>;
  };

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
    if (!this.pending || this.active || this.retry.scheduled) return;
    const { start, end } = this.pending;
    this.pending = undefined;
    const replays = new Map<number, IndicatorDataPoint>();
    this.active = { start, end, replays };
    const { signal } = this.controller;
    try {
      const { indicatorId, parameters, symbol, timeframe, exchange } =
        this.subscription;
      const inputs = this.indicator.info.inputs;
      const markets = inputs.length
        ? resolveIndicatorInputs(this.subscription.market_id, inputs)
        : [{ symbol, market_id: this.subscription.market_id, exchange }];
      await Promise.all(
        markets.map((market) =>
          checkChartRecovery(
            { ...market, timeframe },
            { startMs: start, endMs: end },
            signal,
          ),
        ),
      );
      const response = await requestIndicator(
        indicatorId,
        {
          symbol,
          timeframe,
          market_id: this.subscription.market_id,
          exchange: markets[0].exchange,
          startMs: start,
          endMs: end,
        },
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
      this.retry.reset();
    } catch {
      if (!signal.aborted) {
        this.recover(start, end);
        this.retry.schedule(() => void this.load());
      }
    } finally {
      this.active = undefined;
    }
    if (
      !signal.aborted &&
      !this.retry.scheduled &&
      this.indicator.coveredThrough != null
    )
      void this.load();
  }

  private nextStart() {
    return this.pending?.start;
  }

  stop() {
    this.controller.abort();
    this.retry.reset();
    this.indicator.coveredThrough = undefined;
  }
}
