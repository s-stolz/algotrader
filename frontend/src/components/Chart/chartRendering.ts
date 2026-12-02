import { createCandleCountdown } from './candleCountdown';
import {
  buildBacktestEntryLines,
  buildOpenPositionEntryLines,
  buildBacktestLimitLines,
} from '@/utils/chart/backtestEntryLines';
import { nextTick, shallowReactive } from 'vue';
import { whenChartFontReady } from '@/utils/chart/chartFonts';
import type {
  CandlestickSeriesPartialOptions,
  MouseEventParams,
  Point,
  Time,
} from 'lightweight-charts';
import type {
  CandleUpdateMessage,
  ChartCandle,
  IndicatorUpdateMessage,
  IndicatorDataPoint,
} from '@/types/contracts';
import {
  wsService,
  type WebSocketEventHandler,
} from '@/utils/websocketService';
import type {
  ChartInfrastructure,
  ChartLogicalRange,
  ManagedSeriesApi,
} from '@/utils/chart';
import {
  buildBacktestProtectiveLineSegments,
  buildBacktestTradeMarkers,
  orderCandleRange,
  type LoadedCandleRange,
} from '@/utils/chart/backtestOverlay';
import { getOrCreatePaneOverlayWrapper } from '@/utils/chart/paneOverlay';
import type { useCandlesticksStore } from '@/stores/candlesticksStore';
import type { useIndicatorsStore } from '@/stores/indicatorsStore';
import type { useBacktestOverlayStore } from '@/stores/backtestOverlayStore';
import type { ChartSession } from './chartSession';
import type { createChartMeasurement } from './chartMeasurement';
import {
  readIndicatorValues,
  type IndicatorReadout,
} from './Indicator/indicatorReadout';

const WHEEL_SETTLE_MS = 250;
interface OhlcLegendPoint {
  open?: number;
  high?: number;
  low?: number;
  close?: number;
}
interface RenderCandlestickOptions {
  scrollToRealtime?: boolean;
}
interface ChartRenderingState {
  isReady: boolean;
  seriesOptions: CandlestickSeriesPartialOptions;
  crosshairRafId: number | null;
  latestCrosshairParam: MouseEventParams<Time> | null;
  visibleRangeRafId: number | null;
  latestVisibleRange: ChartLogicalRange | null;
  indicatorFlushRafId: number | null;
  pendingIndicatorMessages: Map<string, IndicatorUpdateMessage>;
  ohlcSeriesRef: ManagedSeriesApi | null;
  lastWheelTs: number;
  wheelSettleTimer: ReturnType<typeof setTimeout> | null;
  shouldScrollToRealTime: boolean;
  indicatorMessageHandler: WebSocketEventHandler<'indicatorUpdate'> | null;
  backtestOverlayTarget: HTMLElement | null;
  indicatorReadouts: Record<string, IndicatorReadout>;
}
interface ChartRenderingOptions {
  infrastructure: ChartInfrastructure;
  candlesticksStore: ReturnType<typeof useCandlesticksStore>;
  indicatorsStore: ReturnType<typeof useIndicatorsStore>;
  backtestOverlayStore: ReturnType<typeof useBacktestOverlayStore>;
  measurement: ReturnType<typeof createChartMeasurement>;
  getChartContainer: () => HTMLElement | null;
  getMinMove: () => number | null;
  canShowBacktest?: () => boolean;
  canReadIndicators?: () => boolean;
  getLegendElements: () => Record<string, unknown>;
  requestOlderHistory: ChartSession['requestOlderHistory'];
}
function isOhlcLegendPoint(value: unknown): value is OhlcLegendPoint {
  return (
    typeof value === 'object' &&
    value !== null &&
    ('open' in value || 'high' in value || 'low' in value || 'close' in value)
  );
}

export function createChartRendering({
  infrastructure,
  candlesticksStore,
  indicatorsStore,
  backtestOverlayStore,
  measurement,
  getChartContainer,
  getMinMove,
  canShowBacktest = () => true,
  canReadIndicators = () => true,
  getLegendElements,
  requestOlderHistory,
}: ChartRenderingOptions) {
  let cancelFontWait = () => {};
  let pendingRender: RenderCandlestickOptions | null = null;
  let indicatorPanesReady = false;
  const deferredIndicatorPoints = new Map<
    string,
    { generation: number; points: Map<number, IndicatorDataPoint> }
  >();
  const state = shallowReactive<ChartRenderingState>({
    isReady: false,
    seriesOptions: { priceFormat: { type: 'price' } },
    crosshairRafId: null,
    latestCrosshairParam: null,
    visibleRangeRafId: null,
    latestVisibleRange: null,
    indicatorFlushRafId: null,
    pendingIndicatorMessages: new Map(),
    ohlcSeriesRef: null,
    lastWheelTs: 0,
    wheelSettleTimer: null,
    shouldScrollToRealTime: false,
    indicatorMessageHandler: null,
    backtestOverlayTarget: null,
    indicatorReadouts: {},
  });
  function initializeChartComponent(): void {
    state.indicatorMessageHandler = (message) => {
      if (!message?.clientIndicatorId) return;
      if (!indicatorPanesReady) {
        const indicator = indicatorsStore.getById(message.clientIndicatorId);
        const point = indicatorsStore.handleLiveUpdate(message);
        if (!indicator || !point) return;
        let deferred = deferredIndicatorPoints.get(indicator._id);
        if (deferred?.generation !== indicator.historyGeneration) {
          deferred = {
            generation: indicator.historyGeneration,
            points: new Map(),
          };
          deferredIndicatorPoints.set(indicator._id, deferred);
        }
        deferred.points.set(point.timestamp_ms, point);
        return;
      }
      const key = JSON.stringify([
        message.clientIndicatorId,
        message.generation,
        message.timestamp_ms,
        message.replay,
      ]);
      const previous = state.pendingIndicatorMessages.get(key);
      state.pendingIndicatorMessages.set(
        key,
        previous
          ? { ...message, values: { ...previous.values, ...message.values } }
          : message,
      );
      scheduleIndicatorFlush();
    };
    wsService.on('indicatorReplayRange', indicatorsStore.recoverReplayRange);
    wsService.on('indicatorUpdate', state.indicatorMessageHandler);
    cancelFontWait = whenChartFontReady(initializeChart);
  }

  function initializeChart(): void {
    infrastructure.init(getChartContainer());
    state.isReady = true;
    void syncBacktestOverlayTarget();
    infrastructure.subscribeCrosshairMove(onCrosshairMove);
    infrastructure.subscribeVisibleLogicalRangeChange(
      onVisibleLogicalRangeChange,
    );
    const chartContainer = getChartContainer();
    if (chartContainer) {
      chartContainer.addEventListener('wheel', onWheelPassive, {
        passive: true,
      });
    }
    measurement.applyInteractionMode();
    if (pendingRender) {
      const options = pendingRender;
      pendingRender = null;
      renderCandlesticks(candlesticksStore.data, options);
    }
    void nextTick(() => {
      if (!state.isReady) return;
      for (const indicator of indicatorsStore.all) {
        const deferred = deferredIndicatorPoints.get(indicator._id);
        const points =
          deferred?.generation === indicator.historyGeneration
            ? [...deferred.points.values()]
            : [];
        if (indicator.lastLivePoint) points.push(indicator.lastLivePoint);
        const latestHistoryTimestamp =
          indicator.data.at(-1)?.timestamp_ms ?? Number.NEGATIVE_INFINITY;
        const byTimestamp = new Map(
          points.map((point) => [point.timestamp_ms, point]),
        );
        for (const point of [...byTimestamp.values()].sort(
          (left, right) => left.timestamp_ms - right.timestamp_ms,
        )) {
          if (point.timestamp_ms < latestHistoryTimestamp) continue;
          infrastructure.indicatorManager.updateIndicatorSeriesPoint(
            indicator._id,
            point,
          );
        }
      }
      deferredIndicatorPoints.clear();
      indicatorPanesReady = true;
    });
  }

  async function syncBacktestOverlayTarget(): Promise<void> {
    const paneHtmlElement =
      await infrastructure.chartManager.getPaneHtmlElement(0);
    measurement.setMeasurementPaneElement(paneHtmlElement);
    state.backtestOverlayTarget = paneHtmlElement
      ? getOrCreatePaneOverlayWrapper(paneHtmlElement)
      : null;
  }

  function onWheelPassive(): void {
    state.lastWheelTs = performance.now();
    if (state.wheelSettleTimer !== null) {
      clearTimeout(state.wheelSettleTimer);
    }
    state.wheelSettleTimer = setTimeout(() => {
      state.wheelSettleTimer = null;
      if (state.latestVisibleRange) {
        onVisibleLogicalRangeChange(state.latestVisibleRange);
      }
    }, WHEEL_SETTLE_MS + 20);
  }

  function scheduleIndicatorFlush(): void {
    if (state.indicatorFlushRafId !== null) return;
    state.indicatorFlushRafId = requestAnimationFrame(() => {
      state.indicatorFlushRafId = null;
      flushIndicatorUpdates();
    });
  }

  function flushIndicatorUpdates(): void {
    if (state.pendingIndicatorMessages.size === 0) return;

    for (const message of state.pendingIndicatorMessages.values()) {
      const indicatorId = message.clientIndicatorId;
      const point = indicatorsStore.handleLiveUpdate(message);
      if (!point || !state.isReady) continue;
      infrastructure.indicatorManager.updateIndicatorSeriesPoint(
        indicatorId,
        point,
      );
    }
    state.pendingIndicatorMessages.clear();
  }

  function renderCandlesticks(
    data: readonly ChartCandle[],
    { scrollToRealtime = false }: RenderCandlestickOptions = {},
  ): void {
    if (!state.isReady) {
      pendingRender = { scrollToRealtime };
      return;
    }
    const minMove = getMinMove();
    if (minMove && minMove > 0) {
      state.seriesOptions.priceFormat = {
        type: 'price',
        minMove,
        precision: Math.log10(1 / minMove),
      };
    }

    state.ohlcSeriesRef = infrastructure.addCandlestickData(
      data,
      state.seriesOptions,
    );
    void syncBacktestOverlayTarget();
    refreshBacktestMarkers();

    if (scrollToRealtime) {
      infrastructure.scrollToRealTime();
      setTimeout(() => {
        state.shouldScrollToRealTime = false;
      }, 100);
    }
  }

  function updateCurrentCandle(candle: CandleUpdateMessage): void {
    candlesticksStore.updateCandle(candle);
    if (!state.isReady) return;
    infrastructure.updateCandlestick({
      timestamp_ms: candle.timestamp_ms,
      time: Math.floor(candle.timestamp_ms / 1000),
      open: candle.open,
      high: candle.high,
      low: candle.low,
      close: candle.close,
      volume: candle.volume,
    });
    refreshBacktestMarkers();
  }

  function getBacktestLoadedCandleRange(): LoadedCandleRange | null {
    if (candlesticksStore.data.length === 0) {
      return null;
    }

    const run = backtestOverlayStore.selectedRun;
    if (run?.request.execution.execution_mode === 'orders') {
      return orderCandleRange(
        candlesticksStore.data.map((candle) => candle.timestamp_ms),
        run.request.timeframe,
      );
    }
    let startMs = Number.POSITIVE_INFINITY;
    let endMs = Number.NEGATIVE_INFINITY;

    for (const candle of candlesticksStore.data) {
      startMs = Math.min(startMs, candle.timestamp_ms);
      endMs = Math.max(endMs, candle.timestamp_ms);
    }

    return { startMs, endMs };
  }

  function refreshBacktestMarkers(): void {
    if (!state.isReady) return;
    const range = getBacktestLoadedCandleRange();

    if (
      !backtestOverlayStore.selectedRun ||
      backtestOverlayStore.tradesHidden ||
      !backtestOverlayStore.matchesChart ||
      !canShowBacktest() ||
      !range
    ) {
      infrastructure.setCandlestickMarkers([]);
      infrastructure.setCandlestickProtectiveLines([]);
      return;
    }

    const trades = backtestOverlayStore.getClosedTradesForRange(
      range.startMs,
      range.endMs,
    );
    infrastructure.setCandlestickMarkers(
      buildBacktestTradeMarkers(trades, range, getMinMove()),
    );
    infrastructure.setCandlestickProtectiveLines([
      ...buildBacktestLimitLines(
        backtestOverlayStore.selectedRun.diagnostics?.order_events,
        range,
        backtestOverlayStore.selectedRun.request.end_ms,
      ),
      ...buildBacktestEntryLines(trades, range),
      ...buildOpenPositionEntryLines(
        backtestOverlayStore.fills,
        range,
        backtestOverlayStore.selectedRun.request.end_ms,
      ),
      ...buildBacktestProtectiveLineSegments(trades, range.candleStartsMs),
    ]);
  }

  function removeBacktestOverlay(): void {
    backtestOverlayStore.clearOverlay();
    refreshBacktestMarkers();
  }

  function onCrosshairMove(param: MouseEventParams<Time>): void {
    try {
      const validCrosshairPoint = isValidCrosshairPoint(param);
      if (!validCrosshairPoint) {
        return;
      }

      state.latestCrosshairParam = param;
      if (state.crosshairRafId !== null) return;

      state.crosshairRafId = requestAnimationFrame(() => {
        state.crosshairRafId = null;
        const current = state.latestCrosshairParam;
        if (!current) return;

        const bar = state.ohlcSeriesRef
          ? current.seriesData.get(state.ohlcSeriesRef)
          : null;
        if (!isOhlcLegendPoint(bar)) return;

        updateLegend(bar);
        if (canReadIndicators()) {
          const series = infrastructure.getSeries();
          state.indicatorReadouts = Object.fromEntries(
            indicatorsStore.all.map((indicator) => [
              indicator._id,
              readIndicatorValues(indicator, current, series),
            ]),
          );
        }
      });
    } catch (error) {
      console.log('Error in crosshair move handler:', error);
    }
  }

  function updateLegend(bar: OhlcLegendPoint): void {
    const elements = getLegendElements();
    if (elements.legendOpen instanceof HTMLElement) {
      elements.legendOpen.textContent = String(bar.open ?? '-');
    }
    if (elements.legendHigh instanceof HTMLElement) {
      elements.legendHigh.textContent = String(bar.high ?? '-');
    }
    if (elements.legendLow instanceof HTMLElement) {
      elements.legendLow.textContent = String(bar.low ?? '-');
    }
    if (elements.legendClose instanceof HTMLElement) {
      elements.legendClose.textContent = String(bar.close ?? '-');
    }
  }

  function resetIndicatorReadouts(): void {
    state.latestCrosshairParam = null;
    state.indicatorReadouts = {};
  }

  function onVisibleLogicalRangeChange(
    newVisibleLogicalRange: ChartLogicalRange | null,
  ): void {
    state.latestVisibleRange = newVisibleLogicalRange;
    if (state.visibleRangeRafId !== null) return;

    state.visibleRangeRafId = requestAnimationFrame(() => {
      state.visibleRangeRafId = null;
      const range = state.latestVisibleRange;
      if (!range) return;

      const ohlc = infrastructure.getSeries().get('ohlc');
      if (!ohlc) return;

      const barsInfo = ohlc.series.barsInLogicalRange(range);
      if (barsInfo === null) return;
      const now = performance.now();
      if (now - state.lastWheelTs < WHEEL_SETTLE_MS) {
        return;
      }

      requestOlderHistory({
        barsBefore: barsInfo.barsBefore,
        barsAfter: barsInfo.barsAfter,
        nowMs: now,
        scrollToRealtime: state.shouldScrollToRealTime,
      });
    });
  }

  function isValidCrosshairPoint(
    param: MouseEventParams<Time> | undefined,
  ): param is MouseEventParams<Time> & { time: Time; point: Point } {
    return (
      param !== undefined &&
      param.time !== undefined &&
      param.point !== undefined &&
      param.point.x >= 0 &&
      param.point.y >= 0
    );
  }

  function dispose() {
    cancelFontWait();
    state.isReady = false;
    indicatorPanesReady = false;
    deferredIndicatorPoints.clear();
    pendingRender = null;
    for (const id of [
      state.crosshairRafId,
      state.visibleRangeRafId,
      state.indicatorFlushRafId,
    ]) {
      if (id !== null) cancelAnimationFrame(id);
    }
    state.crosshairRafId =
      state.visibleRangeRafId =
      state.indicatorFlushRafId =
        null;
    state.pendingIndicatorMessages.clear();
    if (state.indicatorMessageHandler) {
      wsService.off('indicatorReplayRange', indicatorsStore.recoverReplayRange);
      wsService.off('indicatorUpdate', state.indicatorMessageHandler);
      state.indicatorMessageHandler = null;
    }
    if (state.wheelSettleTimer !== null) clearTimeout(state.wheelSettleTimer);
    state.wheelSettleTimer = null;
    measurement.dispose();
    getChartContainer()?.removeEventListener('wheel', onWheelPassive);
  }
  return {
    state,
    initializeChartComponent,
    countdown: createCandleCountdown((title) => {
      infrastructure.chartManager.updateSeriesOptions('ohlc', { title });
    }),
    renderCandlesticks,
    updateCurrentCandle,
    refreshBacktestMarkers,
    removeBacktestOverlay,
    onWheelPassive,
    resetIndicatorReadouts,
    dispose,
  };
}
