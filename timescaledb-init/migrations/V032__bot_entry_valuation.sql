ALTER TABLE bot_commands
    ADD COLUMN equity NUMERIC,
    ADD COLUMN currency TEXT,
    ADD COLUMN valued_at TIMESTAMPTZ,
    ADD CONSTRAINT entry_valuation_complete CHECK (
        (equity IS NULL AND currency IS NULL AND valued_at IS NULL)
        OR (close_id IS NULL AND equity IS NOT NULL AND equity > 0
            AND currency IS NOT NULL AND valued_at IS NOT NULL)
    );
