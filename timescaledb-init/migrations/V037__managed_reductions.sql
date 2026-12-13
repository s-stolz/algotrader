ALTER TABLE bot_commands
    ADD COLUMN position_quantity NUMERIC,
    ADD CHECK (position_quantity IS NULL OR
               (close_id IS NOT NULL AND position_quantity >= quantity));
