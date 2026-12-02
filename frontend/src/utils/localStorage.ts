export const STORAGE_KEYS = {
  INDICATORS: 'algotrader_indicators',
  RUN_INDICATOR_STYLES: 'algotrader_run_indicator_styles',
  CURRENT_MARKET: 'algotrader_current_market',
  CURRENT_TIMEFRAME: 'algotrader_current_timeframe',
  HIDDEN_TRADE_RUN: 'algotrader_hidden_trade_run',
  SELECTED_BACKTEST_RUN: 'algotrader_selected_backtest_run',
} as const;

export type StorageKey =
  (typeof STORAGE_KEYS)[keyof typeof STORAGE_KEYS] | string;

export const getStoredState = <T>(
  key: StorageKey,
  defaultValue: T | null = null,
): T | null => {
  try {
    const item = localStorage.getItem(key);
    return item ? (JSON.parse(item) as T) : defaultValue;
  } catch (error) {
    console.warn(`Failed to parse localStorage key "${key}":`, error);
    return defaultValue;
  }
};

export const setStoredState = (key: StorageKey, value: unknown): void => {
  try {
    localStorage.setItem(key, JSON.stringify(value));
  } catch (error) {
    console.error(`Failed to save to localStorage key "${key}":`, error);
  }
};
