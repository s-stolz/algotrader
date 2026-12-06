// Simulated trading accounts for the chart drawer prototype.
export type ConnectionState =
  'Ready' | 'Disconnected' | 'Monitoring only' | 'Checking ownership';
export type Exposure = {
  id: string;
  symbol: string;
  side: string;
  units: number;
  origin: string;
  manager: string;
  pnl: number;
  price: number;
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
          price: 1.271,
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
          price: 1.0842,
          origin,
          manager: bot,
        },
        {
          id: 'P-284',
          symbol: 'GBP/USD',
          side: 'Sell',
          units: 5000,
          pnl: -16,
          price: 1.2705,
          origin: 'External',
          manager: 'Manual',
        },
        {
          id: 'P-280',
          symbol: 'USD/JPY',
          side: 'Buy',
          units: 2000,
          pnl: 10,
          price: 150.28,
          origin: 'Tokyo breakout · Execution 02',
          manager: 'Manual',
        },
      ];
  const orders: Exposure[] = live
    ? []
    : [
        {
          id: 'O-116',
          price: 1.08,
          symbol: 'EUR/USD',
          side: 'Buy limit',
          units: 2000,
          pnl: 0,
          origin,
          manager: bot,
        },
        {
          id: 'O-117',
          price: 0.657,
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
    strategy: live ? 'Opening Range Breakout' : 'SMA crossover',
    version: 2,
    timeframe: '15 min',
    sizing: '1% of account equity',
    parameters: live
      ? [
          { label: 'Range start (UTC)', value: '09:30' },
          { label: 'Range end (UTC)', value: '10:00' },
          { label: 'Session cutoff (UTC)', value: '16:00' },
        ]
      : [
          { label: 'Fast SMA', value: '5 bars' },
          { label: 'Slow SMA', value: '20 bars' },
        ],
    symbol: live ? 'GBP/USD' : 'EUR/USD',
    balance: live ? 25000 : 10000,
    positions,
    orders,
    running: !live,
    run: live ? 2 : 4,
    waiting: false,
    connection: 'Ready' as ConnectionState,
    commands: [] as Command[],
    deals: positions.map((row, i) => ({
      time: ['09:41:06', '09:36:14', '09:24:50'][i],
      symbol: row.symbol,
      side: row.side,
      units: row.units,
      origin: row.origin,
      position: row.id,
    })),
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
