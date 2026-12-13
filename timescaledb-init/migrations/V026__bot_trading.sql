CREATE TABLE bots (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY CHECK (id BETWEEN 1 AND 9007199254740991),
    environment TEXT NOT NULL CHECK (environment IN ('demo', 'live')),
    account_id BIGINT NOT NULL CHECK (account_id > 0),
    instrument_id BIGINT NOT NULL CHECK (instrument_id > 0),
    name VARCHAR(128) NOT NULL CHECK (length(trim(name)) > 0),
    configuration JSONB NOT NULL CHECK (jsonb_typeof(configuration) = 'object')
);

CREATE INDEX bots_by_account ON bots (environment, account_id, id);

CREATE TABLE bot_executions (
    execution_id BIGINT GENERATED ALWAYS AS IDENTITY (SEQUENCE NAME bot_executions_sequence_seq)
        PRIMARY KEY CHECK (execution_id BETWEEN 1 AND 9007199254740991),
    request_id UUID NOT NULL CONSTRAINT bot_executions_execution_id_key UNIQUE,
    bot_id BIGINT NOT NULL REFERENCES bots(id),
    environment TEXT NOT NULL,
    account_id BIGINT NOT NULL,
    instrument_id BIGINT NOT NULL,
    started_at TIMESTAMPTZ NOT NULL,
    start_reason TEXT NOT NULL,
    ended_at TIMESTAMPTZ,
    end_reason TEXT,
    retain_entries BOOLEAN NOT NULL DEFAULT FALSE,
    CHECK ((ended_at IS NULL) = (end_reason IS NULL))
);

CREATE UNIQUE INDEX running_pair ON bot_executions (environment, account_id, instrument_id)
WHERE ended_at IS NULL;

CREATE TABLE bot_commands (
    command_id UUID PRIMARY KEY,
    execution_id BIGINT NOT NULL REFERENCES bot_executions(execution_id),
    boundary_at TIMESTAMPTZ NOT NULL,
    side TEXT NOT NULL CHECK (side IN ('BUY', 'SELL')),
    quantity NUMERIC NOT NULL CHECK (quantity > 0),
    close_id BIGINT,
    status TEXT NOT NULL,
    order_id BIGINT,
    reason TEXT,
    stop_distance NUMERIC CHECK (stop_distance > 0),
    target_distance NUMERIC CHECK (target_distance > 0),
    equity NUMERIC,
    currency TEXT,
    valued_at TIMESTAMPTZ,
    position_quantity NUMERIC,
    oco_group TEXT,
    CHECK (position_quantity IS NULL OR
           (close_id IS NOT NULL AND position_quantity >= quantity)),
    CONSTRAINT entry_valuation_complete CHECK (
        (equity IS NULL AND currency IS NULL AND valued_at IS NULL)
        OR (close_id IS NULL AND equity IS NOT NULL AND equity > 0
            AND currency IS NOT NULL AND valued_at IS NOT NULL)
    )
);

CREATE UNIQUE INDEX bot_signal_admission ON bot_commands
    (execution_id, boundary_at, COALESCE(close_id, 0));

CREATE TABLE resting_commands (
    sequence BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    command_id UUID NOT NULL UNIQUE,
    execution_id BIGINT NOT NULL REFERENCES bot_executions(execution_id),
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
    equity NUMERIC,
    currency TEXT,
    valued_at TIMESTAMPTZ,
    oco_group TEXT,
    executed_quantity NUMERIC,
    CHECK (executed_quantity > 0 AND executed_quantity <= quantity),
    CONSTRAINT resting_valuation_complete CHECK (
        (equity IS NULL AND currency IS NULL AND valued_at IS NULL)
        OR (action IN ('submit', 'update') AND equity IS NOT NULL AND equity > 0
            AND currency IS NOT NULL AND valued_at IS NOT NULL)
    ),
    UNIQUE (execution_id, boundary_at, entry, action)
);

-- Market and resting commands compete for the same account-scoped deal identity.
CREATE TABLE bot_fills (
    environment TEXT NOT NULL,
    account_id BIGINT NOT NULL,
    deal_id BIGINT NOT NULL,
    command_id UUID REFERENCES bot_commands(command_id),
    position_id BIGINT NOT NULL,
    quantity NUMERIC NOT NULL CHECK (quantity > 0),
    price NUMERIC NOT NULL CHECK (price > 0),
    executed_at TIMESTAMPTZ NOT NULL,
    resting_command_id UUID REFERENCES resting_commands(command_id),
    CONSTRAINT one_fill_owner CHECK (num_nonnulls(command_id, resting_command_id) = 1),
    PRIMARY KEY (environment, account_id, deal_id)
);

CREATE INDEX resting_deals ON bot_fills (resting_command_id, executed_at)
    WHERE resting_command_id IS NOT NULL;
