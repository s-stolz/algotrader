"""Long-lived singleton worker for durable asynchronous backtest runs."""

from __future__ import annotations

import logging
import math
import re
from threading import Event, Lock, Thread
from time import monotonic
from typing import Any, Callable, Mapping, Protocol
from uuid import uuid4

from adapters.backtest_events import BacktestControlInbox, BacktestEventPublisher
from db_accessor_client.errors import CacheWorkerPreferredError
from domain.enums import BacktestRunStatus
from domain.types import (
    BacktestRequestSnapshot,
    BacktestResult,
    BacktestRunRecord,
)

from app.backtest_child import (
    _DEFAULT_FAILURE_CODE,
    _DEFAULT_FAILURE_MESSAGE,
    ChildExitUnconfirmedError,
    CompactBacktestCancelled,
    CompactBacktestFailure,
    CompactBacktestResult,
    ProcessBacktestChildExecutor,
)
from app.backtest_queue import _timestamp_ms

_LOGGER = logging.getLogger(__name__)
_PUBLIC_ERROR_CODE_PATTERN = re.compile(r"^[a-z0-9_]{1,64}$")
_EXCEPTION_DETAIL_PATTERN = re.compile(r"(?:^|\s)[A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception):")
_MAX_ERROR_MESSAGE_LENGTH = 500


class QueuedRunRepository(Protocol):
    def next_queued(self) -> BacktestRunRecord | None: ...

    def get(self, run_id: str) -> BacktestRunRecord | None: ...


class RunLifecyclePersistence(Protocol):
    def execution_slot(self) -> Mapping[str, Any]: ...

    def claim_execution(
        self, *, run_id: str, owner_token: str, started_at_ms: int, worker_id: str
    ) -> bool: ...

    def settle_failure(
        self,
        *,
        run_id: str,
        owner_token: str,
        completed_at_ms: int,
        error_code: str,
        error_message: str,
    ) -> bool: ...

    def settle_success(
        self,
        *,
        run_id: str,
        owner_token: str,
        completed_at_ms: int,
        result: BacktestResult,
        execution_duration_ms: int,
    ) -> bool: ...

    def settle_cancellation(
        self, *, run_id: str, owner_token: str, completed_at_ms: int
    ) -> bool: ...

    def reconcile_execution(self, *, completed_at_ms: int) -> int | None: ...

    def record_execution_fault(
        self, *, run_id: str, owner_token: str, code: str, message: str
    ) -> bool: ...


class BacktestChildExecutor(Protocol):
    def execute(
        self,
        snapshot: BacktestRequestSnapshot,
    ) -> CompactBacktestResult | CompactBacktestFailure | CompactBacktestCancelled: ...


class WorkerHeartbeatPublisher(Protocol):
    def __call__(
        self,
        *,
        worker_id: str,
        owner_token: str | None,
        fault_code: str | None = None,
        fault_message: str | None = None,
    ) -> Mapping[str, Any] | None: ...


class ExecutionOperationalError(RuntimeError):
    def __init__(self, code: str, run_id: str | None, message: str) -> None:
        self.code = code
        self.run_id = run_id
        super().__init__(message)


class BacktestWorker:
    """Selects, claims, executes, and completes one durable run at a time."""

    def __init__(
        self,
        *,
        repository: QueuedRunRepository,
        lifecycle: RunLifecyclePersistence,
        child_executor: BacktestChildExecutor | None = None,
        now_ms: Callable[[], int] | None = None,
        heartbeat_publisher: WorkerHeartbeatPublisher | None = None,
        heartbeat_interval_seconds: float = 5.0,
        inbox: BacktestControlInbox,
        events: BacktestEventPublisher | None = None,
    ) -> None:
        self._inbox = inbox
        self._events = events
        self._pending_notifications: set[str] = set()
        self._active_run_id: str | None = None
        self._retry_claim_at: float | None = None
        self._next_control_read = 0.0
        self._repository = repository
        self._lifecycle = lifecycle
        self._child_executor = child_executor or ProcessBacktestChildExecutor()
        self._now_ms = now_ms or _utc_now_ms
        if not math.isfinite(heartbeat_interval_seconds) or heartbeat_interval_seconds <= 0:
            raise ValueError("heartbeat_interval_seconds must be positive and finite")
        self._heartbeat_publisher = heartbeat_publisher
        self._heartbeat_interval_seconds = heartbeat_interval_seconds
        self._worker_id = str(uuid4())
        self._owner_lock = Lock()
        self._owner_token: str | None = None
        self._operational_fault_code: str | None = None

    def run_once(self) -> bool:
        """Process one successfully claimed run, or report that the queue is idle."""

        self._retry_claim_at = None
        while True:
            selected = self._repository.next_queued()
            if selected is None:
                return False
            if selected.status != BacktestRunStatus.QUEUED:
                continue
            owner_token = str(uuid4())
            try:
                claimed = self._lifecycle.claim_execution(
                    worker_id=self._worker_id,
                    run_id=selected.run_id,
                    owner_token=owner_token,
                    started_at_ms=self._now_ms(),
                )
            except CacheWorkerPreferredError as deferred:
                self._retry_claim_at = monotonic() + deferred.retry_after_seconds
                return False
            if not claimed:
                slot = self._lifecycle.execution_slot()
                if slot["fault_code"] is not None:
                    raise ExecutionOperationalError(
                        str(slot["fault_code"]),
                        slot["run_id"],
                        str(slot["fault_message"] or "Backtest execution slot is faulted"),
                    )
                if slot["owner_token"] is not None:
                    return False
                continue

            self._active_run_id = selected.run_id
            self._set_owner_token(owner_token)
            self._inbox.ready.set()
            return self._execute_claimed(selected, owner_token)

    def _publish_simulation(self, run_id: str, processed: int, total: int) -> None:
        if self._events is not None:
            self._events.progress(run_id, "simulating", processed=processed, total=total)

    def _publish_progress(self, run_id: str, stage: str) -> None:
        if self._events is not None:
            self._events.progress(run_id, stage)

    def _execute_claimed(self, selected: BacktestRunRecord, owner_token: str) -> bool:
        self._publish_progress(selected.run_id, "loading_data")
        try:
            if isinstance(self._child_executor, ProcessBacktestChildExecutor):
                outcome = self._child_executor.execute(
                    selected.request_snapshot,
                    backtest_id=selected.backtest_id,
                    run_ordinal=selected.run_ordinal,
                    on_poll=lambda: self._control_cancellation(selected.run_id),
                    on_progress=lambda stage: self._publish_progress(selected.run_id, stage),
                    on_simulation=lambda processed, total: self._publish_simulation(
                        selected.run_id, processed, total
                    ),
                )
            else:
                outcome = self._child_executor.execute(selected.request_snapshot)
        except ChildExitUnconfirmedError as exc:
            self._record_fault(selected.run_id, owner_token, "child_exit_unconfirmed", str(exc))
            raise ExecutionOperationalError(
                "child_exit_unconfirmed", selected.run_id, str(exc)
            ) from exc
        except Exception:
            _LOGGER.exception(
                "Backtest child process failed",
                extra={"run_id": selected.run_id},
            )
            self._persist_failure(
                run_id=selected.run_id,
                owner_token=owner_token,
                failure=CompactBacktestFailure(
                    error_code="child_process_failed",
                    error_message="Backtest child process failed",
                ),
            )
            self._set_owner_token(None)
            return True

        if isinstance(outcome, CompactBacktestCancelled) or self._cancellation_requested(
            selected.run_id
        ):
            self._settle_cancellation(selected.run_id, owner_token)
            self._set_owner_token(None)
            return True

        if isinstance(outcome, CompactBacktestFailure):
            error_code, _ = _sanitize_failure(outcome)
            _LOGGER.error(
                "Backtest child reported execution failure",
                extra={"run_id": selected.run_id, "error_code": error_code},
            )
            self._persist_failure(run_id=selected.run_id, owner_token=owner_token, failure=outcome)
            self._set_owner_token(None)
            return True

        compact_result = outcome
        if outcome.reuse_counts is not None:
            counts = outcome.reuse_counts
            _LOGGER.info(
                "Run input reuse: %d candle requests, %d cached candle ranges, "
                "%d cached indicator outputs, %d capacity misses",
                counts.candle_requests,
                counts.candle_hits,
                counts.indicator_hits,
                counts.capacity_misses,
                extra={"run_id": selected.run_id},
            )
        self._publish_progress(selected.run_id, "saving")
        try:
            completed = self._lifecycle.settle_success(
                run_id=selected.run_id,
                owner_token=owner_token,
                completed_at_ms=self._now_ms(),
                result=compact_result.to_result(),
                execution_duration_ms=compact_result.execution_duration_ms,
            )
        except Exception:
            _LOGGER.exception(
                "Failed to persist backtest run completion",
                extra={"run_id": selected.run_id},
            )
            self._record_fault(
                selected.run_id,
                owner_token,
                "terminal_persistence_failed",
                "Backtest run completion could not be persisted",
            )
            raise
        if not completed:
            if self._cancellation_requested(selected.run_id):
                self._settle_cancellation(selected.run_id, owner_token)
                self._set_owner_token(None)
                return True
            _LOGGER.error(
                "Backtest run completion was not persisted",
                extra={"run_id": selected.run_id},
            )
            self._record_fault(
                selected.run_id,
                owner_token,
                "lost_ownership",
                "Backtest run completion was rejected by storage",
            )
            raise ExecutionOperationalError(
                "lost_ownership",
                selected.run_id,
                f"Backtest run completion was not persisted: {selected.run_id}",
            )
        self._set_owner_token(None)
        return True

    def _persist_failure(
        self,
        *,
        run_id: str,
        owner_token: str,
        failure: CompactBacktestFailure,
    ) -> None:
        error_code, error_message = _sanitize_failure(failure)
        try:
            failed = self._lifecycle.settle_failure(
                run_id=run_id,
                owner_token=owner_token,
                completed_at_ms=self._now_ms(),
                error_code=error_code,
                error_message=error_message,
            )
        except Exception:
            _LOGGER.exception(
                "Failed to persist backtest run failure",
                extra={"run_id": run_id},
            )
            self._record_fault(
                run_id,
                owner_token,
                "terminal_persistence_failed",
                "Backtest run failure could not be persisted",
            )
            raise
        if not failed:
            if self._cancellation_requested(run_id):
                self._settle_cancellation(run_id, owner_token)
                return
            _LOGGER.error(
                "Backtest run failure was not persisted",
                extra={"run_id": run_id},
            )
            self._record_fault(
                run_id,
                owner_token,
                "lost_ownership",
                "Backtest run failure was rejected by storage",
            )
            raise ExecutionOperationalError(
                "lost_ownership", run_id, f"Backtest run failure was not persisted: {run_id}"
            )

    def _control_cancellation(self, run_id: str) -> bool:
        if not self._inbox.ready.is_set() or monotonic() < self._next_control_read:
            return False
        self._pending_notifications.update(self._inbox.take())
        try:
            run = self._repository.get(run_id)
            if run is None:
                raise RuntimeError("Active run is unavailable")
            return run.status == BacktestRunStatus.CANCELLING
        except Exception:
            # A communication outage must not kill otherwise valid computation.
            # Retry this specific notification; this is not a periodic state scan.
            _LOGGER.exception("Cancellation notification could not be reconciled; retrying")
            self._next_control_read = monotonic() + 1
            self._inbox.ready.set()
            return False

    def _cancellation_requested(self, run_id: str) -> bool:
        try:
            run = self._repository.get(run_id)
        except Exception as exc:
            self._record_fault(
                run_id,
                self._owner_token or "",
                "cancellation_state_unavailable",
                "Backtest cancellation state could not be read",
            )
            raise ExecutionOperationalError(
                "cancellation_state_unavailable",
                run_id,
                "Backtest cancellation state could not be read",
            ) from exc
        if run is None:
            self._record_fault(
                run_id,
                self._owner_token or "",
                "lost_ownership",
                "Claimed backtest run disappeared",
            )
            raise ExecutionOperationalError(
                "lost_ownership", run_id, "Claimed backtest run disappeared"
            )
        return run.status == BacktestRunStatus.CANCELLING

    def _settle_cancellation(self, run_id: str, owner_token: str) -> None:
        try:
            settled = self._lifecycle.settle_cancellation(
                run_id=run_id, owner_token=owner_token, completed_at_ms=self._now_ms()
            )
        except Exception:
            self._record_fault(
                run_id,
                owner_token,
                "terminal_persistence_failed",
                "Backtest cancellation could not be persisted",
            )
            raise
        if not settled:
            self._record_fault(
                run_id,
                owner_token,
                "lost_ownership",
                "Backtest cancellation was rejected by storage",
            )
            raise ExecutionOperationalError(
                "lost_ownership", run_id, "Backtest cancellation was not persisted"
            )

    def _record_fault(self, run_id: str, owner_token: str, code: str, message: str) -> None:
        self._operational_fault_code = code
        _LOGGER.error(
            "Backtest execution fault",
            extra={
                "run_id": run_id,
                "fault_code": code,
                "worker_id": self._worker_id,
            },
        )
        try:
            self._lifecycle.record_execution_fault(
                run_id=run_id, owner_token=owner_token, code=code, message=message
            )
        except Exception:
            _LOGGER.exception("Failed to record backtest execution fault", extra={"run_id": run_id})

    def run_forever(
        self,
        *,
        stop_requested: Callable[[], bool] | None = None,
    ) -> None:
        if self._events is not None:
            self._events.start()
        self._inbox.start()
        heartbeat_stop = Event()
        heartbeat_thread = None
        if self._heartbeat_publisher is not None:
            heartbeat_thread = Thread(
                target=self._heartbeat_loop,
                args=(heartbeat_stop,),
                daemon=True,
                name="backtest-worker-heartbeat",
            )
            heartbeat_thread.start()
        try:
            self.reconcile_running_runs()
            should_stop = stop_requested or (lambda: False)
            self._run_queue(should_stop)
        except ExecutionOperationalError as exc:
            _LOGGER.error(
                "Backtest worker operational fault",
                extra={
                    "run_id": exc.run_id,
                    "fault_code": exc.code,
                    "worker_id": self._worker_id,
                },
            )
            heartbeat_stop.set()
            if heartbeat_thread is not None:
                heartbeat_thread.join()
            self._publish_heartbeat(exc.code, str(exc))
            raise
        except Exception:
            heartbeat_stop.set()
            if heartbeat_thread is not None:
                heartbeat_thread.join()
            self._publish_heartbeat(
                self._operational_fault_code or "worker_unavailable",
                "Backtest worker stopped after an operational error",
            )
            raise
        finally:
            heartbeat_stop.set()
            if heartbeat_thread is not None and heartbeat_thread.is_alive():
                heartbeat_thread.join()
            if (
                isinstance(self._child_executor, ProcessBacktestChildExecutor)
                and self._operational_fault_code != "child_exit_unconfirmed"
            ):
                self._child_executor.input_cache.close()
            self._close_transports()

    def _close_transports(self) -> None:
        self._inbox.close()
        if self._events is not None:
            self._events.close()

    def _run_queue(self, should_stop: Callable[[], bool]) -> None:
        while not should_stop():
            self._pending_notifications.update(self._inbox.take())
            processed = self.run_once()
            self._inbox.acknowledge(set(self._pending_notifications))
            self._pending_notifications.clear()
            if not processed:
                while not should_stop() and not self._inbox.ready.wait(0.5):
                    if self._retry_claim_at is not None and monotonic() >= self._retry_claim_at:
                        break

    def _set_owner_token(self, owner_token: str | None) -> None:
        with self._owner_lock:
            self._owner_token = owner_token
            if owner_token is None:
                self._active_run_id = None
        if self._events is not None:
            self._events.changed()

    def _publish_heartbeat(
        self, fault_code: str | None = None, fault_message: str | None = None
    ) -> None:
        if self._heartbeat_publisher is None:
            return
        with self._owner_lock:
            owner_token = self._owner_token
            run_id = self._active_run_id
        try:
            heartbeat = self._heartbeat_publisher(
                worker_id=self._worker_id,
                owner_token=owner_token,
                fault_code=fault_code,
                fault_message=fault_message,
            )
            if self._events is not None and heartbeat is not None:
                # A fenced write can return a newer owner: do not label it with
                # the old run captured before the HTTP call.
                if heartbeat["owner_token"] == owner_token:
                    self._events.health(
                        {
                            "run_id": run_id,
                            "heartbeat_at_ms": _timestamp_ms(heartbeat["heartbeat_at"]),
                            "fault_code": heartbeat["fault_code"],
                            "fault_message": heartbeat["fault_message"],
                        }
                    )
        except Exception:
            _LOGGER.exception("Backtest worker heartbeat could not be persisted")

    def _heartbeat_loop(self, stop: Event) -> None:
        self._publish_heartbeat()
        while not stop.wait(self._heartbeat_interval_seconds):
            self._publish_heartbeat()

    def reconcile_running_runs(self) -> None:
        """Reconcile only after storage confirms the execution slot is free."""

        slot = self._lifecycle.execution_slot()
        if slot["owner_token"] is not None or slot["fault_code"] is not None:
            raise ExecutionOperationalError(
                str(slot["fault_code"] or "ownership_held"),
                slot["run_id"],
                "Previous execution may still be active; operator recovery is required",
            )
        try:
            reconciled = self._lifecycle.reconcile_execution(completed_at_ms=self._now_ms())
        except Exception as exc:
            raise ExecutionOperationalError(
                "reconciliation_failed", None, "Interrupted runs could not be reconciled"
            ) from exc
        if reconciled is None:
            raise ExecutionOperationalError(
                "ownership_held", None, "Execution slot became unavailable during reconciliation"
            )
        if reconciled:
            _LOGGER.warning("Reconciled interrupted backtest runs", extra={"count": reconciled})


def _utc_now_ms() -> int:
    from datetime import datetime, timezone

    return int(datetime.now(timezone.utc).timestamp() * 1000)


def _sanitize_failure(failure: CompactBacktestFailure) -> tuple[str, str]:
    error_code = failure.error_code.strip()
    if not _PUBLIC_ERROR_CODE_PATTERN.fullmatch(error_code):
        error_code = _DEFAULT_FAILURE_CODE

    error_message = failure.error_message.strip()
    if (
        not error_message
        or "\n" in error_message
        or "traceback" in error_message.lower()
        or _EXCEPTION_DETAIL_PATTERN.search(error_message)
    ):
        error_message = _DEFAULT_FAILURE_MESSAGE

    return error_code, error_message[:_MAX_ERROR_MESSAGE_LENGTH]
