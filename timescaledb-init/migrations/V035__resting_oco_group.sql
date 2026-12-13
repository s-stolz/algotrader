ALTER TABLE resting_commands
    ADD COLUMN oco_group TEXT,
    ADD COLUMN executed_quantity NUMERIC CHECK (executed_quantity > 0 AND executed_quantity <= quantity);
