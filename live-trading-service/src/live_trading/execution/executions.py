"""Confirmed execution lifecycle and demo dispatch."""

import asyncio
import logging
from dataclasses import dataclass, field
from functools import partial
from uuid import UUID

from domain.types import StrategyConfig
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from strategies.registry import StrategyVersionUnavailableError, build_strategy
from strategy_engine.evaluation import OrderDecision, TargetDecision
from strategy_engine.indicator_inputs import validate_session_timeframes

from live_trading.accounts.workspace import Decision, Runtime, Supervisor
from live_trading.bots.bot_configuration import required_inputs
from live_trading.bots.candle_feed import CandleFeed, broker_market, validate_inputs
from live_trading.bots.strategy_catalog import current_strategy
from live_trading.execution.demo_execution import (
    DemoExecution,
    netted_verified,
    prepare_demo,
    supported,
)
from live_trading.execution.entry_protection import TIERS_UNAVAILABLE

logger = logging.getLogger(__name__)


class Confirmation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    demo_orders: bool = False
    live_orders: bool = Field(default=False, strict=True)


def confirmed_dispatch(confirmation, environment):
    demo_orders = confirmation.pop("demo_orders", False)
    live_orders = confirmation.pop("live_orders", False)
    if (demo_orders and environment != "demo") or (live_orders and environment != "live"):
        raise HTTPException(403, "Confirm orders for the selected environment")
    return demo_orders or live_orders


class StopConfirmation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    execution_id: int = Field(strict=True, gt=0, lt=2**53)
    retain_entries: bool = False


def revision(config, demo_orders=False):
    if config["timeframe"] in ("W1", "MN1"):
        raise HTTPException(409, "Recording supports strategies on intraday and daily bars.")
    try:
        entry = current_strategy(config["strategy_id"])
        if config["execution"].get("sizing", {}).get("mode") == "strategy" and (
            entry.execution_mode != config.get("execution_mode") or "sizing" not in entry.provides
        ):
            raise HTTPException(409, "Choose a strategy that provides sizing")
        strategy, _ = build_strategy(
            StrategyConfig(entry.strategy_id, config["parameters"], config["strategy_version"]),
            entry,
        )
        validate_session_timeframes(strategy, config["timeframe"], 0)
        if demo_orders:
            mode = "orders" if strategy.order_model is not None else "targets"
            if mode != entry.execution_mode or mode != config.get("execution_mode", "targets"):
                raise HTTPException(409, "Check the saved strategy execution mode")
        if demo_orders and strategy.metadata.get("requires_native_take_profit_tiers"):
            raise HTTPException(409, TIERS_UNAVAILABLE)
        return strategy
    except (ValueError, StrategyVersionUnavailableError) as exc:
        raise HTTPException(
            409,
            "Saved strategy revision unavailable. Copy configuration to choose an active version.",
        ) from exc


def restriction(view, instrument, demo=None):
    if not view:
        return "Reconciling account"
    if view["permission"] != "Trading":
        return "Monitoring only"
    if demo and demo.netting:
        return demo.netting.reason
    if view["mode"] == "NETTED" and any(
        item["instrumentId"] == instrument for item in view["positions"] + view["orders"]
    ):
        return "Waiting for a flat instrument with no pending orders"
    return None


@dataclass
class RecordingAdapter:
    targets: list[dict] = field(default_factory=list)

    commands: list = field(default_factory=list)

    def dispatch(self, boundary, target):
        if isinstance(target, OrderDecision):
            self.commands.extend(target.commands)
            return
        self.targets.append(dict(boundary_ms=boundary, target=target))


@dataclass
class Execution:
    url: str
    bot_id: int
    run: dict
    runtime: Runtime
    feed: CandleFeed
    adapter: RecordingAdapter = field(default_factory=RecordingAdapter)
    reason: str = "Waiting for completed candles"
    unplaced_exit: str = ""
    task: asyncio.Task | None = None
    stopped: bool = False
    retain_entries: bool = False
    stop_pending: bool = False
    demo: DemoExecution | None = None

    def begin(self, demo):
        self.demo = demo
        if demo:
            demo.start(self)

    def notify(self):
        self.runtime.bot_changed(self.bot_id)

    def status(self, reason):
        if reason != self.reason:
            self.reason = reason
            self.notify()

    def dispatch(self, boundary, target, view, *, decision=None):
        if self.stopped:
            return
        if self.demo and self.demo.netting and not self.demo.netting.accepts_decision(boundary):
            return
        if restriction(view, self.feed.instrument, self.demo):
            if self.demo and not self.demo.netting and not isinstance(target, OrderDecision):
                self.demo.recover_targets(boundary, [decision])
        else:
            if target is not None:
                self.adapter.dispatch(boundary, target)
            if self.demo:
                self.demo.decide(decision)
            self.notify()

    async def follow(self):
        consumed = self.run["started_ms"]
        while not self.stopped:
            try:
                if self.demo and self.feed.strategy.order_model is None and self.demo.rebuilding:
                    consumed, decisions = await self.feed.rebuild_target(consumed)
                    self.demo.rebuilding = False
                    self.demo.recover_targets(consumed, decisions)
                    self.status("Checking broker outcome" if self.demo.pending() else "")
                async for decision in self.feed.follow():
                    boundary = decision.boundary_ms
                    target = (
                        decision
                        if isinstance(decision, OrderDecision)
                        else decision.target_quantity
                    )
                    if boundary <= consumed:
                        continue
                    consumed = boundary
                    if not self.demo:
                        self.status(
                            "Recording orders"
                            if isinstance(decision, OrderDecision)
                            else "Recording targets"
                        )
                    if self.feed.waiting:
                        self.status(f"Waiting for completed candles from {self.feed.waiting}")
                    observe_hold = (
                        self.demo
                        and isinstance(decision, TargetDecision)
                        and (self.demo.schedule or decision.blocked_entry)
                    )
                    if self.stopped or (target is None and not observe_hold):
                        continue
                    await self.runtime.inbox.put(
                        Decision(partial(self.dispatch, boundary, target, decision=decision))
                    )
            except Exception:
                logger.warning("Missing candle continuity for Bot %s", self.bot_id, exc_info=True)
                if self.demo and self.feed.strategy.order_model is None:
                    self.demo.rebuilding = True
                    self.demo.interrupt()
                self.status("Waiting for candle history and a continuous feed")
                await asyncio.sleep(1 if self.demo else 3)


def describe_demo(bot):
    if supported(bot):
        bot[f"{bot['environment']}_orders"] = True
        if netted_verified(bot.get("account_id"), bot["instrument_id"]):
            bot["netted_verified"] = True
        if bot["configuration"].get("requires_native_take_profit_tiers"):
            bot["start_restriction"] = TIERS_UNAVAILABLE


@dataclass(eq=False)
class PendingStart:
    path: str
    stopped: set[int] = field(default_factory=set)


class Executions:
    def __init__(self, supervisor: Supervisor | None, account):
        self.supervisor = supervisor
        self.account = account
        self.active: dict[int, Execution] = {}
        self.stop_checks: dict[int, asyncio.Task] = {}
        self.local_runs: set[int] = set()
        self.pending_stops: dict[tuple[str, int], set[asyncio.Event]] = {}
        self.pending_starts: set[PendingStart] = set()

    def describe(self, rows):
        for bot in rows:
            describe_demo(bot)
            history = bot.get("history")
            if not history or history[0]["ended_ms"] is not None:
                continue
            execution = self.active.get(history[0]["execution_id"])
            if execution:
                if execution.demo and execution.runtime.current_view():
                    positions = execution.demo.positions()
                    bot["managed_positions"] = [r["id"] for r in positions]
                    bot["open_positions"] = [
                        {key: row[key] for key in ("id", "side", "quantity")} for row in positions
                    ]
                if execution.unplaced_exit:
                    bot["unplaced_exit"] = execution.unplaced_exit
                bot["targets"] = execution.adapter.targets
                bot["commands"] = execution.adapter.commands
                bot["reason"] = (
                    restriction(
                        execution.runtime.current_view(), bot["instrument_id"], execution.demo
                    )
                    or execution.reason
                )
            else:
                bot["reason"] = "Execution unavailable. Stop before restarting."
        return rows

    async def start(self, directory, url, bot_id, confirmation, environment, account_id):
        dispatch = confirmed_dispatch(confirmation, environment)
        rows = await directory.request("GET", url)
        bot = next((row for row in rows if row["id"] == bot_id), None)
        if not bot:
            raise HTTPException(404, "Bot not found")
        for previous in bot.get("history", []):
            if previous["request_id"] == confirmation["request_id"]:
                return previous
        config = bot["configuration"]
        strategy = await asyncio.to_thread(revision, config, dispatch)
        view = await self.account(environment, account_id)
        if (view["environment"], view["accountId"]) != (environment, account_id):
            raise HTTPException(403, "Trading Account unavailable")
        if reason := restriction(view, bot["instrument_id"]):
            raise HTTPException(403, reason)
        if not self.supervisor:
            raise HTTPException(503, "Account reconciliation unavailable")
        instruments = await directory.instruments(account_id)
        if {"id": bot["instrument_id"], "symbol": config["symbol"]} not in instruments:
            raise HTTPException(409, "Broker instrument unavailable")
        inputs = config.get("inputs", {})
        await validate_inputs(
            directory, view, instruments, inputs, required_inputs(strategy, config["symbol"])
        )
        market = await broker_market(directory, view, bot["instrument_id"], config["symbol"])
        path = f"{url}/{bot_id}"
        runtime = self.supervisor.runtimes[f"{environment}:{account_id}"]
        demo = await prepare_demo(
            dispatch,
            directory,
            bot,
            view,
            self.account,
            runtime.stopped_commands.opening_deals.setdefault(bot_id, {}),
        )
        feed = CandleFeed(directory, self.supervisor.broker, view, bot, market, strategy)
        # Replay opens that arrive while the database records Start.
        await feed.capture_tail()
        if reason := restriction(runtime.current_view(), bot["instrument_id"]):
            raise HTTPException(409, reason)
        run, stopped = await self.persist_start(directory, path, confirmation)
        identity = run["execution_id"]
        if run["ended_ms"] is None and identity not in self.active and not stopped:
            execution = Execution(path, bot_id, run, runtime, feed)
            runtime.executions.add(identity)
            self.local_runs.add(identity)
            execution.begin(demo)
            self.active[identity] = execution
            execution.task = asyncio.create_task(execution.follow())
            execution.notify()
        return run

    async def persist_start(self, directory, path, confirmation):
        # A Stop can commit before the Start response supplies the execution ID.
        start = PendingStart(path)
        self.pending_starts.add(start)
        try:
            run = await directory.request("POST", path + "/start", json=confirmation)
            identity = run["execution_id"]
            while pending := self.pending_stops.get((path, identity)):
                await next(iter(pending)).wait()
            return run, identity in start.stopped
        finally:
            self.pending_starts.remove(start)

    async def persist_stop(self, directory, path, confirmation):
        identity = confirmation["execution_id"]
        key = (path, identity)
        settled = asyncio.Event()
        pending = self.pending_stops.setdefault(key, set())
        pending.add(settled)
        rejected = False
        try:
            return await directory.request("POST", path + "/stop", json=confirmation)
        except HTTPException as error:
            rejected = error.status_code < 500
            raise
        finally:
            # Unknown outcomes suppress overlapping Starts until recovery.
            if not rejected:
                for start in self.pending_starts:
                    if start.path == path:
                        start.stopped.add(identity)
            pending.remove(settled)
            if not pending:
                del self.pending_stops[key]
            settled.set()

    async def stop(self, directory, path, confirmation):
        identity = confirmation["execution_id"]
        execution = self.active.get(identity)
        if execution and execution.url == path:
            execution.stopped = True
            execution.stop_pending = True
            if execution.demo:
                execution.demo.wake.set()
            if execution.task:
                execution.task.cancel()

        try:
            run = await self.persist_stop(directory, path, confirmation)
            run.setdefault("retain_entries", confirmation.get("retain_entries", False))
        except (HTTPException, asyncio.CancelledError) as error:
            if not execution or execution.url != path or not execution.stop_pending:
                raise
            if isinstance(error, HTTPException) and error.status_code < 500:
                raise
            self.watch_stop(directory, execution)
            if isinstance(error, asyncio.CancelledError):
                raise
            run = await self.read_stop(directory, execution)
            if not run:
                raise
        if execution and execution.url == path:
            self.finish_stop(execution, run)
        return run

    def watch_stop(self, directory, execution):
        identity = execution.run["execution_id"]
        if identity not in self.stop_checks:
            self.stop_checks[identity] = asyncio.create_task(self.follow_stop(directory, execution))

    async def read_stop(self, directory, execution):
        account_url = execution.url.rsplit("/", 1)[0]
        bots = await directory.request("GET", account_url)
        for bot in bots:
            if bot["id"] != execution.bot_id:
                continue
            for run in bot.get("history", []):
                if (
                    run["execution_id"] == execution.run["execution_id"]
                    and run["ended_ms"] is not None
                    and "retain_entries" in run
                ):
                    return run
        return None

    async def follow_stop(self, directory, execution):
        delay = 1
        try:
            while execution.stop_pending:
                await asyncio.sleep(delay)
                if not execution.stop_pending:
                    return
                delay = min(delay * 2, 60)
                try:
                    run = await self.read_stop(directory, execution)
                except HTTPException:
                    continue
                if run:
                    self.finish_stop(execution, run)
        finally:
            self.stop_checks.pop(execution.run["execution_id"], None)

    def finish_stop(self, execution, run):
        if not execution.stop_pending:
            return
        execution.retain_entries = run["retain_entries"]
        execution.stop_pending = False
        self.active.pop(run["execution_id"], None)
        execution.runtime.executions.discard(run["execution_id"])
        if execution.demo:
            execution.demo.wake.set()
        execution.notify()

    async def close(self, directory):
        await asyncio.gather(
            *(
                self.stop(
                    directory, execution.url, dict(execution_id=identity, reason="Service shutdown")
                )
                for identity, execution in list(self.active.items())
            ),
            return_exceptions=True,
        )
        checks = list(self.stop_checks.values())
        for check in checks:
            check.cancel()
        await asyncio.gather(*checks, return_exceptions=True)
