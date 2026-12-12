import {
  isViewedAccount,
  type ViewedAccount,
  isBrokerConnection,
  isBrokerInstrument,
  isBrokerSymbol,
  type BrokerConnection,
  type BrokerInstrument,
  type BrokerSymbol,
} from '@/types/brokerContracts';
import { parseJsonResponse, withQuery } from './http';

const BASE_URL = '/api/broker';

export async function fetchAccounts(
  signal: AbortSignal,
): Promise<ViewedAccount[]> {
  const value = await parseJsonResponse(
    await fetch(BASE_URL + '/connections', { signal, cache: 'no-store' }),
    'Unable to load accounts',
  );
  if (!Array.isArray(value) || !value.every(isViewedAccount) || !value.length)
    throw new Error('No enrolled accounts');
  return value;
}

export async function fetchBrokerConnection(
  accountId?: string,
): Promise<BrokerConnection> {
  const value = await parseJsonResponse(
    await fetch(withQuery(`${BASE_URL}/connection`, { account_id: accountId })),
    'Unable to connect to the configured broker account',
  );
  if (
    !isBrokerConnection(value) ||
    (accountId && value.account_id !== accountId)
  )
    throw new Error('Invalid broker connection response');
  return value;
}

export async function fetchBrokerSymbols(
  accountId: string,
  environment?: BrokerConnection['environment'],
): Promise<BrokerSymbol[]> {
  const value = await parseJsonResponse(
    await fetch(`${BASE_URL}/symbols/`, {
      headers: {
        'X-Account-Id': accountId,
        ...(environment ? { 'X-Broker-Environment': environment } : {}),
      },
    }),
    'Unable to load broker instruments',
  );
  if (!Array.isArray(value) || !value.every(isBrokerSymbol)) {
    throw new Error('Invalid broker instruments response');
  }
  return value.filter((symbol) => symbol.enabled !== false);
}

export async function fetchBrokerInstrument(
  symbolId: number,
  accountId: string,
): Promise<BrokerInstrument> {
  const value = await parseJsonResponse(
    await fetch(
      withQuery(`${BASE_URL}/setup/instruments/${symbolId}`, {
        account_id: accountId,
      }),
    ),
    'Unable to verify broker instrument',
  );
  if (!isBrokerInstrument(value))
    throw new Error('Invalid broker instrument response');
  if (
    value.broker_symbol_id !== symbolId ||
    value.broker_account_id !== accountId
  ) {
    throw new Error('Broker instrument does not match the selected account');
  }
  return value;
}
