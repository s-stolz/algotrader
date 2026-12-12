CREATE TABLE bot_executions (
    sequence BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    execution_id VARCHAR(36) NOT NULL UNIQUE,
    bot_id BIGINT NOT NULL REFERENCES bots(id),
    environment TEXT NOT NULL,
    account_id BIGINT NOT NULL,
    instrument_id BIGINT NOT NULL,
    started_ms BIGINT NOT NULL,
    start_reason TEXT NOT NULL,
    ended_ms BIGINT,
    end_reason TEXT,
    CHECK ((ended_ms IS NULL) = (end_reason IS NULL))
);

CREATE UNIQUE INDEX running_pair ON bot_executions (environment, account_id, instrument_id)
WHERE ended_ms IS NULL;
