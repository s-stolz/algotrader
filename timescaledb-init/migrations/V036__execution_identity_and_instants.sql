-- Keep the existing identity sequence and its history order. The old execution
-- key remains unique so a retry can recover the same Start after an upgrade.
ALTER TABLE bot_commands DROP CONSTRAINT bot_commands_execution_id_fkey;
ALTER TABLE resting_commands DROP CONSTRAINT resting_commands_execution_id_fkey;

UPDATE bot_commands AS c SET execution_id = e.sequence::text
FROM bot_executions AS e WHERE c.execution_id = e.execution_id;
UPDATE resting_commands AS c SET execution_id = e.sequence::text
FROM bot_executions AS e WHERE c.execution_id = e.execution_id;

ALTER TABLE bot_executions RENAME COLUMN execution_id TO request_id;
ALTER TABLE bot_executions RENAME COLUMN sequence TO execution_id;
ALTER TABLE bot_executions
    ALTER COLUMN request_id TYPE UUID USING request_id::uuid,
    ADD CHECK (execution_id BETWEEN 1 AND 9007199254740991);

ALTER TABLE bot_commands ALTER COLUMN execution_id TYPE BIGINT USING execution_id::bigint;
ALTER TABLE resting_commands ALTER COLUMN execution_id TYPE BIGINT USING execution_id::bigint;
ALTER TABLE bot_commands ADD FOREIGN KEY (execution_id) REFERENCES bot_executions(execution_id);
ALTER TABLE resting_commands ADD FOREIGN KEY (execution_id) REFERENCES bot_executions(execution_id);

ALTER TABLE bot_executions RENAME COLUMN started_ms TO started_at;
ALTER TABLE bot_executions RENAME COLUMN ended_ms TO ended_at;
ALTER TABLE bot_commands RENAME COLUMN boundary_ms TO boundary_at;
ALTER TABLE bot_executions
    ALTER COLUMN started_at TYPE TIMESTAMPTZ
        USING TIMESTAMPTZ 'epoch' + started_at * INTERVAL '1 millisecond',
    ALTER COLUMN ended_at TYPE TIMESTAMPTZ
        USING TIMESTAMPTZ 'epoch' + ended_at * INTERVAL '1 millisecond';
ALTER TABLE bot_commands ALTER COLUMN boundary_at TYPE TIMESTAMPTZ
    USING TIMESTAMPTZ 'epoch' + boundary_at * INTERVAL '1 millisecond';
