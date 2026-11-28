# ADR-0012: Mark interrupted candle delivery in the candle stream

Status: Accepted

The broker is the sole candle publisher. Many revisions can arrive for a single
minute. Redis entry IDs order those revisions, while the broker observes source
disconnects, local queue overflow and uncertain writes.

The broker places an interruption marker before the next candle in the same
stream. A single Redis operation appends the marker when needed, appends the
candle, and updates a source-bound snapshot of the latest two distinct candles.
Readers can therefore join a quiet market without scanning an arbitrary number
of revisions. The snapshot records the last marker ID for consumers that restart.

This keeps six fields on ordinary candles. Readers pay a cursor-retention check
per fetched batch and recover conservatively after trimming. A separate
notification stream would require readers to coordinate two independent cursors.
Charts read available history while ingestion owns durable recovery. M1 collection
and on-demand higher-timeframe subscriptions keep their existing lifetimes.

See [publication and recovery](../contracts/recovery.md#live-publication-continuity)
and [chart loading](../contracts/candles.md#joining-a-live-chart).
