import asyncio
import logging
import uuid

from app.application.services import (
    AccountService,
    MarketDataService,
    OrderService,
    PositionService,
)
from app.domain.models import Account
from app.infrastructure.account_events import AccountPublisher
from app.infrastructure.ctrader_client import CtraderClient
from app.infrastructure.ctrader_oauth_client import CtraderOAuthClient
from app.infrastructure.redis_streams_publisher import RedisStreamsPublisher
from app.infrastructure.stream_registry import StreamRegistry
from app.infrastructure.token_lifecycle import TokenLifecycleManager
from app.infrastructure.token_repository import RedisTokenRepository
from app.infrastructure.trendbar_stream_registry import TrendbarStreamRegistry
from app.settings import CtraderCredentials, Settings
from redis.asyncio import Redis

logger = logging.getLogger(__name__)


class BrokerHost:
    def __init__(self, credentials: CtraderCredentials, settings: Settings, redis: Redis) -> None:
        self.broker_client = CtraderClient(
            credentials,
            request_timeout=settings.ctrader_request_timeout_seconds,
        )
        self.redis_publisher = RedisStreamsPublisher(
            redis,
            settings,
            environment=credentials.host_type,
        )
        self.stream_registry = StreamRegistry(
            subscribe_fn=self.broker_client.register_tick_handler,
            unsubscribe_fn=self.broker_client.unregister_tick_handler,
            publisher=self.redis_publisher.publish_tick,
            settings=settings,
        )
        self.trendbar_stream_registry = TrendbarStreamRegistry(
            subscribe_fn=self.broker_client.register_trendbar_handler,
            unsubscribe_fn=self.broker_client.unregister_trendbar_handler,
            publisher=self.redis_publisher.publish_candle,
            reset_snapshot=self.redis_publisher.reset_candle_snapshot,
            settings=settings,
        )

        self.order_service = OrderService(self.broker_client)
        self.position_service = PositionService(self.broker_client)
        self.market_data_service = MarketDataService(
            self.broker_client,
            self.stream_registry,
            self.trendbar_stream_registry,
        )

    async def shutdown(self) -> None:
        await self.stream_registry.shutdown()
        await self.trendbar_stream_registry.shutdown()
        await self.broker_client.disconnect()


class EnrolledAccount:
    def __init__(
        self, credentials: CtraderCredentials, host: BrokerHost, lifecycle: TokenLifecycleManager
    ):
        self.account_id = credentials.account_id
        self.environment = credentials.host_type
        self.host = host
        self.lifecycle = lifecycle
        self.host.broker_client.bind_account(int(self.account_id), self.access_token)
        lifecycle.set_token_refreshed_callback(host.broker_client.access_token_refreshed)

    def access_token(self) -> str:
        if self.lifecycle.health_component()["status"] != "up":
            raise RuntimeError("Account authorization unavailable")
        return self.lifecycle.get_access_token()

    @property
    def available(self) -> bool:
        return (
            self.host.broker_client.is_connected
            and self.lifecycle.health_component()["status"] == "up"
        )

    async def read(self) -> Account | None:
        if not self.available:
            return None
        try:
            accounts = await self.host.broker_client.list_accounts(int(self.account_id))
            return next(
                (
                    account
                    for account in accounts
                    if account.broker_name
                    and account.broker_name.strip()
                    and account.access_rights != "NO_LOGIN"
                ),
                None,
            )
        except Exception:
            logger.warning("Account verification failed for %s", self.account_id)
            return None

    async def initialize(self, retry_delay: int) -> None:
        while True:
            try:
                await self.lifecycle.startup()
                return
            except Exception:
                logger.warning("Authorization unavailable for account %s", self.account_id)
                await asyncio.sleep(max(1, retry_delay))


class EnrolledAccountService(AccountService):
    def __init__(self, primary: CtraderClient, accounts: dict[str, EnrolledAccount]) -> None:
        super().__init__(primary)
        self.accounts = accounts

    async def list_accounts(self) -> list[Account]:
        results = await asyncio.gather(*(entry.read() for entry in self.accounts.values()))
        return [account for account in results if account is not None]


class ServiceContainer:
    """Own one transport per environment and one renewal lifecycle per account."""

    def __init__(self, settings: Settings) -> None:
        self.instance_id = uuid.uuid4().hex
        self.settings = settings
        self.credentials = settings.load_credentials()
        self.redis: Redis = Redis.from_url(settings.redis_url)
        self.hosts: dict[str, BrokerHost] = {}
        self.accounts: dict[str, EnrolledAccount] = {}
        self._startup_tasks: list[asyncio.Task[None]] = []
        for credentials in settings.enrolled_accounts(self.credentials):
            environment = credentials.host_type
            if environment not in self.hosts:
                self.hosts[environment] = BrokerHost(credentials, settings, self.redis)
            account_id = int(credentials.account_id)
            self.hosts[environment].broker_client.publishers[account_id] = AccountPublisher(
                self.redis, environment, account_id, settings.account_stream_maxlen
            )
            key = settings.broker_token_redis_key
            if credentials.account_id != self.credentials.account_id:
                key += f":{environment}:{credentials.account_id}"
            lifecycle = TokenLifecycleManager(
                settings,
                credentials,
                RedisTokenRepository(self.redis, key),
                CtraderOAuthClient(credentials),
            )
            self.accounts[credentials.account_id] = EnrolledAccount(
                credentials, self.hosts[environment], lifecycle
            )

        primary = self.hosts[self.credentials.host_type].broker_client
        self.account_service = EnrolledAccountService(primary, self.accounts)

    async def startup(self) -> None:
        owner, *peers = [host.broker_client for host in self.hosts.values()]
        self._startup_tasks = [
            asyncio.create_task(owner.connect(*peers)),
            *(
                asyncio.create_task(
                    entry.initialize(self.settings.broker_token_refresh_retry_delay_seconds)
                )
                for entry in self.accounts.values()
                if entry.account_id not in self.settings.pending_reconnects
            ),
        ]
        await asyncio.wait(
            self._startup_tasks, timeout=self.settings.ctrader_request_timeout_seconds
        )

    async def shutdown(self) -> None:
        for task in self._startup_tasks:
            task.cancel()
        await asyncio.gather(*self._startup_tasks, return_exceptions=True)
        for host in reversed(self.hosts.values()):
            await host.shutdown()
        await asyncio.gather(*(entry.lifecycle.shutdown() for entry in self.accounts.values()))
        await self.redis.aclose()

    @property
    def ctrader_connections(self) -> dict[str, bool]:
        return {
            environment: host.broker_client.is_connected for environment, host in self.hosts.items()
        }

    @property
    def active_streams(self) -> int:
        return sum(host.stream_registry.active_stream_count() for host in self.hosts.values())

    @property
    def active_trendbar_streams(self) -> int:
        return sum(
            host.trendbar_stream_registry.active_stream_count() for host in self.hosts.values()
        )

    @property
    def token_lifecycle_component(self) -> dict[str, str | None]:
        components = [entry.lifecycle.health_component() for entry in self.accounts.values()]
        return next(
            (component for component in components if component["status"] != "up"), components[0]
        )
