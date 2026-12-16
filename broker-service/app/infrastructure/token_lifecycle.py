from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import replace
from typing import Awaitable, Callable, Protocol

from app.infrastructure.ctrader_oauth_client import RefreshResult
from app.infrastructure.token_repository import CtraderTokenState
from app.settings import CtraderCredentials, Settings

logger = logging.getLogger(__name__)


class TokenRepository(Protocol):
    async def get_current_token(self) -> CtraderTokenState | None: ...

    async def set_current_token(self, state: CtraderTokenState) -> None: ...

    async def compare_and_set_current_token(
        self, previous: CtraderTokenState, state: CtraderTokenState
    ) -> bool: ...


class OAuthClient(Protocol):
    async def refresh_access_token(self, refresh_token: str) -> RefreshResult: ...


class TokenLifecycleManager:
    def __init__(
        self,
        settings: Settings,
        credentials: CtraderCredentials,
        repository: TokenRepository,
        oauth_client: OAuthClient,
    ) -> None:
        self._settings = settings
        self._credentials = credentials
        self._repository = repository
        self._oauth_client = oauth_client
        self._lock = asyncio.Lock()
        self._refresh_task: asyncio.Task[None] | None = None
        self._stopped = asyncio.Event()
        self._stopped.set()
        self._token_state: CtraderTokenState | None = None
        self._pending_rotation: CtraderTokenState | None = None
        self._source = "unknown"
        self._last_refresh_error: str | None = None
        self._last_refresh_at: int | None = None
        self._token_refreshed_callback: Callable[[], Awaitable[None]] | None = None

    def set_token_refreshed_callback(
        self,
        callback: Callable[[], Awaitable[None]],
    ) -> None:
        self._token_refreshed_callback = callback

    async def startup(self) -> None:
        async with self._lock:
            self._stopped.clear()
            state = await self._repository.get_current_token()
            if state is None:
                now = int(time.time())
                issued_at = self._credentials.access_token_issued_at or now
                expires_at = self._credentials.access_token_expires_at
                if expires_at is None:
                    expires_at = issued_at + self._credentials.access_token_expires_in_seconds
                state = CtraderTokenState(
                    access_token=self._credentials.access_token,
                    refresh_token=self._credentials.refresh_token,
                    expires_at=expires_at,
                    issued_at=issued_at,
                    client_id=self._credentials.client_id,
                    account_id=self._credentials.account_id,
                    environment=self._credentials.host_type,
                )
                await self._repository.set_current_token(state)
                self._source = "env"
            else:
                self._source = "redis"
                if (
                    (state.client_id and state.client_id != self._credentials.client_id)
                    or (state.account_id and state.account_id != self._credentials.account_id)
                    or (state.environment and state.environment != self._credentials.host_type)
                ):
                    raise RuntimeError(
                        "Stored broker credentials belong to another connection; "
                        "reconnect explicitly"
                    )
                if not state.client_id:
                    state = replace(
                        state,
                        client_id=self._credentials.client_id,
                        account_id=self._credentials.account_id,
                        environment=self._credentials.host_type,
                    )
                    await self._repository.set_current_token(state)

            self._token_state = state
            logger.info(
                "Initialized token lifecycle from %s (expires_at=%s)",
                self._source,
                state.expires_at,
            )

            if self._needs_refresh_now(state):
                await self._refresh_with_retries(starting=True)
            self._schedule_next_refresh()

    async def shutdown(self) -> None:
        self._stopped.set()
        async with self._lock:
            if self._refresh_task:
                self._refresh_task.cancel()
                self._refresh_task = None
            previous = self._token_state
            rotated = self._pending_rotation
            if previous is not None and rotated is not None and previous != rotated:
                try:
                    async with asyncio.timeout(5):
                        await self._persist_rotation(previous, rotated)
                except Exception:
                    logger.error(
                        "Could not persist rotated cTrader tokens before shutdown. "
                        "Broker reconnection may be required."
                    )

    def get_access_token(self) -> str:
        if self._token_state is None:
            raise RuntimeError("Token lifecycle manager is not initialized")
        return self._token_state.access_token

    def health_component(self) -> dict[str, str | None]:
        state = self._token_state
        if state is None:
            return {"status": "down", "detail": "token state not initialized"}

        now = int(time.time())
        next_refresh_at = state.expires_at - self._settings.broker_token_refresh_early_seconds
        detail = (
            f"source={self._source} expires_at={state.expires_at} "
            f"next_refresh_at={next_refresh_at} "
            f"seconds_until_expiry={max(0, state.expires_at - now)}"
        )
        if self._last_refresh_at is not None:
            detail = f"{detail} last_refresh_at={self._last_refresh_at}"
        if self._last_refresh_error:
            detail = f"{detail} last_error={self._last_refresh_error}"
            return {"status": "degraded", "detail": detail}
        return {"status": "up", "detail": detail}

    def _needs_refresh_now(self, state: CtraderTokenState) -> bool:
        refresh_at = state.expires_at - self._settings.broker_token_refresh_early_seconds
        return refresh_at <= int(time.time())

    def _seconds_until_refresh(self, state: CtraderTokenState) -> float:
        refresh_at = state.expires_at - self._settings.broker_token_refresh_early_seconds
        return max(0.0, float(refresh_at - int(time.time())))

    def _schedule_next_refresh(self) -> None:
        if self._stopped.is_set() or self._token_state is None:
            return
        delay = self._seconds_until_refresh(self._token_state)
        self._schedule_refresh_in(delay)

    def _schedule_refresh_in(self, delay: float) -> None:
        if self._refresh_task:
            self._refresh_task.cancel()
        logger.info("Scheduling next token refresh in %.2f seconds", delay)
        self._refresh_task = asyncio.create_task(self._run_scheduled_refresh(delay))

    async def _run_scheduled_refresh(self, delay: float) -> None:
        try:
            await asyncio.sleep(delay)
            async with self._lock:
                if self._stopped.is_set():
                    return
                await self._refresh_with_retries()
                self._schedule_next_refresh()
        except asyncio.CancelledError:
            return
        except Exception:
            logger.error("Scheduled token refresh task failed")
            async with self._lock:
                if not self._stopped.is_set():
                    retry_delay = float(
                        max(1, self._settings.broker_token_refresh_retry_delay_seconds)
                    )
                    self._schedule_refresh_in(retry_delay)

    async def _refresh_with_retries(self, *, starting: bool = False) -> None:
        max_retries = max(0, self._settings.broker_token_refresh_max_retries)
        delay_seconds = max(1, self._settings.broker_token_refresh_retry_delay_seconds)
        attempts = 0
        while not self._stopped.is_set():
            attempts += 1
            try:
                await self._refresh()
                self._last_refresh_error = None
                return
            except Exception:
                self._last_refresh_error = "renewal failed"
                logger.error(
                    "Failed to refresh cTrader token (account=%s attempt=%s)",
                    self._credentials.account_id,
                    attempts,
                )
                # Exiting startup would discard the only copy of a rotated pair
                # if Redis is temporarily unavailable.
                awaiting_first_write = (
                    starting
                    and self._pending_rotation is not None
                    and (self._pending_rotation != self._token_state)
                )
                if self._stopped.is_set() or (attempts > max_retries and not awaiting_first_write):
                    raise
                try:
                    await asyncio.wait_for(self._stopped.wait(), timeout=delay_seconds)
                except TimeoutError:
                    pass

    async def _refresh(self) -> None:
        previous = self._token_state
        if previous is None:
            raise RuntimeError("Token state missing during refresh")

        if self._pending_rotation is None:
            result = await self._oauth_client.refresh_access_token(previous.refresh_token)
            self._pending_rotation = replace(
                previous,
                access_token=result.access_token,
                refresh_token=result.refresh_token,
                issued_at=result.issued_at,
                expires_at=result.issued_at + result.expires_in,
                client_id=self._credentials.client_id,
                account_id=self._credentials.account_id,
                environment=self._credentials.host_type,
            )

        rotated = self._pending_rotation
        if previous != rotated:
            await self._persist_rotation(previous, rotated)
        if self._token_refreshed_callback is not None:
            await self._token_refreshed_callback()
        self._pending_rotation = None
        logger.info(
            "Successfully refreshed cTrader access token (expires_at=%s)", rotated.expires_at
        )

    async def _persist_rotation(
        self, previous: CtraderTokenState, rotated: CtraderTokenState
    ) -> None:
        if not await self._repository.compare_and_set_current_token(previous, rotated):
            self._stopped.set()
            self._pending_rotation = None
            raise RuntimeError("Broker credentials were replaced; restart the broker")
        self._token_state = rotated
        self._source = "refresh"
        self._last_refresh_at = int(time.time())
