# Keep Run lifecycle policy in the backtester

The backtester owns scheduling and execution policy, while the accessor commits transitions atomically in PostgreSQL so the API and worker can restart independently. Each Run keeps its resolved inputs so later catalog or Market edits cannot change what was accepted.
