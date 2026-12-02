import { HttpResponseError } from '@/api/http';
import { fetchExecutionLog } from '@/api/executionLogClient';
import { flushPromises } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import {
  fetchBacktestClosedTrades,
  fetchBacktestFills,
  getBacktestRun,
} from '@/api/backtesterClient';
import { useBacktestOverlayStore } from '@/stores/backtestOverlayStore';
import { useExecutionLogStore } from '@/stores/executionLogStore';
import { useCurrentMarketStore } from '@/stores/currentMarketStore';
import { useCurrentTimeframeStore } from '@/stores/currentTimeframeStore';
import { useMarketsStore } from '@/stores/marketsStore';
import type {
  BacktestClosedTrade,
  BacktestRun,
} from '@/types/backtesterContracts';
import type { Market } from '@/types/contracts';
import { STORAGE_KEYS } from '@/utils/localStorage';
import { logPage } from '../executionLogFixtures';

vi.mock('@/api/executionLogClient', () => ({ fetchExecutionLog: vi.fn() }));
vi.mock('@/api/backtesterClient', () => ({
  fetchBacktestClosedTrades: vi.fn(),
  fetchBacktestFills: vi.fn().mockResolvedValue([]),
  getBacktestRun: vi.fn(),
}));

const eurUsdMarket: Market = {
  symbol_id: 1,
  symbol: 'EURUSD',
  exchange: 'FX',
  market_type: 'Forex',
  min_move: 0.00001,
  timezone: 'UTC',
};

const gbpUsdMarket: Market = {
  symbol_id: 2,
  symbol: 'GBPUSD',
  exchange: 'FX',
  market_type: 'Forex',
  min_move: 0.00001,
  timezone: 'UTC',
};

const closedTrades: BacktestClosedTrade[] = [
  {
    sequence: 0,
    trade_id: 'trade-1',
    symbol: 'EURUSD',
    trade_direction: 'long',
    quantity: 1_000,
    entry_timestamp_ms: 1_714_525_200_000,
    entry_price: 1.0715,
    exit_timestamp_ms: 1_714_532_400_000,
    exit_price: 1.074,
    realized_pnl: 2.5,
    fees: 0.3,
    exit_reason: 'signal',
    stop_loss_price: 1.069,
    take_profit_price: 1.075,
  },
  {
    sequence: 1,
    trade_id: 'trade-2',
    symbol: 'EURUSD',
    trade_direction: 'short',
    quantity: 1_000,
    entry_timestamp_ms: 1_714_608_000_000,
    entry_price: 1.081,
    exit_timestamp_ms: 1_714_611_600_000,
    exit_price: 1.083,
    realized_pnl: 2,
    fees: 0.3,
    exit_reason: 'take_profit',
    stop_loss_price: null,
    take_profit_price: 1.083,
  },
];

describe('backtestOverlayStore', () => {
  it.each(['current-name', 'unspecified-exchange', 'stable-id'])(
    'matches overlays through %s',
    async (identity) => {
      useMarketsStore().all = [
        {
          ...eurUsdMarket,
          symbol: identity === 'stable-id' ? 'EURUSDNEW' : 'EURUSD',
        },
      ];
      vi.mocked(fetchBacktestClosedTrades).mockResolvedValue(closedTrades);
      const store = useBacktestOverlayStore();
      const run = backtestRun();
      if (identity === 'unspecified-exchange') run.request.exchange = null;
      if (identity === 'stable-id')
        run.request.instrument = {
          symbol_id: 1,
          settlement_currency: 'USD',
          contract_multiplier: 1,
          minimum_quantity: 1,
          quantity_step: 1,
          min_move: 0.01,
        };
      await store.selectRun(run);
      expect(useCurrentMarketStore().symbol).toBe(
        identity === 'stable-id' ? 'EURUSDNEW' : 'EURUSD',
      );
      expect(store.matchesChart).toBe(true);
      expect(store.selectedRun?.request.symbols).toEqual(['EURUSD']);
    },
  );

  it('loads and clears fills alongside trades for an open position', async () => {
    useMarketsStore().all = [eurUsdMarket];
    const fills = [
      {
        sequence: 0,
        symbol: 'EURUSD',
        side: 'buy' as const,
        quantity: 1,
        price: 1.07,
        timestamp_ms: 1714525200000,
        fees: 0,
        exit_reason: null,
      },
    ];
    vi.mocked(fetchBacktestClosedTrades).mockResolvedValue([]);
    vi.mocked(fetchBacktestFills).mockResolvedValue(fills);
    const store = useBacktestOverlayStore();
    await store.selectRun(backtestRun());
    expect(store.fills).toEqual(fills);
    expect(fetchBacktestFills).toHaveBeenCalledWith('run-123');
    store.clearOverlay();
    expect(store.fills).toEqual([]);
  });

  it('retains selection on chart mismatch and restores without re-fetching trades', async () => {
    useMarketsStore().all = [eurUsdMarket, gbpUsdMarket];
    vi.mocked(fetchBacktestClosedTrades).mockResolvedValue(closedTrades);
    const store = useBacktestOverlayStore();
    await store.selectRun(backtestRun());
    expect(store.matchesChart).toBe(true);
    useCurrentMarketStore().setMarket(gbpUsdMarket);
    useCurrentTimeframeStore().setCurrentTimeframe({
      label: 'M1',
      value: 'M1',
    });
    expect(store.matchesChart).toBe(false);
    expect(store.selectedRunId).toBe('run-123');
    store.restoreChartView();
    expect(store.matchesChart).toBe(true);
    expect(fetchBacktestClosedTrades).toHaveBeenCalledOnce();
  });

  it('ignores a pending selection after removing its overlay', async () => {
    useMarketsStore().all = [eurUsdMarket];
    let resolve!: (value: BacktestClosedTrade[]) => void;
    vi.mocked(fetchBacktestClosedTrades).mockReturnValue(
      new Promise((done) => {
        resolve = done;
      }),
    );
    const store = useBacktestOverlayStore();
    const selecting = store.selectRun(backtestRun());
    store.clearOverlay();
    resolve(closedTrades);
    await selecting;
    expect(store.selectedRun).toBeNull();
    expect(store.isLoading).toBe(false);
  });
  beforeEach(() => {
    setActivePinia(createPinia());
    localStorage.clear();
    vi.mocked(fetchExecutionLog).mockReset();
    vi.mocked(fetchBacktestClosedTrades).mockReset();
    vi.mocked(fetchBacktestFills).mockReset().mockResolvedValue([]);
    vi.mocked(getBacktestRun).mockReset();
  });

  it('selects a run with chart context, cached trades, and a persisted ID', async () => {
    vi.mocked(fetchBacktestClosedTrades).mockResolvedValue(closedTrades);
    useMarketsStore().all = [eurUsdMarket, gbpUsdMarket];
    useCurrentMarketStore().setMarket(gbpUsdMarket);

    const store = useBacktestOverlayStore();

    await expect(store.selectRun(backtestRun())).resolves.toEqual({
      selectable: true,
      reason: null,
    });

    expect(fetchBacktestClosedTrades).toHaveBeenCalledOnce();
    expect(fetchBacktestClosedTrades).toHaveBeenCalledWith('run-123');
    expect(fetchBacktestFills).toHaveBeenCalledWith('run-123');
    expect(store.selectedRunId).toBe('run-123');
    expect(store.selectedRun).toEqual(backtestRun());
    expect(store.closedTrades).toEqual(closedTrades);
    expect(
      store.getClosedTradesForRange(1_714_520_000_000, 1_714_540_000_000),
    ).toEqual([closedTrades[0]]);
    expect(store.error).toBeNull();
    expect(useCurrentMarketStore().symbol).toBe('EURUSD');
    expect(useCurrentMarketStore().exchange).toBe('FX');
    expect(useCurrentTimeframeStore().value).toBe('M15');
    expect(
      JSON.parse(
        localStorage.getItem(STORAGE_KEYS.SELECTED_BACKTEST_RUN) ?? 'null',
      ),
    ).toBe('run-123');
  });

  it('reloads a supported persisted run', async () => {
    localStorage.setItem(
      STORAGE_KEYS.HIDDEN_TRADE_RUN,
      JSON.stringify('run-123'),
    );
    localStorage.setItem(
      STORAGE_KEYS.SELECTED_BACKTEST_RUN,
      JSON.stringify('run-123'),
    );
    vi.mocked(getBacktestRun).mockResolvedValue(backtestRun());
    vi.mocked(fetchBacktestClosedTrades).mockResolvedValue(closedTrades);
    useMarketsStore().all = [eurUsdMarket, gbpUsdMarket];
    useCurrentMarketStore().setMarket(gbpUsdMarket);
    useCurrentTimeframeStore().setCurrentTimeframe({
      label: 'H1',
      value: 'H1',
    });

    const store = useBacktestOverlayStore();

    expect(store.selectedRunId).toBe('run-123');

    await expect(store.restorePersistedSelection()).resolves.toEqual({
      selectable: true,
      reason: null,
    });

    expect(store.tradesHidden).toBe(true);
    expect(getBacktestRun).toHaveBeenCalledWith('run-123');
    const log = useExecutionLogStore();
    expect(log.selectedRun?.run_id).toBe('run-123');
    expect(log.isOpen).toBe(false);
    expect(fetchExecutionLog).not.toHaveBeenCalled();
    vi.mocked(fetchExecutionLog).mockResolvedValueOnce(logPage('run-123'));
    log.isOpen = true;
    await flushPromises();
    expect(fetchExecutionLog).toHaveBeenCalledWith(
      'run-123',
      1,
      false,
      expect.any(AbortSignal),
    );
    expect(log.items).toEqual(logPage('run-123').items);
    expect(fetchBacktestClosedTrades).toHaveBeenCalledWith('run-123');
    expect(fetchBacktestFills).toHaveBeenCalledWith('run-123');
    expect(store.selectedRun).toEqual(backtestRun());
    expect(store.closedTrades).toEqual(closedTrades);
    expect(useCurrentMarketStore().symbol).toBe('GBPUSD');
    expect(useCurrentTimeframeStore().value).toBe('H1');
  });

  it('preserves an explicit execution log selection when restoring the chart', async () => {
    localStorage.setItem(
      STORAGE_KEYS.SELECTED_BACKTEST_RUN,
      JSON.stringify('run-123'),
    );
    vi.mocked(getBacktestRun).mockResolvedValue(backtestRun());
    vi.mocked(fetchBacktestClosedTrades).mockResolvedValue(closedTrades);
    useMarketsStore().all = [eurUsdMarket];
    const log = useExecutionLogStore();
    log.selectRun(backtestRun({ run_id: 'other-run' }), false);
    await useBacktestOverlayStore().restorePersistedSelection();
    expect(log.selectedRun?.run_id).toBe('other-run');
  });

  it('clears a persisted selected Backtest Run when reload finds an unsupported run', async () => {
    localStorage.setItem(
      STORAGE_KEYS.SELECTED_BACKTEST_RUN,
      JSON.stringify('run-incomplete'),
    );
    vi.mocked(getBacktestRun).mockResolvedValue(
      backtestRun({
        run_id: 'run-incomplete',
        result_schema_version: null,
      }),
    );
    useMarketsStore().all = [eurUsdMarket];

    const store = useBacktestOverlayStore();

    await expect(store.restorePersistedSelection()).resolves.toEqual({
      selectable: false,
      reason: 'Backtest Run result schema is unsupported.',
    });

    expect(fetchBacktestClosedTrades).not.toHaveBeenCalled();
    expect(store.selectedRunId).toBeNull();
    expect(store.selectedRun).toBeNull();
    expect(store.closedTrades).toEqual([]);
    expect(store.error).toBeNull();
    expect(localStorage.getItem(STORAGE_KEYS.SELECTED_BACKTEST_RUN)).toBeNull();
  });

  it('retains saved selection on temporary failures without a user-facing error', async () => {
    localStorage.setItem(
      STORAGE_KEYS.SELECTED_BACKTEST_RUN,
      JSON.stringify('run-123'),
    );
    vi.mocked(getBacktestRun).mockRejectedValue(new Error('offline'));
    const store = useBacktestOverlayStore();
    await store.restorePersistedSelection();
    expect(store.selectedRunId).toBe('run-123');
    expect(store.error).toBeNull();
    expect(store.isLoading).toBe(false);
    expect(
      JSON.parse(localStorage.getItem(STORAGE_KEYS.SELECTED_BACKTEST_RUN)!),
    ).toBe('run-123');
  });

  it('discards a deleted run and ignores restoration after removal', async () => {
    localStorage.setItem(
      STORAGE_KEYS.SELECTED_BACKTEST_RUN,
      JSON.stringify('run-123'),
    );
    vi.mocked(getBacktestRun).mockRejectedValueOnce(
      new HttpResponseError('Not found', 404),
    );
    const store = useBacktestOverlayStore();
    await store.restorePersistedSelection();
    expect(store.selectedRunId).toBeNull();
    expect(store.error).toBeNull();
    localStorage.setItem(
      STORAGE_KEYS.SELECTED_BACKTEST_RUN,
      JSON.stringify('run-123'),
    );
    let resolve!: (run: BacktestRun) => void;
    vi.mocked(getBacktestRun).mockReturnValue(
      new Promise((done) => {
        resolve = done;
      }),
    );
    const restoring = store.restorePersistedSelection();
    store.clearOverlay();
    resolve(backtestRun());
    await restoring;
    expect(store.selectedRun).toBeNull();
    expect(fetchBacktestClosedTrades).not.toHaveBeenCalled();
  });

  it('reports a missing run Market without changing the chart', async () => {
    useMarketsStore().all = [gbpUsdMarket];
    useCurrentMarketStore().setMarket(gbpUsdMarket);
    useCurrentTimeframeStore().setCurrentTimeframe({
      label: 'H1',
      value: 'H1',
    });

    const store = useBacktestOverlayStore();

    await expect(store.selectRun(backtestRun())).resolves.toEqual({
      selectable: false,
      reason: 'Market FX:EURUSD is not available in the chart market list.',
    });

    expect(fetchBacktestClosedTrades).not.toHaveBeenCalled();
    expect(store.selectedRunId).toBeNull();
    expect(store.closedTrades).toEqual([]);
    expect(store.error).toBe(
      'Market FX:EURUSD is not available in the chart market list.',
    );
    expect(useCurrentMarketStore().symbol).toBe('GBPUSD');
    expect(useCurrentTimeframeStore().value).toBe('H1');
    expect(localStorage.getItem(STORAGE_KEYS.SELECTED_BACKTEST_RUN)).toBeNull();
  });

  it('classifies unsupported Backtest Runs with clear non-selectable reasons', () => {
    const store = useBacktestOverlayStore();

    expect(
      store.getBacktestRunSelectability(backtestRun({ status: 'running' })),
    ).toEqual({
      selectable: false,
      reason: 'Only succeeded Backtest Runs can be opened.',
    });
    expect(
      store.getBacktestRunSelectability(
        backtestRun({ result_schema_version: null }),
      ),
    ).toEqual({
      selectable: false,
      reason: 'Backtest Run result schema is unsupported.',
    });
    expect(
      store.getBacktestRunSelectability(backtestRunWithSymbols([])),
    ).toEqual({
      selectable: false,
      reason: 'Backtest Run has no symbol.',
    });
    expect(
      store.getBacktestRunSelectability(
        backtestRunWithSymbols(['EURUSD', 'GBPUSD']),
      ),
    ).toEqual({
      selectable: false,
      reason: 'Backtest Run has multiple symbols.',
    });
  });

  it('disables runs with a missing Market', () => {
    useMarketsStore().all = [gbpUsdMarket];

    const store = useBacktestOverlayStore();

    expect(store.getBacktestRunSelectability(backtestRun())).toEqual({
      selectable: false,
      reason: 'Market FX:EURUSD is not available in the chart market list.',
    });
  });

  it('clears selected run metadata, cached trades, errors, and persistence', async () => {
    vi.mocked(fetchBacktestClosedTrades).mockResolvedValue(closedTrades);
    useMarketsStore().all = [eurUsdMarket];
    const store = useBacktestOverlayStore();

    await store.selectRun(backtestRun());
    await store.selectRun(backtestRun({ status: 'failed' }));

    expect(store.selectedRunId).toBe('run-123');
    expect(store.error).toBe('Only succeeded Backtest Runs can be opened.');

    store.clearOverlay();

    expect(store.selectedRunId).toBeNull();
    expect(store.selectedRun).toBeNull();
    expect(store.closedTrades).toEqual([]);
    expect(store.error).toBeNull();
    expect(localStorage.getItem(STORAGE_KEYS.SELECTED_BACKTEST_RUN)).toBeNull();
  });
});

function backtestRun(overrides: Partial<BacktestRun> = {}): BacktestRun {
  return {
    backtest_id: 'backtest-1',
    run_ordinal: 0,
    run_id: 'run-123',
    status: 'succeeded',
    submitted_at_ms: 1_780_921_805_123,
    started_at_ms: 1_780_921_900_000,
    completed_at_ms: 1_780_922_100_000,
    request_schema_version: 2,
    request: {
      symbols: ['EURUSD'],
      exchange: 'FX',
      timeframe: 'M15',
      start_ms: 1_714_521_600_000,
      end_ms: 1_714_608_000_000,
      engine: 'event_driven',
      data_granularity: 'bar',
      initial_capital: 10_000,
      strategy: {
        strategy_id: 'sma_crossover',
        parameters: { fast_window: 10, slow_window: 20 },
      },
      execution: {
        signal_timing: 'close',
        fill_timing: 'next_open',
        price_source: 'open',
        allow_partial_fills: false,
        allowed_directions: 'long_and_short',
        trade_accounting_policy: 'average_cost',
        gap_policy: 'skip',
        intrabar_exit_policy: 'conservative',
        commission_bps: 1,
        slippage_bps: 0.5,
      },
      run_metadata: null,
    },
    result_schema_version: 3,
    metrics: {
      profit_factor: null,
      total_return_pct: 1.25,
      trade_count: 1,
      long_trade_count: 1,
      short_trade_count: 0,
    },
    diagnostics: { execution_duration_ms: 240_000 },
    error_code: null,
    error_message: null,
    ...overrides,
  };
}

function backtestRunWithSymbols(symbols: string[]): BacktestRun {
  const run = backtestRun();

  return {
    ...run,
    request: {
      ...run.request,
      symbols,
    },
  };
}
