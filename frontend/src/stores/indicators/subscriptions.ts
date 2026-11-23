import type { IndicatorSnapshot } from '@/types/chartSnapshot';
import { getLoadedCandleRange } from './historyCoverage';
import { timeframeToMinutes } from '@/utils/timeframes';
import { reactive, type Ref } from 'vue';
import type {
  IndicatorDataPoint,
  IndicatorUpdateMessage,
} from '@/types/contracts';
import { wsService } from '@/utils/websocketService';
import { findLiveMarket, matchesCurrentBrokerMarket } from './marketSource';
import { IndicatorLiveCoverage } from './liveCoverage';
import { extractParameterValues } from './configuration';
import { applyIndicatorUpdate } from './liveUpdates';
import { toSubscriptionPayload } from './requests';
import type {
  IndicatorCoverageOptions,
  IndicatorLiveSubscription,
  IndicatorLiveSubscriptionInput,
  StoreIndicator,
} from './types';

export function createIndicatorSubscriptions(
  indicators: Map<string, StoreIndicator>,
  historicalMode: Ref<boolean>,
  defaultCoverageOptions: Ref<IndicatorCoverageOptions | null>,
) {
  const liveCoverage = new Map<string, IndicatorLiveCoverage>();
  const liveSubscriptions = reactive(
    new Map<string, IndicatorLiveSubscription>(),
  );
  function handleLiveUpdate(
    message: IndicatorUpdateMessage | null | undefined,
  ): IndicatorDataPoint | null {
    if (!message || message.type !== 'indicatorUpdate') return null;
    if (historicalMode.value) return null;
    if (!matchesCurrentBrokerMarket(message.market_id)) return null;
    const subscription = liveSubscriptions.get(message.clientIndicatorId);
    if (
      !subscription ||
      subscription.market_id !== message.market_id ||
      (message.generation !== undefined &&
        subscription.generation !== message.generation) ||
      (message.timeframe && message.timeframe !== subscription.timeframe)
    )
      return null;

    const indicator = indicators.get(message.clientIndicatorId);
    if (!indicator) return null;
    const coverage = defaultCoverageOptions.value;
    if (message.generation && (message.snapshot || !message.replay))
      liveCoverage.get(indicator._id)?.observe(message.timestamp_ms);
    const point = applyIndicatorUpdate(indicator, message, coverage);
    if (message.replay) liveCoverage.get(indicator._id)?.recordReplay(message);
    return point;
  }

  function recoverReplayRange(snapshot: IndicatorSnapshot) {
    const sub = liveSubscriptions.get(snapshot.clientIndicatorId);
    if (
      !snapshot.replayRange ||
      !sub ||
      historicalMode.value ||
      !matchesCurrentBrokerMarket(snapshot.market_id) ||
      sub.generation !== snapshot.generation ||
      sub.market_id !== snapshot.market_id ||
      sub.timeframe !== snapshot.timeframe
    )
      return;
    const range = getLoadedCandleRange(defaultCoverageOptions.value ?? {});
    const [first, last] = snapshot.replayRange;
    const step = timeframeToMinutes(sub.timeframe) * 60000;
    const start = Math.max(first, range?.oldestTimestampMs ?? first);
    const end = Math.min(last + step, range?.exclusiveEndMs ?? last + step);
    if (start < end)
      liveCoverage.get(snapshot.clientIndicatorId)?.recover(start, end);
  }

  async function subscribeIndicatorLive(
    _id: string,
    {
      symbol,
      timeframe,
      exchange = null,
      indicatorId,
      parameters = {},
      historyEndMs,
    }: IndicatorLiveSubscriptionInput,
  ): Promise<void> {
    if (
      !_id ||
      !symbol ||
      !timeframe ||
      indicatorId == null ||
      indicators.get(_id)?.info.supports_live === false
    )
      return;

    const market = findLiveMarket(symbol, exchange);
    if (!market || historicalMode.value) return;
    const payload: IndicatorLiveSubscription = {
      generation: crypto.randomUUID(),
      market_id: market.symbol_id,
      symbol,
      timeframe,
      exchange,
      indicatorId,
      parameters,
      clientIndicatorId: _id,
    };

    liveCoverage.get(_id)?.stop();
    const indicator = indicators.get(_id);
    if (indicator)
      liveCoverage.set(
        _id,
        new IndicatorLiveCoverage(indicator, payload, historyEndMs),
      );
    liveSubscriptions.set(_id, payload);
    try {
      await wsService.send(
        'subscribeIndicator',
        toSubscriptionPayload(payload),
      );
    } catch (error) {
      console.error('Failed to subscribe indicator stream:', error);
    }
  }

  async function unsubscribeIndicatorLive(_id: string): Promise<void> {
    const payload = liveSubscriptions.get(_id);
    if (!payload) return;
    liveCoverage.get(_id)?.stop();
    liveCoverage.delete(_id);

    try {
      await wsService.send(
        'unsubscribeIndicator',
        toSubscriptionPayload(payload),
      );
    } catch (error) {
      console.error('Failed to unsubscribe indicator stream:', error);
    } finally {
      if (liveSubscriptions.get(_id) === payload) liveSubscriptions.delete(_id);
    }
  }

  async function unsubscribeAllLive(): Promise<void> {
    await Promise.all(
      [...liveSubscriptions.keys()].map(unsubscribeIndicatorLive),
    );
  }

  async function resubscribeAllLive(
    symbol: string | null | undefined,
    timeframe: string | null | undefined,
    exchange: string | null = null,
  ): Promise<void> {
    if (!symbol || !timeframe) return;

    await unsubscribeAllLive();
    for (const indicator of indicators.values()) {
      await subscribeIndicatorLive(indicator._id, {
        symbol,
        timeframe,
        exchange,
        indicatorId: indicator.indicatorId,
        parameters: extractParameterValues(indicator.parameters),
      });
    }
  }

  return {
    liveSubscriptions,
    handleLiveUpdate,
    recoverReplayRange,
    subscribeIndicatorLive,
    unsubscribeIndicatorLive,
    unsubscribeAllLive,
    resubscribeAllLive,
  };
}
