# Database Accessor API Context

FastAPI persistence primitives for Markets, Candles, and backtests in TimescaleDB.
Transport contracts live in [root context](../CONTEXT.md); durable Backtest/Run
semantics live in [backtest contracts](../docs/contracts/backtests.md).

## Candle Queries

- `app/crud.py` owns raw M1 reads, continuous aggregate selection, direct bucketing
  fallback, sorting, limit reversal, and transport/storage timestamp conversion.
  Check these together when changing query behavior.
- `main.py` and `app/market_cache.py` share Market resolution and cache refresh.
- `app/timeframes.py` defines API Timeframes. Coordinate changes with the shared
  client, broker, frontend options, and Timescale aggregates through the
  [contract map](../docs/agent/CONTRACT-CHANGES.md).

## Backtest Storage

`app/backtest_execution_log.py` projects and paginates saved trades and optional terminal unexecuted orders in PostgreSQL without transferring diagnostics. Run/member reads can omit diagnostics at the column projection.


`app/backtest_execution.py` owns slot-serialized execution operations;
`app/crud.py` also handles Backtest/Run creation and history. `app/models.py` and
`app/schemas.py` define storage and transport shapes. Backtester supplies
lifecycle policy; the accessor applies it against locked current state.

- `BacktestExecutionPayload` validates persisted execution settings separately
  from the public backtester schema. Keep optional controls coordinated across
  both boundaries: order mode, quote convention, spread, intrabar policy, round-turn commission, position
  limits, daily schedules, and entry limits must survive storage HTTP
  round trips, while disabled controls stay omitted for legacy representations.
- `BacktestRequestPayload.market_min_move` preserves the server-resolved Market
  increment through storage. Omit absent/null values when serializing legacy
  snapshots; validate supplied increments as positive finite numbers.
- Lock the execution slot before Backtest/Run rows for control transactions.
  Submission turn insertion and queue snapshots use that same lock. Queue reads
  hold it through the read transaction so active ownership and waiting turns
  cannot come from different lifecycle states.
- Claim verifies the head turn, Backtest eligibility, and lowest queued member.
  Claims require a worker identity and seed the matching heartbeat atomically; heartbeat
  writes take the slot lock and fence delayed ownership changes.
  Settlement requires the owner token and commits artifacts, outcome, Backtest
  reconciliation/events, next turn, and slot release together.
- Cancellation, pause/resume, deletion, and startup reconciliation must preserve
  those transaction boundaries. No-op command receipts retain identity without
  adding a revision/event; retries return the original result after later changes.
- Backtest acceptance persists a normalized top-level name separately from JSON
  snapshots. Runs have required parent IDs and ordinals and no independent names.
  Apply [naming rules](../docs/contracts/backtests.md#experiment-names) at storage.
- Name-only updates lock the parent row and change only its name, without changing
  execution-slot ownership, revisions, events, or queue turns.
- Membership guards reject late insertion, replacement, and direct Run deletion.
  Whole-Backtest deletion cascades through all artifacts after settlement.
- Filter request attributes from immutable JSON, including collection membership
  for symbol matching. Keep lifecycle fields normalized rather than copying
  request attributes into columns.
- Successful worker settlement requires the explicit
  [saved profit-factor union](../docs/contracts/backtests.md#saved-profit-factor)
  and finite `metrics.ending_equity`. It validates and stores the replay descriptor with metrics, diagnostics, Fills,
  and Closed Trades. Failed settlement rejects result
  artifacts. Worker lifecycle writes use only the owner-token-fenced execution
  endpoints; the tokenless update and completion endpoints have been retired.
- Fill/trade reads use sequence order: missing parent is 404, existing parent with
  no children is an empty collection. Deletion is 204, missing is 404, ineligible
  state/membership is 409; recheck eligibility inside the locked transaction.

For schema changes, read [Timescale context](../timescaledb-init/CONTEXT.md).

## Verification

Use `make test database-accessor-api`. Candle limit behavior is covered by
`tests/test_crud_m1_limit.py`; backtest mapping/routes by `tests/test_backtests_api.py`.
Transaction, cancellation, claim/settlement, and deletion races require the opt-in
`tests/test_backtest_*postgres.py` suites; [commands](../docs/agent/COMMANDS.md#live-storage-verification)
explains setup. Include affected shared-client and public backtester tests when
changing persistence interfaces.

# Database Accessor Context

The accessor owns Market resolution and persistence transactions. Ordinary live
Candle inserts in `app/crud.py` retain existing rows; authoritative closed M1
writes in `app/historical_candles.py` replace OHLCV using the same uniqueness key.
Read [Candle persistence](../docs/contracts/candles.md) before changing either
write path. `tests/test_historical_candles_postgres.py` verifies real Timescale
behavior through the API, including compressed history and concurrent writes.

## Pending recovery

**Pending recovery** means unfinished history retrieval for a logical
Market/account/M1 source. It is not general historical completeness. For source
identity, conditional progress/completion and protected startup obligations, read
the [recovery contract](../docs/contracts/recovery.md).

**Live write guard:** the durable pre-batch confirmed boundary for an unconfirmed
live Candle write. Partial commits and lost receipts cannot hide it behind a
newer latest Candle; normal successful live writes retire it without scheduling
history. See the [guard contract](../docs/contracts/recovery.md#durable-live-write-guards).

## Editable instrument specifications

`PUT /markets/id/{symbol_id}` edits metadata without modifying Candles. The
`markets` table is the source of truth for current names.
Candle queries may supply `market_id` to retain identity across metadata edits;
name-based queries resolve current names only. Previous names are not reserved.
Market creation and editing require positive finite valuation
and quantity specifications. V022 backfills verified IC Trading unit quantities
before enforcing required columns; unknown existing instruments need an explicit
verified migration input rather than placeholder values. Backtest snapshots retain
specifications independently of subsequent Market edits.

For historical streaming reads, `app/candle_stream.py` owns bounded cursor
consumption, response frames, and cursor cleanup. See
[historical Candle streams](../docs/contracts/candles.md#historical-candle-streams).

For bounded forward chart paging, `app/candle_pages.py` selects the earliest
500-or-fewer bars from raw history, including beyond aggregate retention. The
opt-in HTTP contract is documented under [forward Candle pages](../docs/contracts/candles.md#forward-candle-pages).

## Market sources

Markets are `custom` or bound to a verified cTrader account/environment/instrument.
`app/market_sources.py` verifies broker creation through the broker catalogue;
source fields and broker names cannot change after creation. A broker Market's
server-owned `live_start_ms` records its first eligible live minute independently
of historical download requests. Legacy rows become Custom without changing IDs
or stored Candles. Custom rows retain editable names and instrument specifications.

`GET /markets/id/{market_id}` resolves stable identity. Its `/coverage` suffix
returns raw M1 oldest/latest timestamps and count, not a completeness assertion.
`POST /candles/upload` accepts CSV batches only for Custom Markets. Internal live
insertion and authoritative recovery retain their existing separate semantics.

## Historical download storage

`app/history_downloads/` owns persistence primitives for user-requested historical
extensions; ingestion owns scheduling and provider policy. Acceptance locks the
Market, freezes its source and exclusive oldest-Candle boundary, and enforces one
active request per Market. A request ID is idempotent only for the same selector.

Claims use expiring owner tokens and revisions. A page validates the owner,
revision, and backward cursor, then inserts only absent Candles and commits its
counts/cursor in the same transaction. Cancellation takes the same lock and fences
further writes immediately. Retry retains confirmed progress. Market deletion is
blocked while a job is queued or downloading. Completed transitions refresh the
inserted range's aggregate buckets through a separate autocommit connection while
the job remains locked; a refresh failure cannot mark the job completed.
Failed or cancelled refresh connections are discarded so backend-local refresh
locks cannot block the next attempt.

Run `tests/history_downloads/test_storage_postgres.py` against a disposable
Timescale database whose name starts `vibe9_`, using
`HISTORY_DOWNLOAD_TEST_DATABASE_URL`. Each test owns a unique schema and applies
V023/V024, exercising acceptance/claim/page races, expiry, cancellation, preserved
Candle values, and historical aggregate visibility. Unit tests use SQLite for API
validation and conditional-operation behavior, not PostgreSQL locking evidence.

`app/candle_write_identity.py` fences ordinary and authoritative Candle writes
when their JSON payload includes `market_id`. Each committed batch locks and
checks that ID against the supplied symbol/exchange; missing IDs return 404 and
changed identity returns 409 without falling back to a newly created namesake.
CSV uploads bind the Custom Market ID verified at acceptance to the same write
path. Legacy omitted-ID calls retain name resolution, while ingestion always
supplies its runtime state's stable ID.

Bounded chart Indicator reads can select raw M1 bucketing after recovery writes, including intervals inside aggregate retention. See the [chart handoff contract](../docs/contracts/candles.md#joining-a-live-chart).
