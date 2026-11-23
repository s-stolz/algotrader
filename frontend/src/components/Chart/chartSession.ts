import { latestCandleHistory } from './latestCandleHistory';
import { timeframeToMinutes } from '@/utils/timeframes';
import { ChartOlderHistory } from './chartOlderHistory';
import {
  createHistoryRecovery,
  type TradeHistory,
  type ChartSessionOlderHistorySignal,
} from './trade-navigation/tradeHistory';
import type { ChartRecovery, ChartRecoveryAdapter } from './chartRecovery';
import {
  toChartCandle,
  type CandleUpdateMessage,
  type ChartCandle,
} from '@/types/contracts';

import {
  normalizeSessionKey,
  cloneSessionKey,
  sessionKeysEqual,
  candleMatchesSession,
  type ChartSessionKey,
  type ChartSessionKeyInput,
} from './chartSessionIdentity';
export type {
  ChartSessionKey,
  ChartSessionKeyInput,
} from './chartSessionIdentity';

export type ChartSessionCandleHandler = (message: CandleUpdateMessage) => void;
export type ChartSessionLiveCandleReceiver = (
  message: CandleUpdateMessage,
  key: ChartSessionKey,
) => void;

export type ChartSessionSubscriptionOperation = 'subscribe' | 'unsubscribe';

const LIVE_TAIL_BUFFER_CAP = 3;

export type { ChartSessionOlderHistorySignal } from './trade-navigation/tradeHistory';

export interface ChartSessionSubscriptionsAdapter {
  recovery: ChartRecoveryAdapter;
  tradeHistory?: TradeHistory;
  preparePreview?(): void;
  hasCandle?(timestamp: number): boolean;
  subscribeCandles(
    key: ChartSessionKey,
    generation?: string,
  ): Promise<void> | void;
  unsubscribeCandles(key: ChartSessionKey): Promise<void> | void;
  onCandleUpdate(handler: ChartSessionCandleHandler): void;
  offCandleUpdate(handler: ChartSessionCandleHandler): void;
  fetchCandles(
    key: ChartSessionKey,
    signal?: AbortSignal,
  ): Promise<readonly ChartCandle[]> | readonly ChartCandle[];
  renderCandles(
    key: ChartSessionKey,
    candles: readonly ChartCandle[],
  ): Promise<void> | void;
  requestIndicators(key: ChartSessionKey): Promise<void> | void;
  unsubscribeIndicators(): Promise<void> | void;
  getHistoryRange?(): ChartSessionOlderHistorySignal | null;
  getOldestCandleTimestampMs(): number | null;
  fetchOlderCandles(
    key: ChartSessionKey,
    endMs: number,
  ): Promise<readonly ChartCandle[]> | readonly ChartCandle[];
  prependOlderCandles(
    key: ChartSessionKey,
    candles: readonly ChartCandle[],
  ): Promise<void> | void;
  renderOlderCandles(key: ChartSessionKey): Promise<void> | void;
  requestOlderIndicators(key: ChartSessionKey): Promise<void> | void;
  resetIndicatorHistory?(): void;
  reportCandleFetchError?: (key: ChartSessionKey, error: unknown) => void;
  reportOlderCandleFetchError?: (key: ChartSessionKey, error: unknown) => void;
  reportOlderIndicatorFetchError?: (
    key: ChartSessionKey,
    error: unknown,
  ) => void;
  reportLiveTailBufferOverflow?: (
    key: ChartSessionKey,
    candle: CandleUpdateMessage,
  ) => void;
  reportSubscriptionError?: (
    operation: ChartSessionSubscriptionOperation,
    key: ChartSessionKey,
    error: unknown,
  ) => void;
}

interface InFlightCandleFetch {
  key: ChartSessionKey;
  revision: number;
  indicatorCleanup: Promise<void>;
  liveTail: CandleUpdateMessage[];
  snapshotTail?: Map<number, CandleUpdateMessage>;
}

export class ChartSession {
  private activeKey: ChartSessionKey | null = null;
  private listener: ChartSessionCandleHandler | null = null;
  private liveCandleReceiver: ChartSessionLiveCandleReceiver | null = null;
  private inFlightCandleFetch: InFlightCandleFetch | null = null;
  private revision = 0;
  private generation?: string;
  private historyRequest?: AbortController;
  private closedHistoryThrough = -Infinity;
  private lastLiveCandle: {
    key: ChartSessionKey;
    candle: CandleUpdateMessage;
  } | null = null;

  private readonly recovery: ChartRecovery;
  private readonly olderHistory: ChartOlderHistory;

  constructor(private readonly adapter: ChartSessionSubscriptionsAdapter) {
    this.recovery = createHistoryRecovery(
      adapter,
      () => this.activeKey,
      (key) => {
        if (this.generation) void this.subscribe(key);
      },
    );
    this.olderHistory = new ChartOlderHistory(adapter);
  }

  getActiveKey(): ChartSessionKey | null {
    return this.activeKey ? cloneSessionKey(this.activeKey) : null;
  }

  async setSession(
    input: ChartSessionKeyInput | null | undefined,
    receiveLiveCandle: ChartSessionLiveCandleReceiver,
    tradeTimestampMs?: number,
  ): Promise<void> {
    const nextKey = normalizeSessionKey(input);
    if (!sessionKeysEqual(this.lastLiveCandle?.key ?? null, nextKey)) {
      this.lastLiveCandle = null;
    }

    if (sessionKeysEqual(this.activeKey, nextKey)) {
      this.liveCandleReceiver = receiveLiveCandle;
      if (tradeTimestampMs !== undefined)
        await this.jumpToTrade(tradeTimestampMs);
      return;
    }

    const revision = this.revision + 1;
    this.revision = revision;
    const previousKey = this.activeKey;
    const previousListener = this.listener;

    this.adapter.tradeHistory?.cancel();
    this.historyRequest?.abort();
    this.recovery.stop();
    this.activeKey = null;
    this.listener = null;
    this.liveCandleReceiver = null;
    this.inFlightCandleFetch = null;
    this.olderHistory.cancel();

    if (previousListener) {
      this.adapter.offCandleUpdate(previousListener);
    }

    if (previousKey) {
      await this.unsubscribe(previousKey);
    }

    const indicatorCleanup =
      previousKey || nextKey ? this.startIndicatorCleanup() : Promise.resolve();

    if (revision !== this.revision || !nextKey) {
      await indicatorCleanup;
      return;
    }

    this.adapter.resetIndicatorHistory?.();
    this.activeKey = cloneSessionKey(nextKey);
    if (tradeTimestampMs === undefined && nextKey.source_type !== 'custom')
      this.recovery.start(this.activeKey);
    this.liveCandleReceiver = receiveLiveCandle;
    this.listener = (message) => {
      this.handleCandleUpdate(message);
    };
    this.closedHistoryThrough = -Infinity;
    this.generation =
      nextKey.source_type === 'broker' && this.adapter.preparePreview
        ? crypto.randomUUID()
        : undefined;
    this.adapter.onCandleUpdate(this.listener);

    if (this.generation && tradeTimestampMs !== undefined) {
      const history = this.jumpToTrade(tradeTimestampMs);
      await Promise.all([history, this.subscribe(nextKey), indicatorCleanup]);
      return;
    }
    if (this.generation) {
      this.adapter.preparePreview?.();
      const history = this.fetchCandlesForSession(
        nextKey,
        revision,
        indicatorCleanup,
      );
      await Promise.all([history, this.subscribe(nextKey)]);
      return;
    }
    await this.subscribe(nextKey);

    if (revision !== this.revision) {
      await indicatorCleanup;
      if (!sessionKeysEqual(this.activeKey, nextKey)) {
        await this.unsubscribe(nextKey);
      }
      return;
    }

    if (!sessionKeysEqual(this.activeKey, nextKey)) {
      await indicatorCleanup;
      await this.unsubscribe(nextKey);
      return;
    }

    if (tradeTimestampMs !== undefined) {
      await indicatorCleanup;
      if (revision === this.revision) await this.jumpToTrade(tradeTimestampMs);
    } else {
      await this.fetchCandlesForSession(nextKey, revision, indicatorCleanup);
    }
  }

  async stop(): Promise<void> {
    this.revision += 1;
    const previousKey = this.activeKey;
    const previousListener = this.listener;

    this.adapter.tradeHistory?.cancel();
    this.historyRequest?.abort();
    this.recovery.stop();
    this.activeKey = null;
    this.listener = null;
    this.liveCandleReceiver = null;
    this.inFlightCandleFetch = null;
    this.olderHistory.cancel();

    if (previousListener) {
      this.adapter.offCandleUpdate(previousListener);
    }

    this.adapter.resetIndicatorHistory?.();
    const indicatorCleanup = this.startIndicatorCleanup();
    if (previousKey) {
      await this.unsubscribe(previousKey);
    }

    await indicatorCleanup;
  }

  async jumpToTrade(timestampMs: number): Promise<void> {
    const key = this.activeKey;
    if (!key || !this.adapter.tradeHistory) return;
    this.revision += 1;
    this.olderHistory.cancel();
    this.historyRequest?.abort();
    this.recovery.stop();
    this.inFlightCandleFetch = null;
    await this.adapter.tradeHistory.load(key, timestampMs);
  }

  requestOlderHistory(signal: ChartSessionOlderHistorySignal): void {
    if (!this.activeKey) return;
    if (this.adapter.tradeHistory?.requestHistory(signal)) return;
    this.olderHistory.request(this.activeKey, signal);
  }

  private handleCandleUpdate(message: CandleUpdateMessage): void {
    if (!this.activeKey || !this.liveCandleReceiver) return;
    if (!candleMatchesSession(message, this.activeKey)) return;
    if (
      message.generation !== undefined &&
      message.generation !== this.generation
    )
      return;

    if (
      !this.lastLiveCandle ||
      message.timestamp_ms >= this.lastLiveCandle.candle.timestamp_ms
    ) {
      this.lastLiveCandle = {
        key: cloneSessionKey(this.activeKey),
        candle: { ...message },
      };
    }
    if (this.adapter.tradeHistory?.receive(message)) return;
    this.recovery.record(message);
    if (this.generation) {
      this.inFlightCandleFetch?.snapshotTail?.set(
        message.timestamp_ms,
        message,
      );
      if (
        message.timestamp_ms <= this.closedHistoryThrough &&
        this.adapter.hasCandle?.(message.timestamp_ms)
      )
        return;
      const last = this.adapter.recovery.lastTimestamp();
      if (last !== null && message.timestamp_ms < last) {
        if (message.snapshot) this.adapter.recovery.merge([], [message]);
        return;
      }
      this.liveCandleReceiver(message, this.activeKey);
      return;
    }
    if (this.bufferLiveCandleIfFetchInFlight(message, this.activeKey)) {
      return;
    }

    this.liveCandleReceiver(message, cloneSessionKey(this.activeKey));
  }

  private bufferLiveCandleIfFetchInFlight(
    message: CandleUpdateMessage,
    key: ChartSessionKey,
  ): boolean {
    const inFlight = this.inFlightCandleFetch;
    if (!inFlight || !this.isCurrentFetch(inFlight)) {
      return false;
    }
    if (!sessionKeysEqual(inFlight.key, key)) {
      return false;
    }

    const last = inFlight.liveTail[inFlight.liveTail.length - 1];
    const liveCandle = { ...message };
    if (!last) {
      inFlight.liveTail.push(liveCandle);
      return true;
    }

    if (liveCandle.timestamp_ms < last.timestamp_ms) {
      return true;
    }

    if (liveCandle.timestamp_ms === last.timestamp_ms) {
      inFlight.liveTail[inFlight.liveTail.length - 1] = liveCandle;
      return true;
    }

    if (inFlight.liveTail.length < LIVE_TAIL_BUFFER_CAP) {
      inFlight.liveTail.push(liveCandle);
    } else {
      this.handleLiveTailBufferOverflow(inFlight, liveCandle);
    }
    return true;
  }

  private handleLiveTailBufferOverflow(
    inFlight: InFlightCandleFetch,
    candle: CandleUpdateMessage,
  ): void {
    if (!this.isCurrentFetch(inFlight)) return;

    const sessionKey = cloneSessionKey(inFlight.key);
    this.adapter.reportLiveTailBufferOverflow?.(sessionKey, { ...candle });
    void this.fetchCandlesForSession(
      sessionKey,
      inFlight.revision,
      inFlight.indicatorCleanup,
    );
  }

  private async subscribe(key: ChartSessionKey): Promise<void> {
    if (key.source_type === 'custom') return;
    try {
      if (this.generation)
        await this.adapter.subscribeCandles(
          cloneSessionKey(key),
          this.generation,
        );
      else await this.adapter.subscribeCandles(cloneSessionKey(key));
    } catch (error) {
      this.adapter.reportSubscriptionError?.(
        'subscribe',
        cloneSessionKey(key),
        error,
      );
    }
  }

  private async unsubscribe(key: ChartSessionKey): Promise<void> {
    if (key.source_type === 'custom') return;
    try {
      await this.adapter.unsubscribeCandles(cloneSessionKey(key));
    } catch (error) {
      this.adapter.reportSubscriptionError?.(
        'unsubscribe',
        cloneSessionKey(key),
        error,
      );
    }
  }

  private async unsubscribeIndicators(): Promise<void> {
    await this.adapter.unsubscribeIndicators();
  }

  private startIndicatorCleanup(): Promise<void> {
    const cleanup = this.unsubscribeIndicators();
    cleanup.catch(() => undefined);
    return cleanup;
  }

  private async fetchCandlesForSession(
    key: ChartSessionKey,
    revision: number,
    indicatorCleanup: Promise<void>,
  ): Promise<void> {
    const sessionKey = cloneSessionKey(key);
    const retainedCandle = this.lastLiveCandle?.candle;
    const readStartedAt = Date.now();
    const inFlight: InFlightCandleFetch = {
      key: sessionKey,
      revision,
      indicatorCleanup,
      liveTail: [],
      snapshotTail: this.generation ? new Map() : undefined,
    };
    this.inFlightCandleFetch = inFlight;
    if (this.generation && retainedCandle) {
      inFlight.snapshotTail?.set(retainedCandle.timestamp_ms, retainedCandle);
      this.recovery.record(retainedCandle);
      this.liveCandleReceiver?.(retainedCandle, sessionKey);
    }
    let candles: readonly ChartCandle[];

    try {
      if (this.generation) {
        this.historyRequest = new AbortController();
        const { signal } = this.historyRequest;
        candles = await latestCandleHistory(
          () => this.adapter.fetchCandles(sessionKey, signal),
          signal,
        );
      } else {
        candles = await this.adapter.fetchCandles(sessionKey);
      }
    } catch (error) {
      const shouldReport = this.isCurrentFetch(inFlight);
      if (this.inFlightCandleFetch === inFlight) {
        this.inFlightCandleFetch = null;
      }
      if (shouldReport) {
        this.adapter.reportCandleFetchError?.(
          cloneSessionKey(sessionKey),
          error,
        );
      }
      return;
    }

    if (!this.isCurrentFetch(inFlight)) {
      if (this.inFlightCandleFetch === inFlight) {
        this.inFlightCandleFetch = null;
      }
      return;
    }

    if (this.generation) {
      this.recovery.historyLoaded(candles.at(-1)?.timestamp_ms ?? null);
      const merged = new Map(candles.map((bar) => [bar.timestamp_ms, bar]));
      this.closedHistoryThrough = Math.min(
        candles.at(-1)?.timestamp_ms ?? -Infinity,
        readStartedAt - timeframeToMinutes(key.timeframe) * 60000,
      );
      for (const bar of inFlight.snapshotTail?.values() ?? []) {
        if (
          !merged.has(bar.timestamp_ms) ||
          bar.timestamp_ms > this.closedHistoryThrough
        )
          merged.set(bar.timestamp_ms, toChartCandle(bar));
      }
      candles = [...merged.values()].sort(
        (a, b) => a.timestamp_ms - b.timestamp_ms,
      );
      this.inFlightCandleFetch = null;
      await this.adapter.renderCandles(sessionKey, candles);
      await indicatorCleanup;
      if (this.isCurrentSession(sessionKey, revision))
        await this.adapter.requestIndicators(sessionKey);
      return;
    }
    // History can omit the open candle when resuming a cached chart.
    // Closed history stays authoritative once it reaches that timestamp.
    if (
      retainedCandle &&
      retainedCandle.timestamp_ms > (candles.at(-1)?.timestamp_ms ?? -Infinity)
    ) {
      candles = [...candles, toChartCandle(retainedCandle)];
    }
    await this.adapter.renderCandles(cloneSessionKey(sessionKey), candles);

    if (!this.isCurrentFetch(inFlight)) {
      if (this.inFlightCandleFetch === inFlight) {
        this.inFlightCandleFetch = null;
      }
      return;
    }

    if (this.inFlightCandleFetch === inFlight) {
      this.inFlightCandleFetch = null;
    }
    for (const liveCandle of inFlight.liveTail) {
      this.liveCandleReceiver?.(liveCandle, cloneSessionKey(sessionKey));
    }

    await indicatorCleanup;

    if (!this.isCurrentSession(sessionKey, revision)) {
      return;
    }

    await this.adapter.requestIndicators(cloneSessionKey(sessionKey));
    if (this.isCurrentSession(sessionKey, revision)) {
      this.recovery.historyLoaded(candles.at(-1)?.timestamp_ms ?? null);
    }
  }

  private isCurrentSession(key: ChartSessionKey, revision: number): boolean {
    return revision === this.revision && sessionKeysEqual(this.activeKey, key);
  }

  private isCurrentFetch(inFlight: InFlightCandleFetch): boolean {
    return (
      this.inFlightCandleFetch === inFlight &&
      this.isCurrentSession(inFlight.key, inFlight.revision)
    );
  }
}

export function createChartSession(
  adapter: ChartSessionSubscriptionsAdapter,
): ChartSession {
  return new ChartSession(adapter);
}
