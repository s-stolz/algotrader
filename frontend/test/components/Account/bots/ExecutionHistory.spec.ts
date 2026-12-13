import { mount } from '@vue/test-utils';
import { expect, it } from 'vitest';

import ExecutionHistory from '@/components/Account/bots/ExecutionHistory.vue';

it('shows the protected position and cancelled remainder after a partial fill', () => {
  const entry = {
    boundary_ms: 1000,
    side: 'BUY',
    quantity: '0.05',
    fills: [],
  };
  const wrapper = mount(ExecutionHistory, {
    props: {
      runs: [
        {
          execution_id: '1',
          started_ms: 0,
          start_reason: 'Start',
          ended_ms: null,
          end_reason: null,
          trades: [
            {
              ...entry,
              command_id: '1',
              order_id: '12',
              resting: { action: 'submit', kind: 'LIMIT', price: '90000' },
              status: 'partial',
              remaining: '0.03',
              fills: [
                {
                  deal_id: '24',
                  order_id: '12',
                  position_id: '35',
                  quantity: '0.02',
                  price: '90000',
                  time: 2000,
                },
              ],
            },
            {
              ...entry,
              command_id: '2',
              resting: { action: 'protect', target: '35', remaining: '0.02' },
              status: 'accepted',
            },
            {
              ...entry,
              command_id: '3',
              order_id: '12',
              resting: { action: 'cancel', target: '12', remaining: '0.03' },
              status: 'cancelled',
            },
          ],
        },
      ],
    },
  });

  const history = wrapper.text().replace(/\s+/g, ' ');
  expect(history).toContain('submit LIMIT BUY 0.05 @ 90000');
  expect(history).toContain('0.03 remaining');
  expect(history).toContain('0.02 @ 90000');
  expect(history).toContain('protect BUY 0.02 · accepted');
  expect(history).toContain('Position 35');
  expect(history).toContain('cancel BUY 0.03 · cancelled');
});
