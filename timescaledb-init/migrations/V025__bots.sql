CREATE TABLE bots (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY CHECK (id BETWEEN 1 AND 9007199254740991),
    environment TEXT NOT NULL CHECK (environment IN ('demo', 'live')),
    account_id BIGINT NOT NULL CHECK (account_id > 0),
    instrument_id BIGINT NOT NULL CHECK (instrument_id > 0),
    name VARCHAR(128) NOT NULL CHECK (length(trim(name)) > 0),
    configuration JSONB NOT NULL CHECK (jsonb_typeof(configuration) = 'object')
);

CREATE INDEX bots_by_account ON bots (environment, account_id, id);
