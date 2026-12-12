# Broker service

The FastAPI service connects to cTrader and publishes ticks and candles to Redis.
For stream completion and provider pagination, see [historical candles](HISTORY.md).

## Local browser authorization

Register your own application at <https://openapi.ctrader.com/> and wait for
approval. Add the exact redirect URI `http://localhost:8080/redirect`; the
Playground redirect cannot be used by this command. Supply `CTRADER_CLIENT_ID`,
`CTRADER_SECRET`, and `CTRADER_HOST_TYPE` (`demo` or `live`) through a protected
environment file. Do not put credentials in command arguments.

The packaged installer invokes:

```sh
python -m app.onboarding authorize --scope accounts --output /config/broker.env --bind-address 0.0.0.0
```

Use an interactive container with `/config` mounted and publish only
`127.0.0.1:8080:8080`. The container bind override permits Docker forwarding;
without that override the command listens only on loopback. Choose `trading`
instead of `accounts` only to authorize broker orders. Open the printed local
link, authorize in cTrader, then select the displayed broker account in the
terminal. The command writes no tokens
to standard output. Missing or mismatched OAuth state rejects the callback before
code exchange. Retry from the setup link if that occurs; if cTrader repeatedly
omits state, browser onboarding cannot proceed securely. Its documentation does
not promise state echo, so test the complete flow with a real demo account before
claiming provider acceptance.

Use the [installed launcher](../release/docs/operations.md) for additional
accounts and reconnects. The original account uses the existing Redis token
key. Each additional account uses that key with an `:<environment>:<account_id>`
suffix. The installer supplies this account-specific `BROKER_TOKEN_REDIS_KEY`
to the authorization command.

The launcher supplies `BROKER_PENDING_RECONNECTS` as a comma-separated list
of account IDs in the broker environment. Their renewal and access stay
disabled while replacement is unconfirmed.

For manual reconnect without the launcher, stop the broker service first
while leaving Redis running. Add
`--expected-account-id EXISTING_ID --replace-token-state` and supply
`BROKER_REDIS_URL` on the installation's Compose network. Other accounts or
environments are rejected. The protected output includes `ACCOUNT_ID`, application
credentials, tokens, `CTRADER_ACCESS_TOKEN_ISSUED_AT`, and
`CTRADER_ACCESS_TOKEN_EXPIRES_AT`. Preserve these timestamps when generating the
runtime environment. If Redis communication fails after validation, retain the
protected output for recovery; do not start the broker until setup completes.

Protocol references: [application registration](https://help.ctrader.com/open-api/api-application/)
and [authorization and refresh](https://help.ctrader.com/open-api/account-authentication/).

## Account reads

`GET /connections` lists all enrolled accounts, including unavailable ones.
Each row includes a decimal string `account_id`, `environment`, `provider`,
`broker_name`, `mode`, `permission_scope`, `access_rights`, `can_trade`, and
`ready`. An unavailable grant keeps its ID and environment, with trading disabled
and unverified metadata set to null.

`GET /connection` verifies the original account by default. Supply an
`account_id` query parameter to verify a particular enrollment here or on
`GET /setup/instruments/{broker_symbol_id}`. Use the enrolled ID in
`X-Account-Id` for symbols, positions, orders and deals.
