# Backtest worker upgrade and recovery

## Monitor queue and worker health

Use `GET /backtests/queue/health` to check worker availability. The ordinary
`/health` checks the API process. On a 503, inspect `detail.availability` and
`GET /backtests/queue` for the active Run, its heartbeat, and any slot fault.
If the queue read fails, its state is unknown. A Run marked `cancelling` may
still have live descendants. Use `BACKTESTER_LOG_FORMAT=json` to correlate
the worker, Run, and fault across logs.

## Upgrade with queued or running work

V020 is a destructive backtest-history cutover. It deliberately discards all
saved Backtests, Runs, results, events, commands, and queue telemetry. Markets,
Candles, and other trading data are retained.

1. Stop the API and every worker; verify all supervised children/descendants have
   exited. If the slot remains held or faulted, follow the recovery procedure
   below before applying V020. The migration refuses to clear unverified ownership.
2. Apply `make migrate-db` with the new migration files. Deploy matching accessor,
   shared client, backtester API/worker, and frontend versions together; the old
   standalone and parameter-sweep APIs are not supported.
3. Start one worker and the API. Confirm `/backtests` is readable and queue health
   is healthy, then create a Backtest and inspect its Runs through the Workspace.

For later upgrades that preserve history, stop old writers before switching
contracts. Startup reconciliation requires a free, unfaulted slot and settles
interrupted Runs together with their parent and remaining queue turn.

For development volumes that predate saved `metrics.profit_factor`, export any
successful Runs you need with the old checkout before upgrading. The current API
requires that field to read a successful Run, and migrations leave it unfilled.

## Worker shared memory

Set `services.backtester.worker.cache_mib` in your topology override and regenerate
the environment with `make config` to size the worker cache and container shared memory together. The initial default is 512 MiB.
This capacity is separate from the worker process memory needed for simulation.
The worker allocates entries on demand. The worker log for each successful
cache-enabled Run reports candle requests, reused candle ranges, reused indicator
outputs and capacity misses. Inspect the worker's `/dev/shm` usage when
sizing a deployment. Apply a changed allocation when recreating the worker
after active work has drained.

For manual sizing with ten years of M1 data, compare fresh child processes for
two Runs that share candles and indicator parameters but differ in execution
rules. Record first-load time, time until a hit is usable, and peak worker and
child memory. Compare each Run's results with its own uncached baseline.

## Recover a held or faulted slot

1. Stop **all** workers. In Compose, verify every worker container’s process
   namespace has exited. On native Linux, verify the entire supervisor and
   strategy process tree, including detached descendants. Keep the slot held
   if exit is uncertain. A stale heartbeat or an empty process group alone
   cannot establish that the tree has exited.
2. Inspect `SELECT * FROM backtest_execution_slot;` and the referenced
   `backtest_runs` row. Record the run ID, owner token, and any fault code in the
   incident log. If process exit cannot be confirmed, keep the slot held and
   investigate; no new claim is safe.
3. After exit is confirmed, clear the single slot in one transaction:

   ```sql
   BEGIN;
   SELECT * FROM backtest_execution_slot WHERE slot_id = 1 FOR UPDATE;
   UPDATE backtest_execution_slot
      SET owner_token = NULL, run_id = NULL, fault_code = NULL,
          fault_message = NULL, updated_at = now()
    WHERE slot_id = 1;
   COMMIT;
   ```

4. Start one worker. Confirm an interrupted `running` Run becomes `failed`
   with `worker_interrupted` and an interrupted `cancelling` Run becomes
   `cancelled`. Queued Runs remain eligible. Check queue health and confirm
   the next eligible Run can claim. If reconciliation fails, stop the worker
   and preserve its slot state and error for diagnosis. Requeueing the
   interrupted Run by hand can repeat completed work.

## Stream transport and realtime-service upgrade

A Redis outage allows an active computation to continue but delays delivery
of cancellation. Restart a failed publisher so it can signal reconciliation.
Compose uses the restart-stable worker identity `backtester-worker`. Give each
additional deployment its own `BACKTESTER_WORKER_GROUP` and reuse that group
on restart. Multiple workers still share a single execution slot.

Delivery verification without touching the stack:

```sh
cd backtester
RUN_BACKTEST_REDIS_TESTS=1 PYTHONPATH=src .venv/bin/python -m unittest tests.adapters.test_backtest_events
```

These tests require `redis-server` and start an isolated temporary Unix-socket
instance. The ordinary backend gate skips these opt-in checks.
