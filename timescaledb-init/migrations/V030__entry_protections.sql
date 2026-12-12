ALTER TABLE bot_commands
    ADD COLUMN stop_distance NUMERIC CHECK (stop_distance > 0),
    ADD COLUMN target_distance NUMERIC CHECK (target_distance > 0);
