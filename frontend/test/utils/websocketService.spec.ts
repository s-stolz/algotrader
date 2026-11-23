import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

class MockWebSocket {
  static readonly CONNECTING = 0;
  static readonly OPEN = 1;
  static readonly CLOSED = 3;

  readonly url: string;
  readyState = MockWebSocket.CONNECTING;
  sentMessages: string[] = [];
  onopen: ((event: Event) => void) | null = null;
  onmessage: ((event: MessageEvent<string>) => void) | null = null;
  onerror: ((event: Event) => void) | null = null;
  onclose: ((event: CloseEvent) => void) | null = null;

  constructor(url: string) {
    this.url = url;
    mockSockets.push(this);
  }

  send(message: string) {
    this.sentMessages.push(message);
  }

  close() {
    this.readyState = MockWebSocket.CLOSED;
    this.onclose?.(new Event('close') as CloseEvent);
  }

  open() {
    this.readyState = MockWebSocket.OPEN;
    this.onopen?.(new Event('open'));
  }

  receive(data: string) {
    this.onmessage?.({ data } as MessageEvent<string>);
  }

  fail(event = new Event('error')) {
    this.onerror?.(event);
  }
}

let mockSockets: MockWebSocket[] = [];

const loadService = async () => {
  vi.resetModules();
  return import('@/utils/websocketService');
};

describe('WebSocket service', () => {
  beforeEach(() => {
    mockSockets = [];
    vi.stubGlobal('WebSocket', MockWebSocket);
  });

  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it('delivers both SMA snapshot timestamps before the next revision', async () => {
    const { wsService } = await loadService();
    const point = vi.fn();
    wsService.on('indicatorUpdate', point);
    wsService.connect('ws://example.test');
    const [socket] = mockSockets;
    socket.open();
    const identity = {
      market_id: 1,
      generation: 'join',
      timeframe: 'M1',
      symbol: 'BTCUSD',
      clientIndicatorId: 'local',
      streamId: 'sma',
    };
    const previous = { timestamp_ms: 60000, values: { sma: 59823.38 } };
    const current = { timestamp_ms: 120000, values: { sma: 59809.17 } };
    socket.receive(
      JSON.stringify({
        ...identity,
        type: 'indicatorSnapshot',
        cursor: '8-0',
        points: [previous, current],
      }),
    );
    socket.receive(
      JSON.stringify({
        ...identity,
        type: 'indicatorUpdate',
        ...current,
        values: { sma: 59810 },
      }),
    );
    expect(
      point.mock.calls.map(([message]) => [
        message.timestamp_ms,
        message.values.sma,
        message.generation,
      ]),
    ).toEqual([
      [60000, 59823.38, 'join'],
      [120000, 59809.17, 'join'],
      [120000, 59810, 'join'],
    ]);
    wsService.close();
  });

  it('delivers an overflow replay range even with an empty snapshot', async () => {
    const { wsService } = await loadService();
    const replay = vi.fn();
    wsService.on('indicatorReplayRange', replay);
    wsService.connect('ws://example.test');
    const [socket] = mockSockets;
    const frame = {
      market_id: 1,
      generation: 'join',
      timeframe: 'M1',
      symbol: 'EURUSD',
      clientIndicatorId: 'basket',
      streamId: 'stream',
      type: 'indicatorSnapshot',
      cursor: '3-0',
      points: [],
      replayRange: [60000, 120000],
    };
    socket.receive(JSON.stringify(frame));
    socket.receive(JSON.stringify({ ...frame, replayRange: [120000, 60000] }));
    expect(replay.mock.calls).toEqual([[frame]]);
    wsService.close();
  });

  it('restores valid stages without regressions or lifecycle refreshes', async () => {
    vi.spyOn(console, 'warn').mockImplementation(() => {});
    const { wsService } = await loadService();
    const progress = vi.fn();
    const changed = vi.fn();
    wsService.on('backtestProgress', progress);
    wsService.on('backtestChanged', changed);
    wsService.connect('ws://example.test');
    const [socket] = mockSockets;
    socket.open();
    const send = (run_id: string, stage: string) =>
      socket.receive(
        JSON.stringify({
          type: 'backtestProgress',
          run_id,
          stage,
        }),
      );
    send('run-a', 'simulating');
    send('run-a', 'loading_data');
    send('run-a', 'simulating');
    send('run-a', 'unknown');
    send('', 'saving');
    expect(progress).toHaveBeenCalledTimes(1);
    expect(wsService.backtestProgress.get('run-a')?.stage).toBe('simulating');
    send('run-b', 'loading_data');
    send('run-a', 'saving');
    expect(wsService.backtestProgress.get('run-b')?.stage).toBe('loading_data');
    expect(wsService.backtestProgress.get('run-a')?.stage).toBe('saving');
    expect(changed).not.toHaveBeenCalled();
    wsService.connect('ws://example.test');
    mockSockets[1].open();
    mockSockets[1].receive(
      JSON.stringify({
        type: 'backtestProgress',
        run_id: 'run-a',
        stage: 'preparing_indicators',
      }),
    );
    expect(wsService.backtestProgress.get('run-a')?.stage).toBe('saving');
    wsService.close();
  });

  it('accepts advancing candle counts but rejects stale or invalid snapshots', async () => {
    vi.spyOn(console, 'warn').mockImplementation(() => {});
    const { wsService } = await loadService();
    const progress = vi.fn();
    const changed = vi.fn();
    wsService.on('backtestProgress', progress);
    wsService.on('backtestChanged', changed);
    wsService.connect('ws://example.test');
    const [socket] = mockSockets;
    socket.open();
    const send = (
      processed_candles: unknown,
      total_candles: unknown,
      stage = 'simulating',
    ) =>
      socket.receive(
        JSON.stringify({
          type: 'backtestProgress',
          run_id: 'run-a',
          stage,
          processed_candles,
          total_candles,
        }),
      );
    send(0, 20000);
    send(5000, 20000);
    send(0, 20000);
    send(5000, 20000);
    send(undefined, undefined);
    send(10000, 30000);
    send(-1, 20000);
    send(30000, 20000);
    send(1.5, 20000);
    send(10000, undefined);
    send(10000, 20000);
    expect(progress).toHaveBeenCalledTimes(3);
    expect(wsService.backtestProgress.get('run-a')?.processed_candles).toBe(
      10000,
    );
    send(undefined, undefined, 'calculating_results');
    send(15000, 20000);
    expect(progress).toHaveBeenCalledTimes(4);
    expect(wsService.backtestProgress.get('run-a')?.stage).toBe(
      'calculating_results',
    );
    expect(changed).not.toHaveBeenCalled();
    wsService.close();
  });

  it('waits for readiness before sending JSON payloads', async () => {
    const { wsService } = await loadService();

    const readyHandler = vi.fn();
    wsService.on('ready', readyHandler);
    wsService.connect('ws://example.test');

    const [socket] = mockSockets;
    const sendPromise = wsService.send('subscribeCandles', {
      symbol: 'EURUSD',
      timeframe: 'M1',
    });

    expect(socket.sentMessages).toEqual([]);

    socket.open();
    await sendPromise;

    expect(readyHandler).toHaveBeenCalledTimes(1);
    expect(socket.sentMessages).toEqual([
      JSON.stringify({
        type: 'subscribeCandles',
        symbol: 'EURUSD',
        timeframe: 'M1',
      }),
    ]);
  });

  it('dispatches only validated inbound candle and indicator updates', async () => {
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {});
    const { wsService } = await loadService();

    const readyHandler = vi.fn();
    const candleHandler = vi.fn();
    const indicatorHandler = vi.fn();

    wsService.on('ready', readyHandler);
    wsService.on('candleUpdate', candleHandler);
    wsService.on('indicatorUpdate', indicatorHandler);
    wsService.connect('ws://example.test');

    const [socket] = mockSockets;
    socket.open();

    socket.receive(
      JSON.stringify({
        type: 'candleUpdate',
        market_id: 1,
        symbol: 'EURUSD',
        timeframe: 'M1',
        timestamp_ms: 1_700_000_000_000,
        open: 1,
        high: 2,
        low: 0.5,
        close: 1.5,
        volume: 10,
      }),
    );
    socket.receive(
      JSON.stringify({
        type: 'indicatorUpdate',
        market_id: 1,
        clientIndicatorId: 'client-1',
        timestamp_ms: 1_700_000_000_000,
        values: { sma: 1.2, signal: null },
      }),
    );

    socket.receive(
      JSON.stringify({ type: 'candleUpdate', market_id: 1, symbol: 'EURUSD' }),
    );
    socket.receive(
      JSON.stringify({
        type: 'indicatorUpdate',
        market_id: 1,
        clientIndicatorId: 'client-1',
      }),
    );
    socket.receive(JSON.stringify({ type: 'ready' }));

    expect(() => socket.receive('not json')).not.toThrow();

    expect(readyHandler).toHaveBeenCalledTimes(1);
    expect(candleHandler).toHaveBeenCalledOnce();
    expect(candleHandler).toHaveBeenCalledWith({
      type: 'candleUpdate',
      market_id: 1,
      symbol: 'EURUSD',
      timeframe: 'M1',
      timestamp_ms: 1_700_000_000_000,
      open: 1,
      high: 2,
      low: 0.5,
      close: 1.5,
      volume: 10,
    });
    expect(indicatorHandler).toHaveBeenCalledOnce();
    expect(indicatorHandler).toHaveBeenCalledWith({
      type: 'indicatorUpdate',
      market_id: 1,
      clientIndicatorId: 'client-1',
      timestamp_ms: 1_700_000_000_000,
      values: { sma: 1.2, signal: null },
    });
    expect(warn).toHaveBeenCalled();
  });

  it('accepts server acknowledgements without warning or update dispatch', async () => {
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {});
    const { wsService } = await loadService();

    const candleHandler = vi.fn();
    const indicatorHandler = vi.fn();

    wsService.on('candleUpdate', candleHandler);
    wsService.on('indicatorUpdate', indicatorHandler);
    wsService.connect('ws://example.test');

    const [socket] = mockSockets;
    socket.open();

    socket.receive(
      JSON.stringify({
        type: 'subscribed',
        market_id: 1,
        symbol: 'EURUSD',
        timeframe: 'M1',
      }),
    );
    socket.receive(
      JSON.stringify({
        type: 'indicatorSubscribed',
        market_id: 1,
        symbol: 'EURUSD',
        timeframe: 'M1',
        indicatorId: 1,
        clientIndicatorId: 'client-1',
        streamId: null,
      }),
    );
    socket.receive(
      JSON.stringify({
        type: 'indicatorUnsubscribed',
        market_id: 1,
        symbol: 'EURUSD',
        timeframe: 'M1',
        indicatorId: 1,
        clientIndicatorId: 'client-1',
      }),
    );

    expect(warn).not.toHaveBeenCalled();
    expect(candleHandler).not.toHaveBeenCalled();
    expect(indicatorHandler).not.toHaveBeenCalled();
  });

  it('preserves validated historical replay markers on indicator updates', async () => {
    vi.spyOn(console, 'warn').mockImplementation(() => {});
    const { wsService } = await loadService();
    const handler = vi.fn();
    wsService.on('indicatorUpdate', handler);
    wsService.connect('ws://example.test');
    mockSockets[0].open();
    const message = {
      type: 'indicatorUpdate',
      market_id: 1,
      clientIndicatorId: 'strength',
      timestamp_ms: 1_700_000_000_000,
      values: { EUR: 1.5 },
      replay: true,
    };
    mockSockets[0].receive(JSON.stringify(message));
    mockSockets[0].receive(JSON.stringify({ ...message, replay: 'true' }));
    expect(handler).toHaveBeenCalledOnce();
    expect(handler).toHaveBeenCalledWith(message);
    wsService.close();
  });

  it('emits server error messages without classifying them as invalid', async () => {
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {});
    const error = vi.spyOn(console, 'error').mockImplementation(() => {});
    const { wsService } = await loadService();

    const serverErrorHandler = vi.fn();

    wsService.on('serverError', serverErrorHandler);
    wsService.connect('ws://example.test');

    const [socket] = mockSockets;
    socket.open();

    socket.receive(
      JSON.stringify({
        type: 'error',
        error: 'Missing symbol or timeframe',
      }),
    );

    expect(warn).not.toHaveBeenCalled();
    expect(error).toHaveBeenCalledWith(
      'WebSocket server error:',
      'Missing symbol or timeframe',
    );
    expect(serverErrorHandler).toHaveBeenCalledWith({
      type: 'error',
      error: 'Missing symbol or timeframe',
    });
  });

  it('forwards errors, removes listeners, and emits disconnect on close', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => {});
    const { wsService } = await loadService();

    const errorHandler = vi.fn();
    const disconnectedHandler = vi.fn();
    const removedHandler = vi.fn();

    wsService.on('error', errorHandler);
    wsService.on('disconnected', disconnectedHandler);
    wsService.on('disconnected', removedHandler);
    wsService.off('disconnected', removedHandler);
    wsService.connect('ws://example.test');

    const [socket] = mockSockets;
    const errorEvent = new Event('error');
    socket.fail(errorEvent);
    wsService.close();

    expect(errorHandler).toHaveBeenCalledWith(errorEvent);
    expect(disconnectedHandler).toHaveBeenCalledOnce();
    expect(removedHandler).not.toHaveBeenCalled();
    expect(socket.readyState).toBe(MockWebSocket.CLOSED);
  });
  it('reconnects and restores only subscriptions still desired while offline', async () => {
    vi.useFakeTimers();
    const { wsService } = await loadService();
    wsService.connect('ws://example.test');
    mockSockets[0].open();
    await wsService.send('subscribeBacktests');
    await wsService.send('subscribeCandles', {
      symbol: 'EURUSD',
      timeframe: 'M1',
    });
    mockSockets[0].close();
    await wsService.send('unsubscribeCandles', {
      symbol: 'EURUSD',
      timeframe: 'M1',
    });
    await vi.advanceTimersByTimeAsync(500);
    expect(mockSockets).toHaveLength(2);
    mockSockets[1].open();
    expect(mockSockets[1].sentMessages).toEqual([
      JSON.stringify({ type: 'subscribeBacktests' }),
    ]);
    wsService.close();
    await vi.advanceTimersByTimeAsync(10000);
    expect(mockSockets).toHaveLength(2);
    vi.useRealTimers();
  });

  it('validates backtest events and reports upstream continuity', async () => {
    vi.spyOn(console, 'warn').mockImplementation(() => {});
    const { wsService } = await loadService();
    const health = vi.fn();
    const changed = vi.fn();
    wsService.on('backtestHealth', health);
    wsService.on('backtestChanged', changed);
    wsService.connect('ws://example.test');
    mockSockets[0].open();
    expect(wsService.backtestsConnected).toBe(false);
    mockSockets[0].receive(
      JSON.stringify({ type: 'backtestConnection', connected: true }),
    );
    expect(wsService.backtestsConnected).toBe(true);
    mockSockets[0].receive(JSON.stringify({ type: 'backtestChanged' }));
    mockSockets[0].receive(
      JSON.stringify({ type: 'backtestHealth', heartbeat_at_ms: 'invalid' }),
    );
    expect(changed).toHaveBeenCalledOnce();
    expect(health).not.toHaveBeenCalled();
    mockSockets[0].receive(
      JSON.stringify({ type: 'backtestConnection', connected: false }),
    );
    expect(wsService.backtestsConnected).toBe(false);
    wsService.close();
  });
});
