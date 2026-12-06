# Backtests and Runs

A Backtest is a saved definition and its set of Runs. A fixed configuration
creates one Run through the same path as a parameter sweep. The backtester API
owns acceptance and lifecycle policy. The database accessor commits transitions
and artifacts in TimescaleDB. The worker executes one Run at a time.

## Acceptance and strategy identity

Preview expands and validates candidates without writing history. Acceptance
validates them again and atomically saves the Backtest, its Runs, and their
resolved inputs. Retrying the same submission ID with the same normalized
definition returns the original Backtest. A changed definition conflicts.

Time choices are saved in clock order. Copied ranges retain their endpoints, step, and unit.

Each Run freezes the strategy ID and version, parameter values, Market and
instrument settings, and execution choices. A queued Run must resolve that exact
strategy revision before loading candles. Installed private strategies retain
accepted source revisions across edits and deletion. Copying a saved Run creates
an editable draft using today's catalog. It preserves applicable saved values
and requires fresh acceptance. See [strategy authoring](../../backtester/STRATEGIES.md)
and [why installations archive source](../adr/0008-strategy-source-revisions.md).

## Input reuse within a Backtest

Preview and acceptance order Runs by the selected Market and timeframe, then by
earliest required history and predecessor count. Ties keep their original order.
Planning uses the resolved strategy and indicator history requirements. The first
Run needing a candle interval fetches it at its native timeframe through the
database accessor. Later Runs reuse covered intervals, including empty intervals,
and request missing history. Order Runs can also share their M1 execution candles.

The worker shares immutable numeric inputs across child processes within one
Backtest. An indicator hit requires the same calculation path, resolved parameters,
output selection and ordered input history, including warmup and source candles.
Incremental execution consumes cached values at the original candle timestamps.
Simulation state and results belong to each Run. The worker publishes completed
entries after confirmed child exit and releases them after the last planned
consumer. Restart or insufficient capacity allows ordinary execution with fresh
inputs. Historical reads remain independent database transactions.

When a Run prepares inputs for later ordinals, its worker has first claim on
those ordinals while its heartbeat is fresh. Other Backtests keep their queue
turns. An available worker can claim the next eligible Run after the preferred
worker faults or its heartbeat expires, and rebuild inputs on demand.

## Queue, cancellation, and recovery

Each eligible Backtest gets a turn. A claim takes the earliest turn and the
lowest queued Run ordinal together. After a Run settles, remaining members
rejoin the tail. Pause allows active work to drain. Backtest cancellation blocks
new claims, cancels queued members, and requests cancellation of active work.
The parent settles after its active member exits. A completed Backtest can
contain failed or individually cancelled Runs.

The execution slot stays held through confirmed exit of the supervised process
tree. One transaction checks the owner token, saves the terminal result and
artifacts, reconciles the parent, schedules the next turn, and releases the slot.
A stale heartbeat reports availability. It cannot prove a process has exited.
If exit or persistence is uncertain, use the [worker recovery procedure](../operations/backtest-worker-recovery.md).

## Real-time delivery and recovery

Durable writes precede Redis notifications. Workers reconcile storage at startup,
on reconnect, and on notifications. Publishers retry failed delivery and request
reconciliation after restart. Each worker deployment keeps its own restart-stable
consumer group. A repeated message can encounter a Run that has already settled.

Browsers share the chart WebSocket. A change event invalidates saved reads.
Subscription and reconnect trigger a fresh snapshot, including when Redis
reconnects behind an open socket. Health and stage messages can update a visible
Run without reloading its results. See the [event decoder](../../frontend/src/types/backtestEventContracts.ts)
and [HTTP routes](../../backtester/src/adapters/api/routes/backtests.py). For responses
with open-ended JSON schemas, the [Workspace decoders](../../frontend/src/types/backtest)
show the fields the browser requires.

## Results and equity replay

Successful settlement stores metrics, ordered Fills and Closed Trades, and
diagnostics. A Fill records one execution. A Closed Trade pairs entry and exit.
A saved chart indicator snapshot records the engine identifiers and resolved
parameters used by the strategy. An empty snapshot means no indicators were
declared. An absent legacy snapshot cannot be reconstructed from today's catalog.

Replay uses saved Fills and current candle timestamps and closes. It verifies
their fingerprint against the saved descriptor before returning an exact curve.
Order-mode replay uses M1 execution candles even for higher-timeframe signals.
Streamed preview frames are provisional. A terminal mismatch, error, or
incomplete stream discards them. Saved metrics remain available independently.
See the [stream decoder](../../frontend/src/types/backtest/replayStream.ts).

## Sizing and costs

The Run's instrument snapshot fixes the settlement currency, contract multiplier,
price increment, and quantity limits. Sizing uses submission-time equity and
rounds down to the allowed increment. Leverage affects margin. Pending entries
reserve estimated margin and check affordability again at fill. Reductions and
exits remain possible when a new entry would be rejected. Depletion ends that
Run as a completed simulation and preserves its final balance.

Strategy-provided sizing, stop-loss, and take-profit are independent choices.
A close-time signal can capture a protective distance and apply it to the actual
opening fill. The execution-side quote, spread, and commission affect the result.
For timing, price ambiguity, and fee treatment, see the [order guide](../../backtester/ORDERS.md).
