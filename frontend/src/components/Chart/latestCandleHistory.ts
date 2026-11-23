import type { ChartCandle } from '@/types/contracts';

// Preserve the live preview if storage is briefly unavailable. Cancellation
// belongs to the chart session, including a jump into historical mode.
export async function latestCandleHistory(
  load: () => Promise<readonly ChartCandle[]> | readonly ChartCandle[],
  signal: AbortSignal,
) {
  let delay = 500;
  while (true) {
    signal.throwIfAborted();
    try {
      return await load();
    } catch {
      signal.throwIfAborted();
      await new Promise<void>((resolve) => {
        const finish = () => {
          clearTimeout(timer);
          signal.removeEventListener('abort', finish);
          resolve();
        };
        const timer = setTimeout(finish, delay);
        signal.addEventListener('abort', finish, { once: true });
      });
      delay = Math.min(30000, delay * 2);
    }
  }
}
