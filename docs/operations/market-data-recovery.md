# Market data recovery

Use this procedure when upgrading or restarting the services that collect closed
M1 candles. For recovery boundaries and write semantics, see [market data](../contracts/market-data.md).

## Run the controlled smoke check

Use a supported Python version, Docker with a running daemon, and a **combined** Python environment
containing ingestion, accessor, broker, and backtester dependencies. Child processes use that
same interpreter; setting only a parent's `PYTHONPATH` to another environment's
packages is insufficient. From this checkout, one possible setup is:

```sh
python3.15 -m venv /tmp/algotrader-recovery-env
for service in ingestion-service database-accessor-api broker-service backtester; do
  /tmp/algotrader-recovery-env/bin/python scripts/python_environment.py \
    install "$service" --dependencies-only
done
make smoke-recovery PYTHON=/tmp/algotrader-recovery-env/bin/python
```

The [runner](../../scripts/smoke_recovery.py) never reads local secrets or uses
Compose. It creates uniquely named disposable Timescale and Redis containers with
random loopback ports and synthetic credentials. It starts the accessor from this
checkout and controlled upstream HTTP fixtures, exercises real ingestion child
processes, then removes its own containers and anonymous volumes.

Use `--backtester-python /path/to/backtester/python` when backtester dependencies
are installed in a separate environment.

To choose a new output directory or pin container image digests, see
`python scripts/smoke_recovery.py --help`. Preserve the run’s `report.json`, per-check logs,
full Docker inspection/image identities, and the checkout's exact Git SHA/diff.
A nonzero exit or skipped required scenario fails the smoke check.
The runner reports cleanup failures. After a forced termination of the runner,
use its recorded container IDs to inspect and remove only those owned fixtures;
never use `docker compose down -v` or a blanket prune as test cleanup.

## Verify against a real broker

The smoke check uses a broker fixture. For an end-to-end check, use a separately
authorized demo account and an isolated Market. Record its last stored M1 candle,
interrupt that source, and restart ingestion while recovery is pending. Compare
the recovered candles with the broker’s timestamps and OHLCV for the interval,
then confirm that subsequent live candles reach storage.

## Upgrade an existing volume

1. Record the running versions, configuration, database and Market identities.
   Back up the database. Stop ingestion and keep it stopped while changing storage
   or broker continuity contracts.
2. Check pending migrations before deploying. If the upgrade crosses V020, stop
   the backtester API and workers and complete the pre-migration checks in the
   [worker cutover procedure](backtest-worker-recovery.md#upgrade-with-queued-or-running-work).
   Build and deploy the matching Timescale image, then run `make migrate-db`.
   Verify applied checksums against that version's migration inventory.
   V023 preserves existing candles and classifies pre-existing Markets as Custom.
3. Deploy the matching accessor and shared clients, then realtime-service and
   indicator-api, then the broker. Keep retained Redis entries. Consumers must
   understand interruption markers and explicit historical stream completion.
4. Regenerate configuration and start ingestion. On restart it loads unfinished
   work and live write guards first. Fresh collection for an empty Broker Market
   begins at its saved activation time. Use an explicit download for older data.

## Observe completion and roll back

Inspect ingestion logs with
`docker compose --env-file config/.env.shared logs --since 15m ingestion-service`.
Look for `Recovery protected` (Market/account/M1 interval, trigger, revision),
`Recovering`, `Recovery window complete`, and `Recovery failed ... retry=...`.
Initialization failures say `Recovery startup protected`. One completed window
is not whole-source completion: confirm all saved windows progressed and
`GET /recoveries/{symbol_id}?account_id=...` successfully returns `pending: null`.
A failed lookup is not null. Observe the guard endpoint as well; transient guards
are normal for active batches, while a surviving guard denotes unconfirmed work.
Compare recovered OHLCV with the candles supplied by the broker, then verify
that later closed live candles reach storage.

For a planned ingestion restart, send SIGTERM through Compose and wait for shutdown;
active writes/tasks drain and pending/guards remain durable. Abrupt crashes are
safe to replay: confirmed history writes before progress may repeat; lost live
receipts retain the pre-batch boundary. Do not manually clear pending/guard records,
advance cursors, delete a Market, change account/Market identity, or reset volumes
to make recovery appear finished. Deleting a Market cascades its pending state.

For rollback, stop ingestion first and retain the database, streams, pending work,
guards, and migration ledger. Run a compatible recovery-aware ingestion release,
or keep it stopped until a forward fix is available. An older consumer ignores
the write gate and cannot safely resume this state. Do not reverse V018/V019 or
restore an older database snapshot over newer accepted work as a routine rollback.
After a compatible restart, confirm the same earliest unfinished interval and
compare eventual stored results; newer live data must not replace the boundary.

Historical writes correct only supplied closed M1 values; omitted timestamps and
unrelated history remain. Higher-Timeframe materializations follow existing
refresh policies. For corrections outside a policy's rolling window, schedule an
explicit `refresh_continuous_aggregate` for the affected view and bucket-aligned
interval after verifying that view's definition. No automatic refresh of old
materializations is promised by recovery.
