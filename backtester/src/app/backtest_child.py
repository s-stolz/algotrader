"""Spawned backtest execution and Linux process-tree supervision."""

from __future__ import annotations

import ctypes
import logging
import os
import signal
import sys
from copy import deepcopy
from dataclasses import dataclass, replace
from functools import partial
from multiprocessing import get_context
from multiprocessing.connection import Connection
from multiprocessing.process import BaseProcess
from pathlib import Path
from time import perf_counter
from time import sleep as default_sleep
from typing import Callable, Literal, Protocol, cast

from adapters.db_accessor import DatabaseAccessorHistoricalDataAdapter, HistoricalBarDataAdapter
from data.normalization import HistoricalDataUnavailableError
from data.reuse.candles import CachedCandles
from data.reuse.shared import CacheLease, Entry, ReuseCounts, RunCache, active_cache
from domain.progress import STAGES, ProgressStage, observe_progress
from domain.types import BacktestRequest, BacktestRequestSnapshot, BacktestResult, Fill, Trade
from strategies.registry import (
    StrategyVersionUnavailableError,
    resolve_submitted_strategy,
)

from app.backtest_runner import run_backtest_with_market_data
from app.input_cache import WorkerInputCache

_LOGGER = logging.getLogger("app.backtest_worker")
_DEFAULT_FAILURE_CODE = "backtest_failed"
_DEFAULT_FAILURE_MESSAGE = "Backtest execution failed"


class ProgressCounter(Protocol):
    value: int
    processed: int
    total: int


class _SharedProgress(ctypes.Structure):
    _fields_ = [("value", ctypes.c_int), ("processed", ctypes.c_int64), ("total", ctypes.c_int64)]


@dataclass(frozen=True)
class CompactBacktestResult:
    """Pickle-safe child result that deliberately excludes the equity curve."""

    request: BacktestRequest
    fills: list[Fill]
    trades: list[Trade]
    metrics: dict[str, float | Literal["infinity"] | None]
    diagnostics: dict[str, object]
    execution_duration_ms: int
    replay_descriptor: dict[str, object] | None = None
    completed_inputs: tuple[Entry, ...] = ()
    reuse_counts: ReuseCounts | None = None

    @classmethod
    def from_result(
        cls,
        result: BacktestResult,
        *,
        execution_duration_ms: int,
    ) -> "CompactBacktestResult":
        return cls(
            request=result.request,
            fills=deepcopy(result.fills),
            trades=deepcopy(result.trades),
            metrics=deepcopy(result.metrics),
            diagnostics=deepcopy(result.diagnostics),
            replay_descriptor=(
                deepcopy(dict(result.replay_descriptor))
                if result.replay_descriptor is not None
                else None
            ),
            execution_duration_ms=max(0, int(execution_duration_ms)),
        )

    def to_result(self) -> BacktestResult:
        return BacktestResult(
            request=self.request,
            fills=deepcopy(self.fills),
            trades=deepcopy(self.trades),
            metrics=deepcopy(self.metrics),
            diagnostics=deepcopy(self.diagnostics),
            replay_descriptor=deepcopy(self.replay_descriptor),
        )


@dataclass(frozen=True)
class CompactBacktestFailure:
    """Pickle-safe child failure containing only public error details."""

    error_code: str
    error_message: str


@dataclass(frozen=True)
class CompactBacktestCancelled:
    """The execution tree was stopped and reaped after durable cancellation."""


class ProcessBacktestChildExecutor:
    """Runs one claimed request in a supervised, spawned process tree."""

    def __init__(
        self,
        *,
        execute_fn: (
            Callable[
                [BacktestRequestSnapshot],
                CompactBacktestResult | CompactBacktestFailure,
            ]
            | None
        ) = None,
    ) -> None:
        self._execute_fn = execute_fn or execute_backtest_child
        self.input_cache = WorkerInputCache()

    def execute(
        self,
        snapshot: BacktestRequestSnapshot,
        *,
        backtest_id: str | None = None,
        run_ordinal: int = 0,
        on_poll: Callable[[], bool | None] | None = None,
        on_progress: Callable[[ProgressStage], None] | None = None,
        on_simulation: Callable[[int, int], None] | None = None,
    ) -> CompactBacktestResult | CompactBacktestFailure | CompactBacktestCancelled:
        if sys.platform != "linux":
            raise ChildExitUnconfirmedError("Backtest supervision requires Linux child subreaping")
        context = get_context("spawn")
        cancel_requested = context.Event()
        # One writer, one reader, no locks or queues that cancellation could strand.
        progress = cast(ProgressCounter, context.RawValue(_SharedProgress, -1, 0, 0))
        poll = _observe_child(progress, on_progress, on_simulation, on_poll)

        parent, child = context.Pipe(duplex=False)
        allocation = (
            self.input_cache.begin(
                backtest_id, run_ordinal, snapshot.payload.get("input_reuse_until", {})
            )
            if backtest_id is not None
            else None
        )
        execute = self._execute_fn
        if allocation is not None:
            execute = partial(_with_input_cache, allocation.lease, execute)
            allocation.start()
        process = context.Process(
            target=_run_child, args=(child, execute, snapshot, cancel_requested, progress)
        )
        try:
            process.start()
            child.close()
            outcome = self._wait_for_child(process, parent, poll, cancel_requested)
            poll()
        except ChildExitUnconfirmedError:
            raise
        except BaseException as exc:
            if process.is_alive():
                _stop_child(process)
            raise ChildExitUnconfirmedError(
                "Backtest supervisor interrupted before descendant exit was confirmed"
            ) from exc
        finally:
            if allocation is not None:
                allocation.disconnect()
            child.close()
            parent.close()

        if allocation is not None:
            allocation.finish(
                outcome.completed_inputs if isinstance(outcome, CompactBacktestResult) else ()
            )
        return outcome

    def _wait_for_child(
        self,
        process: BaseProcess,
        parent: Connection,
        on_poll: Callable[[], bool | None] | None,
        cancel_requested,
    ) -> CompactBacktestResult | CompactBacktestFailure | CompactBacktestCancelled:
        outcome = None
        while True:
            if parent.poll(0.2):
                try:
                    outcome = parent.recv()
                except EOFError:
                    pass
                break
            if on_poll is not None and on_poll():
                cancel_requested.set()
            if not process.is_alive():
                break
        while process.is_alive():
            process.join(timeout=0.2)
            if on_poll is not None and on_poll():
                cancel_requested.set()
        process.join()
        if isinstance(outcome, ChildExitUnconfirmedError):
            raise outcome
        if process.exitcode != 0 or not isinstance(outcome, _ReapedChildResult):
            raise ChildExitUnconfirmedError("Backtest supervisor exited without verified tree exit")
        return outcome.result


def _observe_child(progress: ProgressCounter, on_progress, on_simulation, on_poll):
    last_stage = -1
    last_processed = -1

    def poll() -> bool | None:
        nonlocal last_stage, last_processed
        index = progress.value
        if 0 <= index < len(STAGES) and index > last_stage:
            last_stage = index
            if on_progress is not None:
                on_progress(STAGES[index])
        if index == STAGES.index("simulating") and on_simulation is not None:
            processed, total = progress.processed, progress.total
            if total > 0 and processed > last_processed:
                last_processed = processed
                on_simulation(processed, total)
        return on_poll() if on_poll is not None else None

    return poll


class ChildExitUnconfirmedError(RuntimeError):
    pass


@dataclass(frozen=True)
class _ReapedChildResult:
    result: CompactBacktestResult | CompactBacktestFailure | CompactBacktestCancelled


def _run_child(
    connection: Connection,
    execute_fn: Callable[[BacktestRequestSnapshot], CompactBacktestResult | CompactBacktestFailure],
    snapshot: BacktestRequestSnapshot,
    cancel_requested,
    progress: ProgressCounter | None = None,
) -> None:
    try:
        os.setsid()
        libc = ctypes.CDLL(None, use_errno=True)
        libc.prctl.argtypes = [
            ctypes.c_int,
            ctypes.c_ulong,
            ctypes.c_ulong,
            ctypes.c_ulong,
            ctypes.c_ulong,
        ]
        libc.prctl.restype = ctypes.c_int
        # This supervisor never executes strategy code. Orphans stay beneath it
        # even when a descendant double-forks or creates a new session.
        if libc.prctl(36, 1, 0, 0, 0) != 0:  # PR_SET_CHILD_SUBREAPER
            raise ChildExitUnconfirmedError("Cannot enable backtest child subreaping")
        result = _supervise_execution(execute_fn, snapshot, cancel_requested, progress)
        _reap_descendants()
        connection.send(_ReapedChildResult(result))
    except BaseException:
        _LOGGER.exception("Backtest process tree exit could not be verified")
        connection.send(ChildExitUnconfirmedError("Backtest descendants have not been reaped"))
    finally:
        connection.close()


def _supervise_execution(
    execute_fn: Callable[[BacktestRequestSnapshot], CompactBacktestResult | CompactBacktestFailure],
    snapshot: BacktestRequestSnapshot,
    cancel_requested,
    progress: ProgressCounter | None = None,
) -> CompactBacktestResult | CompactBacktestFailure | CompactBacktestCancelled:
    context = get_context("spawn")
    parent, child = context.Pipe(duplex=False)
    process = context.Process(target=_execute_child, args=(child, execute_fn, snapshot, progress))
    outcome = None
    received = False
    try:
        process.start()
        child.close()
        while True:
            if cancel_requested.is_set():
                process.terminate()
                process.join(timeout=2.0)
                if process.is_alive():
                    process.kill()
                    process.join(timeout=2.0)
                if process.is_alive():
                    raise ChildExitUnconfirmedError(
                        "Backtest execution child exit could not be confirmed"
                    )
                return CompactBacktestCancelled()
            if not received and parent.poll(0.2):
                try:
                    outcome = parent.recv()
                except EOFError:
                    pass
                received = True
            if received:
                process.join(timeout=0.2)
            if not process.is_alive():
                break
        process.join()
        if process.exitcode == 0 and isinstance(
            outcome, (CompactBacktestResult, CompactBacktestFailure)
        ):
            return outcome
        return CompactBacktestFailure("child_process_failed", "Backtest child process failed")
    finally:
        parent.close()
        child.close()


def _execute_child(
    connection: Connection,
    execute_fn: Callable[[BacktestRequestSnapshot], CompactBacktestResult | CompactBacktestFailure],
    snapshot: BacktestRequestSnapshot,
    progress: ProgressCounter | None = None,
) -> None:
    def advance(stage: ProgressStage) -> None:
        if progress is not None:
            progress.value = STAGES.index(stage)

    def simulation(processed: int, total: int) -> None:
        if progress is not None:
            # Total is fixed for the run and published before the advancing count.
            progress.total = total
            progress.processed = processed

    try:
        with observe_progress(advance, simulation):
            connection.send(execute_fn(snapshot))
    finally:
        connection.close()


def _reap_descendants() -> None:
    for sig in (signal.SIGTERM, signal.SIGKILL):
        deadline = perf_counter() + 2.0
        while perf_counter() < deadline:
            try:
                # __WALL also includes descendants created by clone without SIGCHLD.
                while os.waitpid(-1, os.WNOHANG | 0x40000000)[0]:
                    pass
            except ChildProcessError:
                # Only ECHILD proves the entire adopted tree is gone. An empty
                # /proc snapshot alone can race with reparenting or exit.
                return
            try:
                for task in Path("/proc/self/task").iterdir():
                    for child in (task / "children").read_text().split():
                        try:
                            os.kill(int(child), sig)
                        except ProcessLookupError:
                            pass
            except OSError as exc:
                raise ChildExitUnconfirmedError("Cannot stop adopted backtest descendants") from exc
            default_sleep(0.05)
    raise ChildExitUnconfirmedError("Backtest descendants have not been reaped")


def _stop_child(process: BaseProcess) -> None:
    if process.pid is None:
        raise ChildExitUnconfirmedError("Backtest child process has no identity")
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        process.terminate()
    except PermissionError as exc:
        raise ChildExitUnconfirmedError("Cannot stop backtest child") from exc
    process.join(timeout=2.0)
    if process.is_alive():
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            process.kill()
        except PermissionError as exc:
            raise ChildExitUnconfirmedError("Cannot kill backtest child") from exc
        process.join(timeout=2.0)
    if process.is_alive():
        raise ChildExitUnconfirmedError("Backtest child exit could not be confirmed")


def _with_input_cache(lease: CacheLease, execute, snapshot: BacktestRequestSnapshot):
    cache = RunCache(lease, snapshot.to_request())
    token = active_cache.set(cache)
    try:
        result = execute(snapshot)
        if isinstance(result, CompactBacktestResult):
            return replace(
                result, completed_inputs=tuple(cache.completed), reuse_counts=cache.counts
            )
        return result
    finally:
        active_cache.reset(token)
        cache.close()


def execute_backtest_child(
    snapshot: BacktestRequestSnapshot,
    *,
    data_adapter: HistoricalBarDataAdapter | None = None,
) -> CompactBacktestResult | CompactBacktestFailure:
    """Resolve and execute the immutable request entirely inside the child."""

    try:
        request = snapshot.to_request()
        if request.strategy.strategy_version is None:
            raise StrategyVersionUnavailableError("strategy_version_unavailable")
        strategy = resolve_submitted_strategy(request.strategy)
        started_at = perf_counter()
        cache = active_cache.get()
        if cache is not None:
            data_adapter = CachedCandles(
                data_adapter or DatabaseAccessorHistoricalDataAdapter.for_request(request), cache
            )
        result = run_backtest_with_market_data(
            request=request,
            strategy=strategy,
            data_adapter=data_adapter,
        )
        execution_duration_ms = max(0, int(round((perf_counter() - started_at) * 1000)))
        return CompactBacktestResult.from_result(
            result,
            execution_duration_ms=execution_duration_ms,
        )
    except HistoricalDataUnavailableError:
        return CompactBacktestFailure(
            error_code="historical_data_unavailable",
            error_message=(
                "No historical candles are available for this Market and date range. "
                "Choose dates with stored data or backfill the missing candles."
            ),
        )
    except StrategyVersionUnavailableError:
        return CompactBacktestFailure(
            error_code="strategy_version_unavailable",
            error_message="Exact strategy version is unavailable",
        )
    except Exception:
        _LOGGER.exception("Backtest child execution failed")
        return CompactBacktestFailure(
            error_code=_DEFAULT_FAILURE_CODE,
            error_message=_DEFAULT_FAILURE_MESSAGE,
        )
