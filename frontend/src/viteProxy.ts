import type { ProxyOptions } from 'vite';

type DevServerEnv = Record<string, string | undefined>;

function serviceTarget(
  env: DevServerEnv,
  explicitKey: string,
  hostKey: string,
  fallbackHost: string,
  portKey: string,
  fallbackPort: string,
): string {
  return (
    env[explicitKey] ||
    `http://${env[hostKey] || fallbackHost}:${env[portKey] || fallbackPort}`
  );
}

function allowRoutes(routes: RegExp): ProxyOptions['bypass'] {
  return (request) => {
    const path = request.url?.split('?')[0];
    if (!path || !routes.test(path)) return false;
  };
}

export function createDevServerProxy(
  env: DevServerEnv,
): Record<string, ProxyOptions> {
  return {
    '/api/live': {
      target: serviceTarget(
        env,
        'VITE_PROXY_LIVE_TARGET',
        'LIVE_TRADING_HOST',
        'live-trading-service',
        'LIVE_TRADING_PORT',
        '8080',
      ),
      changeOrigin: true,
      rewrite: (path) => path.replace(/^\/api\/live/, ''),
    },
    '/api/broker': {
      bypass: allowRoutes(
        /^\/api\/broker\/(connections?|symbols\/|setup\/instruments\/\d+)$/,
      ),
      target: serviceTarget(
        env,
        'VITE_PROXY_BROKER_TARGET',
        'BROKER_SERVICE_HOST',
        'broker-service',
        'BROKER_SERVICE_PORT',
        '8080',
      ),
      changeOrigin: true,
      rewrite: (path) => path.replace(/^\/api\/broker/, ''),
    },
    '/api/ingestion': {
      target: serviceTarget(
        env,
        'VITE_PROXY_INGESTION_TARGET',
        'INGESTION_API_HOST',
        'ingestion-service',
        'INGESTION_API_PORT',
        '8080',
      ),
      changeOrigin: true,
      rewrite: (path) => path.replace(/^\/api\/ingestion/, ''),
    },
    '/api/data-accessor': {
      bypass: allowRoutes(
        /^\/api\/data-accessor\/(markets(\/id\/\d+(\/coverage)?|\/[^/]+)?|candles\/[^/]+)$/,
      ),
      target: serviceTarget(
        env,
        'VITE_PROXY_DATA_ACCESSOR_TARGET',
        'DATABASE_ACCESSOR_HOST',
        'database-accessor-api',
        'DATABASE_ACCESSOR_PORT',
        '8080',
      ),
      changeOrigin: true,
      rewrite: (path) => path.replace(/^\/api\/data-accessor/, ''),
    },
    '/api/backtester': {
      target: serviceTarget(
        env,
        'VITE_PROXY_BACKTESTER_TARGET',
        'BACKTESTER_API_HOST',
        'backtester-api',
        'BACKTESTER_API_PORT',
        '8080',
      ),
      changeOrigin: true,
      rewrite: (path) => path.replace(/^\/api\/backtester/, ''),
    },
    '/api/indicator-api': {
      target: serviceTarget(
        env,
        'VITE_PROXY_INDICATOR_TARGET',
        'INDICATOR_API_HOST',
        'indicator-api',
        'INDICATOR_API_PORT',
        '8080',
      ),
      changeOrigin: true,
      rewrite: (path) => path.replace(/^\/api\/indicator-api/, ''),
    },
  };
}
