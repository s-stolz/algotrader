import { describe, expect, it } from 'vitest';
import { isBacktestRequestPayload } from '@/types/backtest/requests';
import { initialDraft } from '@/views/creation/creationRequest';

describe('saved commission settings', () => {
  it('accepts a fixed fee with an explicit lot size and rejects mixed fees', () => {
    const request = initialDraft();
    request.symbols = ['TEST'];
    request.strategy.strategy_id = 'sma_crossover';
    request.execution.round_turn_commission = {
      rate: 3.5,
      units_per_lot: 100000,
    };
    expect(isBacktestRequestPayload(request)).toBe(true);
    request.execution.commission_bps = 1;
    expect(isBacktestRequestPayload(request)).toBe(false);
  });
});
