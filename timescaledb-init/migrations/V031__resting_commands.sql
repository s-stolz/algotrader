CREATE TABLE resting_commands (
    sequence BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    command_id UUID NOT NULL UNIQUE,
    execution_id VARCHAR(36) NOT NULL REFERENCES bot_executions(execution_id),
    boundary_at TIMESTAMPTZ NOT NULL,
    signal_at TIMESTAMPTZ NOT NULL,
    entry TEXT NOT NULL,
    action TEXT NOT NULL,
    side TEXT NOT NULL CHECK (side IN ('BUY', 'SELL')),
    quantity NUMERIC NOT NULL CHECK (quantity > 0),
    target BIGINT,
    target_remaining NUMERIC,
    kind TEXT,
    price NUMERIC,
    expires_at TIMESTAMPTZ,
    stop NUMERIC,
    profit NUMERIC,
    status TEXT NOT NULL,
    order_id BIGINT,
    reason TEXT,
    remaining NUMERIC,
    consumed BOOLEAN,
    UNIQUE (execution_id, boundary_at, entry, action)
);

-- Market and resting commands compete for the same account-scoped deal identity.
ALTER TABLE bot_fills
    ALTER COLUMN command_id DROP NOT NULL,
    ADD COLUMN resting_command_id UUID REFERENCES resting_commands(command_id),
    ADD CONSTRAINT one_fill_owner CHECK (num_nonnulls(command_id, resting_command_id) = 1);

CREATE INDEX resting_deals ON bot_fills (resting_command_id, executed_at)
    WHERE resting_command_id IS NOT NULL;
