import { flushPromises } from '@vue/test-utils';
import { expect, it } from 'vitest';
import { deferred } from '../../../executionLogFixtures';
import { drawer, routes } from '../accountDrawerFixture';
import { press } from './botFlowFixture';

it('keeps the second Stop available while the first response is delayed', async () => {
  const delayed = deferred<Response>();
  const calls: string[] = [];
  const bots = ['BTCUSD', 'ETHUSD'].map((symbol, id) => ({
    id: id + 1,
    name: symbol,
    instrument_id: String(7 + id),
    configuration: { symbol, timeframe: 'M5', display_name: 'SMA crossover' },
    history: [
      { execution_id: 'run-' + symbol, started_ms: 100, ended_ms: null },
    ],
  }));
  const wrapper = await drawer(async (input, init) => {
    const path = String(input);
    if (path.endsWith('/connections')) return Response.json(routes);
    if (path.endsWith('/catalog'))
      return Response.json({ accounts: [routes[0]], strategies: [] });
    if (path.endsWith('/demo/42')) return Response.json(bots);
    if (path.endsWith('/stop')) {
      calls.push(JSON.parse(String(init?.body)).execution_id);
      return delayed.promise;
    }
    return Response.json({
      accountId: '42',
      environment: 'demo',
      positions: [],
      orders: [],
      deals: [],
    });
  });
  await flushPromises();
  await wrapper
    .get('[data-section="Bot"]')
    .trigger('keydown', { key: 'Enter' });
  await flushPromises();
  const stops = () =>
    wrapper.findAll('button').filter((button) => button.text() === 'Stop Bot');
  await stops()[0].trigger('click');
  await press('Confirm Stop');
  document
    .querySelector<HTMLElement>('.base-step-modal .n-card-header__close')!
    .click();
  await flushPromises();
  expect(calls).toEqual(['run-ETHUSD']);
  expect(stops()[0].element.disabled).toBe(true);
  expect(stops()[1].element.disabled).toBe(false);
  delayed.resolve(Response.json({ ...bots[1].history[0], ended_ms: 200 }));
  await flushPromises();
});
