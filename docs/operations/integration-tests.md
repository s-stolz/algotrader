# Live integration tests

Migration integration checks against the local stack:

```sh
RUN_MIGRATION_INTEGRATION_TESTS=1 .venv/bin/python -m unittest scripts.tests.test_migrations_integration
```

Accessor execution/deletion tests opt in with
`RUN_BACKTEST_EXECUTION_INTEGRATION_TESTS=1`; acceptance tests use
`BACKTEST_TEST_DATABASE_URL` pointing to a disposable local Timescale database.
Set `BACKTEST_INTEGRATION_ENV_DIR` to generated configuration containing its
published Timescale port, and `BACKTESTER_TEST_PYTHON` to a Python 3.15 environment
with backtester dependencies. Set `PYTHONPATH` to the accessor directory, then run
from `database-accessor-api/`:

```sh
RUN_BACKTEST_EXECUTION_INTEGRATION_TESTS=1 \
  .venv/bin/python -m unittest discover -s tests -p 'test_backtest*postgres.py'
```

Use a separate Compose project with alternate localhost ports and a fresh volume
for deployment acceptance. Supply both `--backtester-url` and `--storage-url`
to `backtester/smoke.py` when published ports differ from the defaults.
Check suite skip conditions before claiming live coverage.

For the isolated Redis delivery test, see [worker transport checks](backtest-worker-recovery.md#stream-transport-and-realtime-service-upgrade). For the disposable outage test, see [market data recovery](market-data-recovery.md).
