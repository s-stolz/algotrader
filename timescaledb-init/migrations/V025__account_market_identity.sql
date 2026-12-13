ALTER TABLE markets DROP CONSTRAINT markets_symbol_exchange_key;
DROP INDEX markets_normalized_identity_key;
CREATE UNIQUE INDEX markets_normalized_identity_key ON markets (
    upper(trim(symbol)), upper(trim(exchange)),
    coalesce(broker_environment, ''), coalesce(broker_account_id, '')
);
