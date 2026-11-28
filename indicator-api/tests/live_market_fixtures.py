from unittest.mock import AsyncMock, Mock


def live_market_resolver(symbol="EURUSD"):
    return Mock(
        account_id="123",
        resolve=AsyncMock(
            return_value={
                "symbol_id": 1,
                "symbol": symbol,
                "exchange": "BROKER",
                "broker_account_id": "123",
                "broker_environment": "demo",
                "broker_symbol_id": 10,
            }
        ),
        dependencies=AsyncMock(return_value=[]),
    )


def subscribed_candle_redis(read):
    # Indicator calculation tests start after source verification, before the
    # first test candle. Transport handoff is covered by test_chart_handoff.
    return Mock(
        xrevrange=AsyncMock(
            side_effect=lambda key, count: [("0-1", {})] if key.startswith("candles:") else []
        ),
        xrange=AsyncMock(return_value=[("0-1", {})]),
        hgetall=AsyncMock(
            return_value=dict(cursor="0-1", continuity="test", instrument="10", environment="demo")
        ),
        xread=AsyncMock(side_effect=read),
        xadd=AsyncMock(),
        close=AsyncMock(),
    )
