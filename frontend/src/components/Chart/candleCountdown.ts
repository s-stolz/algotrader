import { timeframeToMinutes } from '@/utils/timeframes';

export function createCandleCountdown(setTitle: (title: string) => void) {
  let closeTime = 0;
  let timer: ReturnType<typeof setTimeout> | undefined;
  let title = '';

  function display(next: string) {
    if (next === title) return;
    title = next;
    setTitle(next);
  }

  function clear() {
    clearTimeout(timer);
    closeTime = 0;
    display('');
  }

  function refresh() {
    const remaining = closeTime - Date.now();
    if (remaining <= 0) {
      clear();
      return;
    }
    const seconds = Math.ceil(remaining / 1000);
    const hours = Math.floor(seconds / 3600);
    const mm = String(Math.floor(seconds / 60) % 60).padStart(2, '0');
    const ss = String(seconds % 60).padStart(2, '0');
    display(hours ? `${hours}:${mm}:${ss}` : `${mm}:${ss}`);
    timer = setTimeout(refresh, remaining % 1000 || 1000);
  }

  function observe(openTime: number, timeframe: string) {
    const next = openTime + timeframeToMinutes(timeframe) * 60_000;
    if (next <= closeTime || next <= Date.now()) return;
    clearTimeout(timer);
    closeTime = next;
    refresh();
  }

  return { observe, clear };
}
