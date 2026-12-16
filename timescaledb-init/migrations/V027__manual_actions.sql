CREATE TABLE manual_actions (
    command_id UUID PRIMARY KEY,
    environment TEXT NOT NULL CHECK (environment IN ('demo', 'live')),
    account_id BIGINT NOT NULL,
    instrument_id BIGINT NOT NULL,
    action TEXT NOT NULL CHECK (action IN ('close', 'cancel')),
    target_id BIGINT NOT NULL,
    side TEXT NOT NULL CHECK (side IN ('BUY', 'SELL')),
    remaining NUMERIC NOT NULL CHECK (remaining > 0),
    quantity NUMERIC,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    order_id BIGINT,
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'unknown', 'confirmed', 'rejected')),
    reason TEXT,
    CHECK ((action = 'cancel' AND quantity IS NULL) OR
           (action = 'close' AND quantity IS NOT NULL AND quantity > 0 AND quantity <= remaining))
);

CREATE UNIQUE INDEX manual_actions_unresolved
    ON manual_actions (environment, account_id, action, target_id)
    WHERE status IN ('pending', 'unknown');
