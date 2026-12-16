import { latestCandleHistory } from './latestCandleHistory';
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

export type { ChartSessionOlderHistorySignal } from './trade-navigation/tradeHistory';

export interface ChartSessionSubscriptionsAdapter {
  countdown?: ReturnType<
    typeof import('./candleCountdown').createCandleCountdown
  >;
  recovery: ChartRecoveryAdapter;
  tradeHistory?: TradeHistory;
  preparePreview?(): void;
  hasCandle?(timestamp: number): boolean;
  subscribeCandles(
    key: ChartSessionKey,
    generation: string,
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
  reportSubscriptionError?: (
    operation: ChartSessionSubscriptionOperation,
    key: ChartSessionKey,
    error: unknown,
  ) => void;
}

export class ChartSession {
  private activeKey: ChartSessionKey | null = null;
  private listener: ChartSessionCandleHandler | null = null;
  private liveCandleReceiver: ChartSessionLiveCandleReceiver | null = null;
  private liveDuringHistory: Map<number, CandleUpdateMessage> | null = null;
  private revision = 0;
  private generation?: string;
  private historyRequest?: AbortController;
  private storedM1Times = new Set<number>();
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
    this.adapter.countdown?.clear();
    this.activeKey = null;
    this.listener = null;
    this.liveCandleReceiver = null;
    this.liveDuringHistory = null;
    this.olderHistory.cancel();

    if (previousListener) {
      this.adapter.offCandleUpdate(previousListener);
    }

    if (previousKey) {
      await this.unsubscribe(previousKey);
    }

    const indicatorCleanup =
      previousKey || nextKey ? this.startIndicatorCleanup() : Promise.resolve();

    if (revision === this.revision && !nextKey && previousKey) {
      this.adapter.preparePreview?.();
      this.adapter.resetIndicatorHistory?.();
    }
    if (revision !== this.revision || !nextKey) {
      await indicatorCleanup;
      return;
    }

    this.adapter.resetIndicatorHistory?.();
    this.activeKey = cloneSessionKey(nextKey);
    this.liveCandleReceiver = receiveLiveCandle;
    this.storedM1Times.clear();
    this.generation = undefined;
    if (nextKey.source_type === 'broker') {
      this.generation = crypto.randomUUID();
      if (tradeTimestampMs === undefined) {
        this.recovery.start(this.activeKey);
        this.adapter.preparePreview?.();
      }
      this.listener = (message) => this.handleCandleUpdate(message);
      this.adapter.onCandleUpdate(this.listener);
    }
    if (tradeTimestampMs !== undefined) {
      if (!this.generation) {
        await indicatorCleanup;
        if (this.isCurrentSession(nextKey, revision))
          await this.jumpToTrade(tradeTimestampMs);
        return;
      }
      const history = this.jumpToTrade(tradeTimestampMs);
      await Promise.all([history, this.subscribe(nextKey), indicatorCleanup]);
      return;
    }
    const history = this.fetchCandlesForSession(
      nextKey,
      revision,
      indicatorCleanup,
    );
    await Promise.all([history, this.subscribe(nextKey)]);
  }

  async stop(): Promise<void> {
    this.revision += 1;
    const previousKey = this.activeKey;
    const previousListener = this.listener;

    this.adapter.tradeHistory?.cancel();
    this.historyRequest?.abort();
    this.recovery.stop();
    this.adapter.countdown?.clear();
    this.activeKey = null;
    this.listener = null;
    this.liveCandleReceiver = null;
    this.liveDuringHistory = null;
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
    this.liveDuringHistory = null;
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
      this.adapter.countdown?.observe(
        message.timestamp_ms,
        this.activeKey.timeframe,
      );
      this.lastLiveCandle = {
        key: cloneSessionKey(this.activeKey),
        candle: { ...message },
      };
    }
    if (this.adapter.tradeHistory?.receive(message)) return;
    this.recovery.record(message);
    this.liveDuringHistory?.set(message.timestamp_ms, message);
    if (
      this.storedM1Times.has(message.timestamp_ms) &&
      this.adapter.hasCandle?.(message.timestamp_ms)
    )
      return;
    const last = this.adapter.recovery.lastTimestamp();
    if (last !== null && message.timestamp_ms < last) {
      if (message.snapshot) this.adapter.recovery.merge([], [message]);
      return;
    }
    this.liveCandleReceiver(message, cloneSessionKey(this.activeKey));
  }

  private async subscribe(key: ChartSessionKey): Promise<void> {
    if (!this.generation) return;
    try {
      await this.adapter.subscribeCandles(
        cloneSessionKey(key),
        this.generation,
      );
    } catch (error) {
      this.adapter.reportSubscriptionError?.(
        'subscribe',
        cloneSessionKey(key),
        error,
      );
    }
  }

  private async unsubscribe(key: ChartSessionKey): Promise<void> {
    if (key.source_type !== 'broker') return;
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
    this.liveDuringHistory = this.generation ? new Map() : null;
    if (this.generation && retainedCandle) {
      this.adapter.countdown?.observe(
        retainedCandle.timestamp_ms,
        key.timeframe,
      );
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
      if (this.isCurrentSession(sessionKey, revision)) {
        this.liveDuringHistory = null;
        this.adapter.reportCandleFetchError?.(
          cloneSessionKey(sessionKey),
          error,
        );
      }
      return;
    }

    if (!this.isCurrentSession(sessionKey, revision)) return;

    if (this.generation) {
      this.recovery.historyLoaded(candles.at(-1)?.timestamp_ms ?? null);
      const merged = new Map(candles.map((bar) => [bar.timestamp_ms, bar]));
      // Ingestion persists closed M1 rows. A stored aggregate can still lack
      // its final minute even after the next bucket opens.
      this.storedM1Times = new Set(key.timeframe === 'M1' ? merged.keys() : []);
      if (retainedCandle && !merged.has(retainedCandle.timestamp_ms))
        merged.set(retainedCandle.timestamp_ms, toChartCandle(retainedCandle));
      for (const bar of this.liveDuringHistory?.values() ?? []) {
        if (!this.storedM1Times.has(bar.timestamp_ms))
          merged.set(bar.timestamp_ms, toChartCandle(bar));
      }
      candles = [...merged.values()].sort(
        (a, b) => a.timestamp_ms - b.timestamp_ms,
      );
    }
    this.liveDuringHistory = null;
    await this.adapter.renderCandles(sessionKey, candles);
    await indicatorCleanup;

    if (!this.isCurrentSession(sessionKey, revision)) {
      return;
    }

    await this.adapter.requestIndicators(sessionKey);
  }

  private isCurrentSession(key: ChartSessionKey, revision: number): boolean {
    return revision === this.revision && sessionKeysEqual(this.activeKey, key);
  }
}

export function createChartSession(
  adapter: ChartSessionSubscriptionsAdapter,
): ChartSession {
  return new ChartSession(adapter);
}
