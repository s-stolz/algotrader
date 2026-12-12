import { isNonEmptyString, isRecord } from './transportValues';

export interface ActionResult {
  commandId: string;
  targetId: string;
  action: 'close' | 'cancel';
  status: 'pending' | 'unknown' | 'confirmed' | 'rejected';
  reason?: string;
}
type Envelope = { type: 'workspace'; subscription: string };
type Delta = { cursor: string; previous: string };
type ActivityChange = {
  kind: 'deal' | 'order' | 'position';
  id: string;
  instrumentId: string;
  symbol: string;
  side: string;
  quantity: string;
  price?: string;
  stopLoss?: string;
  takeProfit?: string;
  time: string;
};

export type WorkspaceMessage = Envelope &
  (
    | { kind: 'gap' | 'reset' }
    | { kind: 'ready'; cursor: string }
    | (Delta &
        (
          | ActivityChange
          | {
              kind: 'valuation';
              time: string;
              equity: string;
              unrealized: string;
              usedMargin?: string;
              freeMargin?: string;
              stale: '0' | '1';
            }
          | ({ kind: 'action' } & ActionResult)
          | { kind: 'bot'; id: string }
          | { kind: 'removeOrder' | 'removePosition'; id: string }
          | { kind: 'balance'; balance: string }
        ))
  );

export function isWorkspaceMessage(value: unknown): value is WorkspaceMessage {
  if (
    !isRecord(value) ||
    value.type !== 'workspace' ||
    !isNonEmptyString(value.subscription)
  )
    return false;
  if (value.kind === 'gap' || value.kind === 'reset') return true;
  if (!isNonEmptyString(value.cursor)) return false;
  if (value.kind === 'ready') return true;
  if (!isNonEmptyString(value.previous)) return false;
  if (value.kind === 'valuation')
    return (
      isNonEmptyString(value.equity) &&
      isNonEmptyString(value.unrealized) &&
      isNonEmptyString(value.time) &&
      Number.isFinite(new Date(Number(value.time)).getTime()) &&
      (value.usedMargin === undefined || isNonEmptyString(value.usedMargin)) &&
      (value.freeMargin === undefined || isNonEmptyString(value.freeMargin)) &&
      (value.stale === '0' || value.stale === '1')
    );
  if (value.kind === 'balance') return isNonEmptyString(value.balance);
  if (value.kind === 'action')
    return (
      isNonEmptyString(value.commandId) &&
      isNonEmptyString(value.targetId) &&
      (value.action === 'close' || value.action === 'cancel') &&
      typeof value.status === 'string' &&
      ['pending', 'unknown', 'confirmed', 'rejected'].includes(value.status) &&
      (value.reason === undefined || typeof value.reason === 'string')
    );
  if (!isNonEmptyString(value.id)) return false;
  if (value.kind === 'bot') return /^[1-9][0-9]*$/.test(value.id);
  if (value.kind === 'removeOrder' || value.kind === 'removePosition')
    return true;
  return (
    (value.kind === 'deal' ||
      value.kind === 'position' ||
      value.kind === 'order') &&
    [
      value.instrumentId,
      value.symbol,
      value.side,
      value.quantity,
      value.time,
    ].every(isNonEmptyString) &&
    Number.isFinite(new Date(Number(value.time)).getTime()) &&
    (value.stopLoss === undefined || isNonEmptyString(value.stopLoss)) &&
    (value.takeProfit === undefined || isNonEmptyString(value.takeProfit)) &&
    (value.price === undefined || isNonEmptyString(value.price))
  );
}
