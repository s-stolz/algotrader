import asyncio
import json
import logging
import os
import signal
import sys
from typing import Optional, Union

import websockets
from aiohttp import web
from algotrader_logger import bind_context, configure_logging
from app.backtest_events import BacktestEventBridge
from app.broker_client import BrokerClient
from app.history_download_events import HistoryDownloadEventBridge
from app.indicator_api_client import IndicatorApiClient
from app.redis_consumer import RedisConsumer
from app.subscription_manager import SubscriptionManager
from app.workspace_events import WorkspaceBridge
from db_accessor_client import AsyncDatabaseAccessorClient
from db_accessor_client.market_sources import BrokerMarketResolver
from redis.asyncio import Redis
from websockets.asyncio.server import ServerConnection

configure_logging(
    service_name="realtime-service",
    level=os.getenv("REALTIME_SERVICE_LOG_LEVEL", "INFO"),
    format=os.getenv("REALTIME_SERVICE_LOG_FORMAT", "pretty"),
)
logger = logging.getLogger(__name__)


class WebSocketServer:
    def __init__(self, config: dict):
        self.config = config
        self.broker_client: Optional[BrokerClient] = None
        self.indicator_api_client: Optional[IndicatorApiClient] = None
        self.redis_consumer: Optional[RedisConsumer] = None
        self.subscription_manager: Optional[SubscriptionManager] = None
        self.additional: dict[str, SubscriptionManager] = {}
        self.health_app: Optional[web.Application] = None
        self.health_runner: Optional[web.AppRunner] = None
        self._shutdown_lock = asyncio.Lock()
        self._is_shutdown = False
        self.workspace: WorkspaceBridge | None = None
        self.backtest_events: BacktestEventBridge | None = None
        self.history_download_events: HistoryDownloadEventBridge | None = None

    async def connect_market(self, account: str, environment: str) -> SubscriptionManager:
        consumer = RedisConsumer(
            redis_host=self.config["redis_host"],
            redis_port=self.config["redis_port"],
            account_id=account,
            block_ms=self.config["redis_block_ms"],
            batch_size=self.config["redis_batch_size"],
        )
        manager = SubscriptionManager(
            BrokerClient(self.config["broker_service_url"], account),
            consumer,
            IndicatorApiClient(self.config["indicator_api_url"], account),
            BrokerMarketResolver(account, environment),
        )
        consumer.subscription_manager = manager
        await consumer.connect()
        return manager

    async def market_manager(self, market_id: int) -> SubscriptionManager:
        assert self.subscription_manager is not None
        if self.additional:
            async with AsyncDatabaseAccessorClient() as client:
                market = await client.get_market_by_id(market_id)
            account = str(market.get("broker_account_id"))
            if account in self.additional:
                return self.additional[account]
        return self.subscription_manager

    async def initialize(self):
        self.subscription_manager = await self.connect_market(
            self.config["account_id"], self.config["broker_environment"]
        )
        self.broker_client = self.subscription_manager.broker_client
        self.indicator_api_client = self.subscription_manager.indicator_api_client
        self.redis_consumer = self.subscription_manager.redis_consumer
        for account, environment in json.loads(os.getenv("BROKER_ADDITIONAL_ROUTES", "{}")).items():
            self.additional[account] = await self.connect_market(account, environment)
        self.workspace = WorkspaceBridge(
            Redis.from_url(
                os.getenv("REDIS_URL", "redis://redis:6379/0"),
                decode_responses=True,
                protocol=2,
                socket_connect_timeout=3,
                socket_timeout=5,
            ),
            self.config["broker_environment"],
            self.config["account_id"],
        )
        self.backtest_events = BacktestEventBridge(
            Redis.from_url(
                os.getenv(
                    "REDIS_URL",
                    f"redis://{self.config['redis_host']}:{self.config['redis_port']}/0",
                ),
                decode_responses=True,
                protocol=2,
                socket_connect_timeout=3,
                socket_timeout=5,
            )
        )
        self.backtest_events.start()
        self.history_download_events = HistoryDownloadEventBridge(
            Redis.from_url(
                os.getenv(
                    "REDIS_URL",
                    f"redis://{self.config['redis_host']}:{self.config['redis_port']}/0",
                ),
                decode_responses=True,
                protocol=2,
                socket_connect_timeout=3,
                socket_timeout=5,
            )
        )
        self.history_download_events.start()

    async def handle_client(self, websocket: ServerConnection):
        assert self.subscription_manager is not None
        client_id = self.subscription_manager.register_client(websocket)
        for manager in self.additional.values():
            manager.register_client(websocket, client_id)
        logger.info("Client connected", extra={"event": "client_connected", "client_id": client_id})

        try:
            with bind_context(client_id=client_id):
                async for message_data in websocket:
                    try:
                        await self.handle_message(websocket, client_id, message_data)
                    except Exception as e:
                        logger.error("Error handling message: %s", e)
                        await websocket.send(json.dumps({"type": "error", "error": str(e)}))
        except websockets.exceptions.ConnectionClosed:
            pass
        finally:
            if self.backtest_events is not None:
                self.backtest_events.unsubscribe(websocket)
            if self.workspace:
                self.workspace.unsubscribe(websocket)
            if self.history_download_events is not None:
                self.history_download_events.unsubscribe(websocket)
            for manager in (self.subscription_manager, *self.additional.values()):
                await manager.unregister_client(client_id)

    async def handle_message(
        self, websocket: ServerConnection, client_id: int, message_data: Union[str, bytes]
    ):
        assert self.subscription_manager is not None
        message = json.loads(message_data)
        message_type = message.get("type")

        if message_type == "subscribeWorkspace" and self.workspace:
            self.workspace.subscribe(websocket, message)
        elif message_type == "unsubscribeWorkspace" and self.workspace:
            self.workspace.unsubscribe(websocket)
        elif message_type == "subscribeBacktests" and self.backtest_events is not None:
            await self.backtest_events.subscribe(websocket)

        elif message_type == "unsubscribeBacktests" and self.backtest_events is not None:
            self.backtest_events.unsubscribe(websocket)

        elif message_type in {"subscribeHistoryDownloads", "unsubscribeHistoryDownloads"}:
            await self._handle_history_download_message(websocket, message)

        elif message_type == "subscribeCandles":
            await self._handle_subscribe_candles_message(websocket, client_id, message)

        elif message_type == "unsubscribeCandles":
            await self._handle_unsubscribe_candles_message(client_id, message)

        elif message_type == "subscribeIndicator":
            await self._handle_subscribe_indicator_message(websocket, client_id, message)

        elif message_type == "unsubscribeIndicator":
            await self._handle_unsubscribe_indicator_message(websocket, client_id, message)

        else:
            logger.warning(f"Unknown message type: {message_type}")

    async def _handle_history_download_message(self, websocket: ServerConnection, message: dict):
        assert self.subscription_manager is not None
        market_id = self._market_id(message)
        if message["type"] == "subscribeHistoryDownloads":
            manager = await self.market_manager(market_id)
            await manager.market_resolver.resolve_stored(market_id)
            if self.history_download_events is not None:
                await self.history_download_events.subscribe(websocket, market_id)
        elif self.history_download_events is not None:
            self.history_download_events.unsubscribe(websocket, market_id)

    @staticmethod
    def _handoff(message: dict) -> dict:
        if "generation" not in message:
            return {}
        generation = message["generation"]
        if not isinstance(generation, str) or not 0 < len(generation) <= 128:
            raise ValueError("Invalid chart generation")
        return {"generation": generation}

    async def _handle_subscribe_candles_message(
        self,
        websocket: ServerConnection,
        client_id: int,
        message: dict,
    ) -> None:
        assert self.subscription_manager is not None
        market_id = self._market_id(message)
        timeframe = message.get("timeframe")

        if not isinstance(timeframe, str):
            raise ValueError("Missing timeframe")

        manager = await self.market_manager(market_id)
        await manager.subscribe_candles(client_id, market_id, timeframe, **self._handoff(message))
        await websocket.send(
            json.dumps({"type": "subscribed", "market_id": market_id, "timeframe": timeframe})
        )

    async def _handle_unsubscribe_candles_message(
        self,
        client_id: int,
        message: dict,
    ) -> None:
        assert self.subscription_manager is not None
        market_id = self._market_id(message)
        timeframe = message.get("timeframe")

        if not isinstance(timeframe, str):
            raise ValueError("Missing timeframe")

        for manager in (self.subscription_manager, *self.additional.values()):
            await manager.unsubscribe_candles(client_id, market_id, timeframe)

    async def _handle_subscribe_indicator_message(
        self,
        websocket: ServerConnection,
        client_id: int,
        message: dict,
    ) -> None:
        assert self.subscription_manager is not None
        market_id = self._market_id(message)
        timeframe = message.get("timeframe")
        indicator_id = message.get("indicatorId")
        client_indicator_id = message.get("clientIndicatorId")
        parameters = message.get("parameters") or {}

        if not isinstance(timeframe, str) or indicator_id is None or client_indicator_id is None:
            raise ValueError("Missing symbol, timeframe, indicatorId, or clientIndicatorId")

        manager = await self.market_manager(market_id)
        result = await manager.subscribe_indicator(
            client_id=client_id,
            market_id=market_id,
            timeframe=timeframe,
            indicator_id=int(indicator_id),
            parameters=parameters,
            client_indicator_id=str(client_indicator_id),
            **self._handoff(message),
        )
        await websocket.send(
            json.dumps(
                {
                    "type": "indicatorSubscribed",
                    "market_id": market_id,
                    "timeframe": timeframe,
                    "indicatorId": int(indicator_id),
                    "clientIndicatorId": str(client_indicator_id),
                    "streamId": result.get("stream_id"),
                }
            )
        )

    async def _handle_unsubscribe_indicator_message(
        self,
        websocket: ServerConnection,
        client_id: int,
        message: dict,
    ) -> None:
        assert self.subscription_manager is not None
        market_id = self._market_id(message)
        timeframe = message.get("timeframe")
        indicator_id = message.get("indicatorId")
        client_indicator_id = message.get("clientIndicatorId")
        parameters = message.get("parameters") or {}

        if not isinstance(timeframe, str) or indicator_id is None or client_indicator_id is None:
            raise ValueError("Missing symbol, timeframe, indicatorId, or clientIndicatorId")

        for manager in (self.subscription_manager, *self.additional.values()):
            await manager.unsubscribe_indicator(
                client_id=client_id,
                market_id=market_id,
                timeframe=timeframe,
                indicator_id=int(indicator_id),
                parameters=parameters,
                **({"client_indicator_id": client_indicator_id} if self._handoff(message) else {}),
            )

        await websocket.send(
            json.dumps(
                {
                    "type": "indicatorUnsubscribed",
                    "market_id": market_id,
                    "timeframe": timeframe,
                    "indicatorId": int(indicator_id),
                    "clientIndicatorId": str(client_indicator_id),
                }
            )
        )

    @staticmethod
    def _market_id(message: dict) -> int:
        market_id = message.get("market_id")
        if isinstance(market_id, bool) or not isinstance(market_id, int) or market_id <= 0:
            raise ValueError("A positive market_id is required")
        return market_id

    async def health_handler(self, request):
        return web.Response(text='{"status": "healthy"}', content_type="application/json")

    async def start_health_server(self):
        self.health_app = web.Application()
        self.health_app.router.add_get("/health", self.health_handler)

        self.health_runner = web.AppRunner(self.health_app)
        await self.health_runner.setup()

        health_port = self.config.get("health_port", 8081)
        site = web.TCPSite(self.health_runner, "0.0.0.0", health_port)
        await site.start()
        logger.info(f"Health check server running on port {health_port}")

    async def start(self, stop_event: asyncio.Event):
        await self.initialize()
        await self.start_health_server()

        try:
            async with websockets.serve(self.handle_client, "0.0.0.0", self.config["ws_port"]):
                logger.info(f"WebSocket server running on port {self.config['ws_port']}")
                await stop_event.wait()
                logger.info("Shutdown signal received, stopping WebSocket server")
        finally:
            await self.shutdown()

    async def shutdown(self):
        async with self._shutdown_lock:
            if self._is_shutdown:
                return
            self._is_shutdown = True

            if self.health_runner:
                await self.health_runner.cleanup()
                self.health_runner = None

            if self.backtest_events is not None:
                await self.backtest_events.close()
                self.backtest_events = None
            if self.workspace:
                await self.workspace.close()
                self.workspace = None

            if self.history_download_events is not None:
                await self.history_download_events.close()
                self.history_download_events = None

            for manager in self.additional.values():
                await manager.redis_consumer.disconnect()
                await manager.indicator_api_client.close()
                await manager.broker_client.close()
            self.additional.clear()
            if self.redis_consumer:
                await self.redis_consumer.disconnect()
                self.redis_consumer = None

            if self.indicator_api_client:
                await self.indicator_api_client.close()
                self.indicator_api_client = None

            if self.broker_client:
                await self.broker_client.close()
                self.broker_client = None


async def main():
    broker_host = os.getenv("BROKER_SERVICE_HOST", "broker-service")
    broker_port = int(os.getenv("BROKER_SERVICE_PORT", "8080"))
    broker_service_url = os.getenv(
        "BROKER_SERVICE_BASE_URL",
        f"http://{broker_host}:{broker_port}",
    )

    indicator_host = os.getenv("INDICATOR_API_HOST", "indicator-api")
    indicator_port = int(os.getenv("INDICATOR_API_PORT", "8080"))
    indicator_api_url = os.getenv(
        "INDICATOR_API_BASE_URL",
        f"http://{indicator_host}:{indicator_port}",
    )

    config = {
        "ws_port": int(os.getenv("REALTIME_SERVICE_WS_PORT", "8080")),
        "health_port": int(os.getenv("REALTIME_SERVICE_HEALTH_PORT", "8081")),
        "redis_host": os.getenv("REDIS_HOST", "redis"),
        "redis_port": int(os.getenv("REDIS_PORT", "6379")),
        "broker_service_url": broker_service_url,
        "indicator_api_url": indicator_api_url,
        "account_id": os.getenv("ACCOUNT_ID"),
        "broker_environment": os.getenv("CTRADER_HOST_TYPE", ""),
        "redis_block_ms": int(os.getenv("REALTIME_SERVICE_REDIS_BLOCK_MS", "5000")),
        "redis_batch_size": int(os.getenv("REALTIME_SERVICE_REDIS_BATCH_SIZE", "100")),
    }

    if not config["account_id"]:
        logger.error("ACCOUNT_ID environment variable required")
        sys.exit(1)

    server = WebSocketServer(config)

    stop_event = asyncio.Event()

    def signal_handler():
        stop_event.set()

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, signal_handler)

    try:
        await server.start(stop_event)
    except KeyboardInterrupt:
        stop_event.set()
    finally:
        await server.shutdown()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except RuntimeError as exc:
        if str(exc) == "Event loop stopped before Future completed.":
            logger.info("Event loop stopped during shutdown; exiting cleanly")
        else:
            raise
