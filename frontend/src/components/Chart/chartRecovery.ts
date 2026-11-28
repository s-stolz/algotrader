import { ChartCoverage, type ChartCoverageAdapter } from './chartCoverage';
import type { ChartRecoveryQuery } from '@/types/chartRecovery';
import type { CandleUpdateMessage, ChartCandle } from '@/types/contracts';
import type { ChartSessionKey } from './chartSession';

type ConnectionEvent = 'ready' | 'disconnected';
export interface ChartRecoveryAdapter {
  coverage: ChartCoverageAdapter;
  on(event: ConnectionEvent, handler: () => void): void;
  off(event: ConnectionEvent, handler: () => void): void;
  lastTimestamp(): number | null;
  merge(
    candles: readonly ChartCandle[],
    live: readonly CandleUpdateMessage[],
  ): void;
  recoverIndicators(
    query: ChartRecoveryQuery,
    isCurrent: () => boolean,
    signal: AbortSignal,
  ): Promise<void>;
}

// Each session owns its listeners and unresolved inclusive recovery anchor.
export class ChartRecovery {
  private coverage?: ChartCoverage;
  private anchor: number | null = null;
  private loaded = false;
  private disconnectedAt: number | null = null;
  private pending = false;

  constructor(private readonly adapter: ChartRecoveryAdapter) {}

  start(key: ChartSessionKey): void {
    this.stop();
    this.coverage = new ChartCoverage(key, this.adapter, this.adapter.coverage);
    this.adapter.on('disconnected', this.disconnect);
    this.adapter.on('ready', this.ready);
  }

  stop(): void {
    this.coverage?.stop();
    this.coverage = undefined;
    this.adapter.off('disconnected', this.disconnect);
    this.adapter.off('ready', this.ready);
    this.anchor = null;
    this.loaded = false;
    this.pending = false;
    this.disconnectedAt = null;
  }

  historyLoaded(lastTimestamp: number | null): void {
    this.coverage?.history(lastTimestamp);
    this.loaded = true;
    if (this.disconnectedAt !== null && this.anchor === null) {
      this.anchor = lastTimestamp ?? this.disconnectedAt;
    }
    if (this.pending) this.ready();
  }

  catchUp(
    lastTimestamp: number | null,
    live: readonly CandleUpdateMessage[],
  ): void {
    this.historyLoaded(lastTimestamp);
    for (const message of live) this.coverage?.record(message);
    this.adapter.merge([], live);
  }

  record(message: CandleUpdateMessage): void {
    this.coverage?.record(message);
  }

  private disconnect = (): void => {
    this.pending = false;
    this.disconnectedAt ??= Date.now();
    if (this.loaded) {
      this.anchor ??= this.adapter.lastTimestamp() ?? this.disconnectedAt;
    }
  };

  private ready = (): void => {
    if (!this.coverage || this.disconnectedAt === null) return;
    if (!this.loaded) {
      this.pending = true;
      return;
    }
    this.pending = false;
    const startMs = this.anchor;
    if (startMs === null) return;
    this.coverage.reconnect(startMs, Date.now());
    this.disconnectedAt = null;
    this.anchor = null;
  };
}
