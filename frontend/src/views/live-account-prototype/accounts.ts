// Disposable fixtures for comparing three Account panel layouts on the Chart route.
export type Exposure = {
  id: string;
  symbol: string;
  side: string;
  units: number;
  origin: string;
  manager: string;
  pnl: number;
};
export type Command = {
  symbol: string;
  id: string;
  action: string;
  status: string;
  units: number;
};

export function sampleAccount(live: boolean) {
  const bot = live ? 'Opening range' : 'London crossover';
  const origin = bot + ' · Execution 04';
  const positions: Exposure[] = live
    ? [
        {
          id: 'P-617',
          symbol: 'GBP/USD',
          side: 'Buy',
          units: 8000,
          pnl: 32,
          origin: 'External',
          manager: 'Manual',
        },
      ]
    : [
        {
          id: 'P-291',
          symbol: 'EUR/USD',
          side: 'Buy',
          units: 12000,
          pnl: 84,
          origin,
          manager: bot,
        },
        {
          id: 'P-284',
          symbol: 'GBP/USD',
          side: 'Sell',
          units: 5000,
          pnl: -16,
          origin: 'External',
          manager: 'Manual',
        },
        {
          id: 'P-280',
          symbol: 'USD/JPY',
          side: 'Buy',
          units: 2000,
          pnl: 10,
          origin: 'Tokyo breakout · Execution 02',
          manager: 'Manual',
        },
      ];
  const orders: Exposure[] = live
    ? []
    : [
        {
          id: 'O-116',
          symbol: 'EUR/USD',
          side: 'Buy limit',
          units: 2000,
          pnl: 0,
          origin,
          manager: bot,
        },
        {
          id: 'O-117',
          symbol: 'AUD/USD',
          side: 'Sell limit',
          units: 3000,
          pnl: 0,
          origin: 'External',
          manager: 'Manual',
        },
      ];
  return {
    identity: live ? 'Northbank · Live 8031' : 'Northbank · Demo 2048',
    mode: live ? 'Hedged' : 'Netted',
    bot,
    symbol: live ? 'GBP/USD' : 'EUR/USD',
    balance: live ? 25000 : 10000,
    positions,
    orders,
    running: !live,
    run: live ? 2 : 4,
    waiting: false,
    connection: 'Ready',
    commands: [] as Command[],
    deals: live
      ? ['GBP/USD · 8,000 bought · External']
      : [
          'EUR/USD · 12,000 bought · ' + origin,
          'GBP/USD · 5,000 sold · External',
        ],
    history: live
      ? ['Execution 02 · Stopped by user']
      : [
          'Execution 04 · EUR/USD buy filled · P-291',
          'Execution 04 · Fast average crossed above slow · Equity used $10,000',
        ],
  };
}
export type Account = ReturnType<typeof sampleAccount>;
export const format = (value: number) =>
  value.toLocaleString('en-US', { maximumFractionDigits: 2 });
