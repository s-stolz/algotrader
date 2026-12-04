# Market data

A Market identifies a stored instrument. A Broker Market binds its local ID to
one broker instrument, account, and environment. A Custom Market accepts CSV
uploads. Two Markets can share a symbol. A write or live subscription must
carry the captured Market identity so a rename, deletion, or broker remapping
cannot redirect work to another instrument.

## Three ways a candle reaches storage

| Operation | Boundary | Effect on an existing M1 candle |
| --- | --- | --- |
| Live collection | Starts at the Broker Market's saved `live_start_ms`. Ingestion holds the forming candle until a later timestamp closes it. | Preserves an already stored candle. |
| Interruption recovery | Replays unfinished work first. For a fresh boundary, use the later of the last stored M1 and Market activation, or activation alone for an empty Market. | Corrects supplied closed candles. Omitted timestamps keep their values. |
| Requested historical download | Freezes the oldest stored M1 as an exclusive upper bound, or the current minute for an empty Market. Pages backwards to a date or count. | Inserts only missing candles. The count measures new rows. |

Skipping a download still allows live collection. Legacy lookback settings
cannot move a Market's activation time. Market closures can produce empty
intervals. A successful empty broker response provides different evidence from
a connection that closed partway through a page. See the [broker completion protocol](../../broker-service/HISTORY.md).

## Recovery after an interruption

The broker puts an interruption marker in the candle stream before the next
publication after a loss. Ingestion records unfinished history before resuming
unprotected writes. It also saves the last confirmed boundary before a live batch.
If the write partially commits or its receipt is lost, the surviving guard
preserves the earlier boundary even when newer candles are already in storage.

On restart, ingestion loads pending recovery and guards before consulting the
latest candle. It promotes a surviving guard to pending work before retiring
the guard. The accessor advances each history window only for the matching
recovery identity, revision, and cursor. A replay can therefore correct prices
without erasing a newer interruption. For deployment order, evidence of completion,
and aggregate refresh, see the [recovery runbook](../operations/market-data-recovery.md).

## Requested downloads

Ingestion owns the job even after the browser closes. Acceptance freezes the
selector and Market identity. The accessor admits one active job per Market.
Each page commits new rows and cursor progress together under the worker's lease.
Cancellation fences later writes and retains committed pages. Retry resumes at
the saved cursor. Completion includes refreshing affected aggregate buckets.

Redis messages tell browsers to reread the job from ingestion. On subscription,
reconnection, or producer resnapshot, refresh even if the WebSocket was already
connected. The [request model](../../ingestion-service/app/history/models.py) and
[browser decoder](../../frontend/src/types/historyDownloadContracts.ts) define the data exchanged.

## Historical candle ranges

The accessor selects stored aggregate-view rows when a requested timeframe and
interval have them. Otherwise it buckets the underlying minute candles. Each
nonempty streamed batch identifies whether it came from the view. A consumer
joining partial reads must preserve this whole-range selection. An empty slice
of a view-backed result can still contain minute history.

## Joining a live chart

Transport timestamps use UTC epoch milliseconds. The chart converts to seconds
at its rendering boundary. Stored M1 history contains closed candles. Live
streams can revise the same timestamp many times. The broker atomically publishes
each revision and a snapshot of the latest two **distinct** candle timestamps
with their Redis cursor. A new publication session starts its own snapshot.

The chart starts reading history and subscribing to candles together. The gateway
sends the source-bound snapshot tagged with the browser's subscription generation,
then continues after its cursor. This works even if the market stays quiet after
the join. A trimmed cursor, interruption, or subscriber overflow requires a new
snapshot. For discarded indicator corrections the gateway also supplies the time
range to reread. Historical corrections merge by timestamp without rewinding the
live tail.

When stored and live ranges fail to join, the chart rereads available storage
and checks ingestion recovery. Opening a chart never schedules a broker download.
Indicator sessions establish source cursors before warmup and verify every input
Market before acquiring a subscription. For frame shapes and ordering examples,
see the [browser contracts](../../frontend/src/types/websocketContracts.ts) and
[fanout tests](../../realtime-service/tests/test_chart_fanout.py).
