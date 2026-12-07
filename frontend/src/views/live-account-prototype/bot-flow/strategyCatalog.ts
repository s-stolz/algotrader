import { shallowRef } from 'vue';
import type { StrategyCatalogEntry } from '@/types/backtest/requests';
import type { BotParameter } from '../accounts';

export const demoStrategies = ['SMA crossover', 'Opening Range Breakout'];
export const demoRevisions: Record<string, string> = {
  'SMA crossover': 'sma_crossover · r2.13b6',
  'Opening Range Breakout': 'opening_range_breakout · r2.7c91',
};
export const catalog = shallowRef<StrategyCatalogEntry[] | null>(null);

export function registration(name: string) {
  return catalog.value?.find(
    (entry) => entry.strategy_id === name || entry.display_name === name,
  );
}

export function revisionFor(name: string, version: number) {
  const entry = registration(name);
  const label = entry?.display_name ?? name;
  return (
    (version === 2 && demoRevisions[label]) ||
    (entry?.strategy_id ?? name) + ' · v' + version
  );
}

export function installedRevision(name: string) {
  const entry = registration(name);
  if (entry) return revisionFor(name, entry.strategy_version);
  return catalog.value === null ? demoRevisions[name] : undefined;
}

export function parametersFromRun(
  values: Record<string, unknown>,
  entry?: StrategyCatalogEntry,
): BotParameter[] {
  return Object.entries(values).map(([key, value]) => {
    const field = entry?.parameters.find((p) => p.name === key);
    return {
      key,
      label: field?.display_name ?? key,
      kind:
        field?.input_format === 'time'
          ? 'time'
          : typeof value === 'boolean'
            ? 'boolean'
            : typeof value === 'number'
              ? 'number'
              : 'text',
      value: typeof value === 'string' ? value : JSON.stringify(value),
    };
  });
}
