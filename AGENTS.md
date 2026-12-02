# Agent instructions

- For a service interface change, trace the producer and its consumers in code. Exercise both ends. [Market data](docs/contracts/market-data.md) covers acquisition and chart delivery. [Backtests](docs/contracts/backtests.md) covers submission, worker ownership, and replay.
- Before changing an architectural boundary, check the [decision records](docs/adr/). For worker or ingestion upgrades, follow the [worker](docs/operations/backtest-worker-recovery.md) or [market data](docs/operations/market-data-recovery.md) runbook.
- Test the affected area with `make test <area>`. For Python changes run `make typecheck-python`. Run `make verify` before merging. For live PostgreSQL or Redis checks, use the [integration test setup](docs/operations/integration-tests.md). Check local paths and links for documentation edits.
- Document a cross-service guarantee or operator decision once. Keep executable examples, API shapes, and tool settings with their owners.
- When creating, claiming, or closing issues, follow the [GitHub project workflow](docs/agents/github-project.md).
- Keep credentials in gitignored local configuration. Limit searches to handwritten sources unless investigating generated output.
