CREATE TABLE bot_commands (
    command_id UUID PRIMARY KEY,
    execution_id VARCHAR(36) NOT NULL REFERENCES bot_executions(execution_id),
    boundary_ms BIGINT NOT NULL,
    side TEXT NOT NULL CHECK (side IN ('BUY','SELL')),
    quantity NUMERIC NOT NULL CHECK (quantity > 0),
    close_id BIGINT,
    status TEXT NOT NULL,
    order_id BIGINT,
    reason TEXT
);
CREATE UNIQUE INDEX bot_signal_admission ON bot_commands
    (execution_id, boundary_ms, COALESCE(close_id, 0));

CREATE TABLE bot_fills (
    environment TEXT NOT NULL,
    account_id BIGINT NOT NULL,
    deal_id BIGINT NOT NULL,
    command_id UUID NOT NULL REFERENCES bot_commands(command_id),
    position_id BIGINT NOT NULL,
    quantity NUMERIC NOT NULL CHECK (quantity > 0),
    price NUMERIC NOT NULL CHECK (price > 0),
    executed_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (environment, account_id, deal_id)
);
