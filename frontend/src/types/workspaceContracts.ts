import { isNonEmptyString, isRecord } from './transportValues';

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
  time: string;
};

export type WorkspaceMessage = Envelope &
  (
    | { kind: 'gap' | 'reset' }
    | { kind: 'ready'; cursor: string }
    | (Delta &
        (
          | ActivityChange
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
  if (value.kind === 'balance') return isNonEmptyString(value.balance);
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
    (value.price === undefined || isNonEmptyString(value.price))
  );
}
