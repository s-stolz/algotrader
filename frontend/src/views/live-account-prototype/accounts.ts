import { sampleExecutions } from './bot-flow/executions';
import { sampleRisk } from './bot-flow/botRisk';

// Simulated trading accounts for the chart drawer prototype.
export type ConnectionState =
  'Ready' | 'Disconnected' | 'Monitoring only' | 'Checking ownership';
export type Exposure = {
  id: string;
  symbol: string;
  side: string;
  units: number;
  origin: string;
  botExecution?: { bot: string; number: number };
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

export type BotParameter = {
  label: string;
  value: string;
  kind: 'text' | 'number' | 'time' | 'boolean';
};

function sampleParameters(crossover: boolean): BotParameter[] {
  return crossover
    ? [
        { label: 'Fast SMA', value: '5', kind: 'number' },
        { label: 'Slow SMA', value: '20', kind: 'number' },
      ]
    : [
        { label: 'Range start (UTC)', value: '09:30', kind: 'time' },
        { label: 'Range end (UTC)', value: '10:00', kind: 'time' },
        { label: 'Session cutoff (UTC)', value: '16:00', kind: 'time' },
      ];
}

function sampleBot(name: string, symbol: string, crossover: boolean) {
  return {
    name,
    symbol,
    strategy: crossover ? 'SMA crossover' : 'Opening Range Breakout',
    version: 2,
    revision: crossover
      ? 'sma_crossover · r2.13b6'
      : 'opening_range_breakout · r2.7c91',
    execution: sampleRisk(),
    source: 'Chart',
    predecessor: '',
    timeframe: 'M15',
    parameters: sampleParameters(crossover),
    running: crossover,
    run: crossover ? 4 : 2,
    waiting: false,
    history: sampleExecutions(crossover),
  };
}
export type Bot = ReturnType<typeof sampleBot>;
const sampleInstruments = [
  'EUR/USD',
  'GBP/USD',
  'USD/JPY',
  'USD/CAD',
  'AUD/USD',
  'EUR/GBP',
];

export function sampleAccount(live: boolean) {
  const primary = live
    ? sampleBot('Opening range', 'GBP/USD', false)
    : sampleBot('London crossover', 'EUR/USD', true);
  if (live) primary.revision = 'opening_range_breakout · r2.5a30';
  const origin = primary.name + ' · Execution 04';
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
          botExecution: { bot: primary.name, number: 4 },
          manager: primary.name,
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
          botExecution: { bot: primary.name, number: 4 },
          manager: primary.name,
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
    environment: live ? 'live' : 'demo',
    instruments: [...sampleInstruments],
    identity: live ? 'Northbank · Live 8031' : 'Northbank · Demo 2048',
    mode: live ? 'Hedged' : 'Netted',
    bots: live
      ? [primary]
      : [primary, sampleBot('New York breakout', 'USD/CAD', false)],
    recoverySymbol: primary.symbol,
    balance: live ? 25000 : 10000,
    positions,
    orders,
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
  };
}
export type Account = ReturnType<typeof sampleAccount>;
export const format = (value: number) =>
  value.toLocaleString('en-US', { maximumFractionDigits: 2 });
