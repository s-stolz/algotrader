import { useMarketsStore } from '../marketsStore';
import { useCurrentMarketStore } from '../currentMarketStore';

export function findLiveMarket(symbol: string, exchange: string | null) {
  const matches = useMarketsStore().visible.filter(
    (market) =>
      market.source_type === 'broker' &&
      market.symbol === symbol &&
      (!exchange || market.exchange === exchange),
  );
  return matches.length === 1 ? matches[0] : null;
}

export function resolveIndicatorInputs(
  chartMarketId: number,
  symbols: string[],
) {
  const chart = useMarketsStore().visible.find(
    (market) => market.symbol_id === chartMarketId,
  );
  if (chart?.source_type !== 'broker')
    throw new Error('Missing live chart market');
  return symbols.map((symbol) => {
    const market = findLiveMarket(symbol, chart.exchange);
    if (
      !market ||
      market.broker_provider !== chart.broker_provider ||
      market.broker_account_id !== chart.broker_account_id ||
      market.broker_environment !== chart.broker_environment
    )
      throw new Error(`Missing live indicator source ${symbol}`);
    return {
      symbol: market.symbol,
      market_id: market.symbol_id,
      exchange: market.exchange,
    };
  });
}

export function matchesCurrentBrokerMarket(marketId: number): boolean {
  const current = useCurrentMarketStore();
  return current.source_type === 'broker' && current.symbol_id === marketId;
}
