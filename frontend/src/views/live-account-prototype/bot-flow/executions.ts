export type ExecutionEvent = { at: number; title: string; detail: string };
export type BotExecution = {
  number: number;
  startedAt: number;
  stoppedAt: number | null;
  events: ExecutionEvent[];
};

export function newExecution(
  number: number,
  startedAt = Date.now(),
): BotExecution {
  return {
    number,
    startedAt,
    stoppedAt: null,
    events: [
      {
        at: startedAt,
        title: 'Started',
        detail: 'Waiting for a fresh signal.',
      },
    ],
  };
}

export function sampleExecutions(crossover: boolean): BotExecution[] {
  const yesterday = new Date();
  yesterday.setUTCDate(yesterday.getUTCDate() - 1);
  yesterday.setUTCHours(9, 30, 0, 0);
  const started = yesterday.getTime();
  const latest = newExecution(crossover ? 4 : 2, started);
  if (crossover) {
    latest.events.push(
      {
        at: started + 600000,
        title: 'Buy signal',
        detail:
          'Fast SMA crossed above slow SMA. Account equity used for sizing was $10,000.',
      },
      {
        at: started + 666000,
        title: 'Buy filled',
        detail: '12,000 EUR/USD at 1.0842 · Position P-291',
      },
    );
  } else {
    latest.stoppedAt = started + 1800000;
    latest.events.push({
      at: latest.stoppedAt,
      title: 'Stopped by user',
      detail: 'No open positions or pending entries.',
    });
  }
  const earlier = newExecution(latest.number - 1, started - 86400000);
  earlier.stoppedAt = earlier.startedAt + 3600000;
  earlier.events.push({
    at: earlier.stoppedAt,
    title: 'Stopped by user',
    detail: 'No open positions or pending entries.',
  });
  return [latest, earlier];
}
