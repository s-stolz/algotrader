# Use the same forward-only migrations for bootstrap and upgrades

Existing volumes skip image initialization, so the migration ledger records which SQL actually ran. Applied checksums stay immutable and corrections go in a later migration. For a populated database without a ledger, restore its ledger or use a fresh database because the schema alone cannot establish which historical data changes ran.
