# Shared Libraries Context

## Database Accessor Client

`db_accessor_client` owns sync/async HTTP transport, Candle DataFrame conversion,
and shared Python Timeframe helpers. Centralize reusable Timeframe behavior here.

- DataFrames use UTC timestamp indexes; `include_timestamp_ms=True` also preserves
  expanded timestamp fields for JSON-style callers.
- Backtest methods pass versioned requests, results, replay descriptors, command
  identities, and queue/heartbeat primitives through unchanged. Backtester owns
  policy and public projections; the accessor owns transactions. Read
  [backtest contracts](../docs/contracts/backtests.md) when changing those payloads.
- Backtest creation and read payloads preserve top-level experiment `name`
  independently of execution JSON; sync and async clients pass it through
  unchanged. Naming policy belongs to the
  [public/storage contract](../docs/contracts/backtests.md#experiment-names).
- Sync/async rename commands send only the nullable name and preserve the
  authoritative storage response and missing/member error status.
- Keep sync and async behavior aligned, including empty 204 deletion responses,
  404/409 errors, ordered execution logs, and conditional-operation `updated` flags.
- Candle shape changes affect the accessor, indicator-api, and backtester.

[CandleFeed](db_accessor_client/db_accessor_client/live_candles.py) owns the
Redis candle snapshot and cursor used by realtime-service and indicator-api.
It detects interruption and trimming, builds cold higher-timeframe buckets from
stored closed M1 candles and the live M1 tail, and gives native bars precedence.
Ingestion owns durable repair. See the [chart handoff](../docs/contracts/candles.md#joining-a-live-chart).

## Indicator Engine

`indicator_engine` owns NumPy batch/streaming computation and a separate application
catalog for built-in registration identities, live eligibility and presentation.
Numerical specifications own calculation semantics; indicator-api owns transport
formatting and frontend owns renderers. Both engines share registry definitions.
See [ADR-0009](../docs/adr/0009-shared-indicator-registration-catalog.md).

- `BarTensor`: aligned data shaped `(time, asset, field)`.
- `Tensor`: outputs shaped `(time, asset, output, param)`.
- `ParamGrid`: deterministic parameter combinations.
- `HistoryPolicy`: rolling or unbounded streaming history.
- `InputHistory`: calculation anchor and predecessor requirements, resolved from
  parameters separately from buffer retention. `SessionWindow` supplies local-day
  boundaries and the window in which source completeness is required.
- EMA, Wilder RSI, MACD, and EMA-mode Bollinger Bands use the shared
  `MAX_SEED_INFLUENCE` fraction to size calculation history independently of
  chart page length. The [engine README](indicator_engine/README.md#inputhistory)
  describes the per-indicator bounds and the minimum history for display.
- NaNs propagate; the engine does not forward-fill.

For usage and shape examples, read [indicator engine README](indicator_engine/README.md).

## Logging and Verification

`algotrader_logger` owns shared logging and request middleware.
Use `make test db_accessor_client` or `make test indicator_engine`, plus affected
consumer tests when shared interfaces change.

`db_accessor_client` owns matching synchronous and asynchronous HTTP transports.
Both expose ordinary `insert_candles` and authoritative `write_historical_candles`;
read [Candle persistence](../docs/contracts/candles.md) before changing these
contracts. Preserve interval and exchange identity, and propagate failed writes.

## Pending recovery

**Pending recovery** means unfinished history retrieval for a logical
Market/account/M1 source. It is not general historical completeness. For source
identity, conditional progress/completion and protected startup obligations, read
the [recovery contract](../docs/contracts/recovery.md).

**Live write guard:** the durable pre-batch confirmed boundary for an unconfirmed
live Candle write. Partial commits and lost receipts cannot hide it behind a
newer latest Candle; normal successful live writes retire it without scheduling
history. See the [guard contract](../docs/contracts/recovery.md#durable-live-write-guards).

For Candle streaming, both accessor clients expose context-managed stream
consumption through their generators; close an unfinished generator explicitly.
They require the completion frame and reject truncated responses. See
[historical Candle streams](../docs/contracts/candles.md#historical-candle-streams).

Market reads include their immutable broker/custom source. Both accessor clients
support `get_market_by_id` and `get_market_coverage`; coverage describes stored M1
bounds and count without asserting that internal gaps are absent.

Historical download methods carry accepted requests and fenced worker operations
through `/history-download-jobs`. Claim, heartbeat, page, and transition return a
job or null for lost ownership; callers must not interpret null as confirmation of
a write. HTTP 404/409 retain their normal error semantics. Both transports preserve
owner tokens, revisions, and expected cursors; page receipts include authoritative
counts so replay after a lost response cannot inflate progress.

Both `insert_candles` and `write_historical_candles` accept optional `market_id`
after `exchange`. Supplying it fences delayed runtime writes against Market
deletion/recreation. Omitted IDs preserve legacy payloads; a missing explicit ID
is an error rather than permission to resolve a new Market with the same name.
