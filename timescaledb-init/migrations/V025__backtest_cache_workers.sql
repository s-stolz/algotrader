CREATE TABLE backtest_cache_workers (
    backtest_id VARCHAR(36) PRIMARY KEY REFERENCES backtests(backtest_id) ON DELETE CASCADE,
    worker_id VARCHAR(36) NOT NULL,
    through_ordinal INTEGER NOT NULL
);
