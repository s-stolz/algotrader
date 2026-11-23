import type { IndicatorUpdateMessage } from '@/types/contracts';
import type { IndicatorCoverageOptions, StoreIndicator } from './types';
import { getLoadedCandleRange } from './historyCoverage';
import {
  mergeIndicatorData,
  mergeLivePoint,
  replaceIndicatorData,
  retainLivePoint,
  trimDataToRange,
} from './historyData';

export function applyIndicatorUpdate(
  indicator: StoreIndicator,
  message: IndicatorUpdateMessage,
  coverage: IndicatorCoverageOptions | null,
) {
  const last = indicator.data.at(-1);
  if (
    message.snapshot &&
    !message.replay &&
    last &&
    message.timestamp_ms < last.timestamp_ms
  ) {
    const point = mergeLivePoint(null, message);
    if (
      point &&
      !indicator.data.some((item) => item.timestamp_ms === point.timestamp_ms)
    ) {
      replaceIndicatorData(
        indicator,
        mergeIndicatorData(indicator.data, [point], null),
      );
    }
    return null;
  }
  if (!message.replay) {
    const point = mergeLivePoint(indicator.lastLivePoint, message);
    return retainLivePoint(indicator, point);
  }

  const point = mergeLivePoint(null, message);
  if (!point) return null;
  const range = getLoadedCandleRange(coverage ?? {});
  if (!trimDataToRange([point], range).length) return null;
  replaceIndicatorData(
    indicator,
    mergeIndicatorData([point], indicator.data, null),
  );
  return null;
}
