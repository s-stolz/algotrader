import { CoverageRetry } from '@/utils/chart/coverageRetry';
import type { CandleUpdateMessage, ChartCandle } from '@/types/contracts';
import { timeframeToMinutes } from '@/utils/timeframes';
import type { ChartSessionKey } from './chartSessionIdentity';
import type { ChartRecoveryAdapter } from './chartRecovery';

export interface CoverageInterval {
  startMs: number;
  endMs: number;
}

export interface ChartCoverageAdapter {
  read(
    key: ChartSessionKey,
    interval: CoverageInterval,
    signal: AbortSignal,
  ): Promise<ChartCandle[]>;
  limitIndicators(timestamp: number | null): void;
}

// Both HTTP history and the first live snapshot can arrive first. Only the
// handoff and subsequent jumps are candidates for repair (weekends included).
export class ChartCoverage {
  private latest: number | null = null;
  private firstLive: number | null = null;
  private gaps: {
    interval: CoverageInterval;
    live: Map<number, CandleUpdateMessage>;
  }[] = [];
  private lastObservation?: CandleUpdateMessage;
  private running = false;
  private loaded = false;
  private readonly retry = new CoverageRetry();
  private readonly controller = new AbortController();
  private readonly step: number;

  constructor(
    private key: ChartSessionKey,
    private adapter: ChartRecoveryAdapter,
    private coverage: ChartCoverageAdapter,
  ) {
    this.step = timeframeToMinutes(key.timeframe) * 60_000;
  }

  history(last: number | null) {
    this.loaded = true;
    void this.repair();
    if (last === null) return;
    if (this.firstLive !== null) this.check(last, this.firstLive);
    this.latest = Math.max(this.latest ?? last, last);
  }

  reconnect(startMs: number, now: number) {
    this.lastObservation = undefined;
    const endMs = startMs + Math.floor((now - startMs) / this.step) * this.step;
    this.check(startMs, endMs, true);
  }

  record(message: CandleUpdateMessage) {
    const time = message.timestamp_ms;
    const resuming = Boolean(message.snapshotStart && this.firstLive !== null);
    this.firstLive ??= time;
    if (this.latest !== null) this.check(this.latest, time, resuming);
    if (this.step > 60_000) {
      this.lastObservation = message;
      for (const { interval, live } of this.gaps) {
        if (interval.startMs <= time && time < interval.endMs)
          live.set(time, message);
      }
    }
    this.latest = Math.max(this.latest ?? time, time);
  }

  private check(previous: number, next: number, resuming = false) {
    if (next <= previous || (!resuming && next <= previous + this.step)) return;
    const live = new Map<number, CandleUpdateMessage>();
    if (this.lastObservation?.timestamp_ms === previous && !resuming)
      live.set(previous, this.lastObservation);
    this.gaps.push({ interval: { startMs: previous, endMs: next }, live });
    this.coverage.limitIndicators(
      Math.min(...this.gaps.map((gap) => gap.interval.startMs)),
    );
    void this.repair();
  }

  private async repair() {
    if (
      !this.loaded ||
      this.running ||
      this.retry.scheduled ||
      !this.gaps.length
    )
      return;
    this.running = true;
    const { signal } = this.controller;
    try {
      while (this.gaps.length) {
        const { interval: gap, live } = this.gaps[0];
        const candles = await this.coverage.read(this.key, gap, signal);
        signal.throwIfAborted();
        this.adapter.merge(candles, [...live.values()]);
        await this.adapter.recoverIndicators(
          { ...this.key, ...gap },
          () => !signal.aborted,
          signal,
        );
        signal.throwIfAborted();
        this.gaps.shift();
        this.retry.reset();
        this.coverage.limitIndicators(
          this.gaps.length
            ? Math.min(...this.gaps.map((item) => item.interval.startMs))
            : null,
        );
      }
    } catch {
      if (!signal.aborted) {
        this.retry.schedule(() => void this.repair());
      }
    } finally {
      this.running = false;
    }
  }

  stop() {
    this.controller.abort();
    this.retry.reset();
    this.coverage.limitIndicators(null);
  }
}
