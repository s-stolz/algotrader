import { IncomingMessage } from 'node:http';
import { Socket } from 'node:net';
import { describe, expect, it } from 'vitest';

import { createDevServerProxy } from '@/viteProxy';

describe('Vite development proxy configuration', () => {
  it('uses container HTTP ports for every default API target', () => {
    const proxy = createDevServerProxy({});
    for (const target of Object.values(proxy)) {
      expect(new URL(String(target.target)).port).toBe('8080');
    }
  });
  it('proxies public backtester API calls to the backtester service', () => {
    const proxy = createDevServerProxy({
      VITE_PROXY_BACKTESTER_TARGET: 'http://backtester-api:8020',
    });
    const backtesterProxy = proxy['/api/backtester'];

    expect(backtesterProxy.target).toBe('http://backtester-api:8020');
    expect(backtesterProxy.changeOrigin).toBe(true);
    expect(
      backtesterProxy.rewrite?.('/api/backtester/backtests/run-123/trades'),
    ).toBe('/backtests/run-123/trades');
  });

  it('derives the default backtester target from API host and port env', () => {
    const proxy = createDevServerProxy({
      BACKTESTER_API_HOST: 'backtester-api',
      BACKTESTER_API_PORT: '8020',
    });

    expect(proxy['/api/backtester'].target).toBe('http://backtester-api:8020');
  });
  it('routes broker discovery and history requests through their service proxies', () => {
    const proxy = createDevServerProxy({});
    expect(proxy['/api/broker'].target).toBe('http://broker-service:8080');
    expect(proxy['/api/ingestion'].target).toBe(
      'http://ingestion-service:8080',
    );
    expect(proxy['/api/broker'].rewrite?.('/api/broker/connection')).toBe(
      '/connection',
    );
    expect(
      proxy['/api/ingestion'].rewrite?.('/api/ingestion/history-downloads'),
    ).toBe('/history-downloads');
  });
});

describe('workspace API access', () => {
  const proxies = createDevServerProxy({});
  it.each([
    ['/api/broker/accounts/actions', false],
    ['/api/broker/accounts/actions/readback', false],
    ['/api/broker/%61ccounts/actions?x=1', false],
    ['/api/data-accessor/manual-actions', false],
    ['/api/data-accessor/manual-actions/123', false],
    ['/api/data-accessor/markets/../manual-actions', false],
    ['/api/data-accessor/candles/%2e%2e/manual-actions', false],
    ['/api/broker/connection', true],
    ['/api/broker/connections', true],
    ['/api/broker/connections/', false],
    ['/api/broker/connections/123', false],
    ['/api/broker/connectionss', false],
    ['/api/broker/symbols/', true],
    ['/api/broker/setup/instruments/123?account_id=1', true],
    ['/api/data-accessor/markets?exchange=CSV', true],
    ['/api/data-accessor/markets/id/1/coverage', true],
    ['/api/data-accessor/candles/Gold%20Spot?timeframe=M5', true],
    ['/api/data-accessor/candles/upload', true],
    ['/api/live/actions', true],
    ['/api/live/actions/123', true],
  ] as const)('checks forwarding for %s', async (url, allowed) => {
    const prefix = url.split('/').slice(0, 3).join('/');
    const proxy = proxies[prefix];
    const request = new IncomingMessage(new Socket());
    request.url = url;
    const result = await proxy.bypass?.(request, undefined, proxy);
    expect(result).toBe(allowed ? undefined : false);
  });
});
