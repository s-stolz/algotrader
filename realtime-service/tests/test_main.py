import json
import unittest
from unittest.mock import AsyncMock, Mock, patch

from main import WebSocketServer


class MarketMessageTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.server = WebSocketServer({})
        self.manager = Mock(
            subscribe_candles=AsyncMock(),
            unsubscribe_candles=AsyncMock(),
            subscribe_indicator=AsyncMock(return_value={"stream_id": "stream"}),
            unsubscribe_indicator=AsyncMock(),
        )
        self.server.subscription_manager = self.manager
        self.socket = Mock(send=AsyncMock())

    async def test_chart_and_indicator_follow_the_market_even_when_symbols_match(self):
        self.server.config.update(
            account_id="42",
            broker_environment="demo",
            broker_service_url="http://broker",
            indicator_api_url="http://indicator",
            redis_host="localhost",
            redis_port=6379,
            redis_block_ms=100,
            redis_batch_size=10,
        )
        with (
            patch.dict("os.environ", {"BROKER_ADDITIONAL_ROUTES": '{"23":"live"}'}),
            patch("main.RedisConsumer.connect", AsyncMock()),
            patch("main.BacktestEventBridge.start"),
            patch("main.HistoryDownloadEventBridge.start"),
        ):
            await self.server.initialize()
        self.addAsyncCleanup(self.server.shutdown)
        seen = []

        async def route(manager, *args, **kwargs):
            seen.append(manager.market_resolver.account_id)
            return {"stream_id": "stream"}

        with (
            patch("main.SubscriptionManager.subscribe_candles", route),
            patch("main.SubscriptionManager.subscribe_indicator", route),
            patch(
                "db_accessor_client.AsyncDatabaseAccessorClient.get_market_by_id",
                AsyncMock(
                    side_effect=lambda market_id: {
                        "broker_account_id": "42" if market_id == 1 else "23"
                    }
                ),
            ),
        ):
            for kind in ("subscribeCandles", "subscribeIndicator"):
                for market in (1, 2):
                    await self.server.handle_message(
                        self.socket,
                        1,
                        json.dumps(
                            dict(
                                type=kind,
                                market_id=market,
                                timeframe="M5",
                                symbol="BTCUSD",
                                indicatorId=1,
                                clientIndicatorId="a",
                            )
                        ),
                    )
        self.assertEqual(seen, ["42", "23", "42", "23"])

    async def test_market_id_required_for_all_live_commands(self):
        for command in (
            "subscribeCandles",
            "unsubscribeCandles",
            "subscribeIndicator",
            "unsubscribeIndicator",
        ):
            for market_id in (None, "1", True, 0, -1):
                with (
                    self.subTest(command=command, market_id=market_id),
                    self.assertRaises(ValueError),
                ):
                    await self.server.handle_message(
                        self.socket,
                        1,
                        json.dumps(
                            {
                                "type": command,
                                "market_id": market_id,
                                "symbol": "EURUSD",
                                "timeframe": "M1",
                                "indicatorId": 1,
                                "clientIndicatorId": "sma",
                            }
                        ),
                    )
        self.manager.subscribe_candles.assert_not_awaited()
        self.manager.subscribe_indicator.assert_not_awaited()

    async def test_market_id_is_authority_instead_of_supplied_symbol(self):
        await self.server.handle_message(
            self.socket,
            1,
            json.dumps(
                {
                    "type": "subscribeCandles",
                    "market_id": 7,
                    "symbol": "wrong",
                    "timeframe": "M1",
                }
            ),
        )
        self.manager.subscribe_candles.assert_awaited_once_with(1, 7, "M1")
        self.assertEqual(
            json.loads(self.socket.send.call_args.args[0]),
            {
                "type": "subscribed",
                "market_id": 7,
                "timeframe": "M1",
            },
        )

    async def test_history_subscription_validates_source_before_registering(self):
        self.manager.market_resolver = Mock(
            resolve_stored=AsyncMock(side_effect=ValueError("Custom market"))
        )
        bridge = Mock(subscribe=AsyncMock())
        self.server.history_download_events = bridge
        with self.assertRaisesRegex(ValueError, "Custom"):
            await self.server.handle_message(
                self.socket,
                1,
                json.dumps(
                    {
                        "type": "subscribeHistoryDownloads",
                        "market_id": 7,
                    }
                ),
            )
        bridge.subscribe.assert_not_awaited()

    async def test_history_unsubscribe_does_not_require_deleted_market_lookup(self):
        self.manager.market_resolver = Mock(resolve_stored=AsyncMock())
        bridge = Mock(unsubscribe=Mock())
        self.server.history_download_events = bridge
        await self.server.handle_message(
            self.socket,
            1,
            json.dumps(
                {
                    "type": "unsubscribeHistoryDownloads",
                    "market_id": 7,
                }
            ),
        )
        bridge.unsubscribe.assert_called_once_with(self.socket, 7)
        self.manager.market_resolver.resolve_stored.assert_not_awaited()
