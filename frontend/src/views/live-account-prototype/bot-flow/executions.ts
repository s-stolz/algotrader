type RunChange = { at: number; reason: string };
export type BotExecution = {
  number: number;
  start: RunChange;
  stop: RunChange | null;
};

export function newExecution(
  number: number,
  startedAt = Date.now(),
): BotExecution {
  return {
    number,
    start: { at: startedAt, reason: 'Manual start' },
    stop: null,
  };
}

export function sampleExecutions(crossover: boolean): BotExecution[] {
  const yesterday = new Date();
  yesterday.setUTCDate(yesterday.getUTCDate() - 1);
  yesterday.setUTCHours(9, 30, 0, 0);
  const started = yesterday.getTime();
  const latest = newExecution(crossover ? 4 : 2, started);
  if (!crossover)
    latest.stop = { at: started + 1800000, reason: 'Manual stop' };
  const earlier = newExecution(latest.number - 1, started - 86400000);
  earlier.stop = { at: earlier.start.at + 3600000, reason: 'Manual stop' };
  return [latest, earlier];
}
