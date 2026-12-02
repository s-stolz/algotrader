# Use Redis Streams for backtest notifications

After a database commit, Redis Streams wake workers and notify browsers. Reusing the streams avoids a transactional outbox and periodic database scans. A crash between commit and publication makes recovery depend on the publisher restarting and consumers rereading durable state.
