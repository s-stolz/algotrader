"""Translate completed strategy signals into hedged demo market orders."""

import asyncio
import logging
import time
from decimal import Decimal
from uuid import uuid4

from entry_protection import entry_distances, protection_warning
from fastapi import HTTPException

logger = logging.getLogger(__name__)


def supported(bot):
    config = bot["configuration"]
    settings = config["execution"]
    size = settings.get("sizing", {})
    return (
        bot.get("environment") == "demo"
        and config["symbol"] == "BTCUSD"
        and config["timeframe"] == "M5"
        and (config["strategy_id"], config["strategy_version"])
        in (("sma_crossover", 2), ("rsi_momentum", 1))
        and size.get("mode") == "units"
        and Decimal(size["leverage"]) == 1
        and all(
            settings[k]["mode"] in ("strategy", "none", "distance", "ticks")
            for k in ("stop_loss", "take_profit")
        )
        and not any(
            settings.get(k)
            for k in ("daily_schedule", "max_entries_per_day", "max_position_quantity")
        )
    )


async def prepare_demo(enabled, directory, bot, view, account):
    if not enabled:
        return None
    if view["mode"] != "HEDGED" or not supported(dict(bot, environment=view["environment"])):
        raise HTTPException(409, "Choose a supported hedged demo setup")
    demo = DemoExecution(directory, bot, view["accountId"], account)
    await demo.verify()
    return demo


class DemoExecution:
    def __init__(self, directory, bot, account_id, recover):
        self.recover = recover
        self.directory = directory
        self.account = account_id
        self.instrument = bot["instrument_id"]
        self.quantity = format(Decimal(bot["configuration"]["execution"]["sizing"]["value"]), "f")
        self.settings = bot["configuration"]["execution"]
        self.protection = None
        self.entries = {}
        self.awaiting_positions = {}
        self.orders = {}
        self.owned = set()
        self.seen = set()
        self.wake = asyncio.Event()
        self.signal = None
        self.task = None

    def command(self, boundary, side, row=None):
        return dict(
            account_id=self.account,
            instrument_id=self.instrument,
            command_id=str(uuid4()),
            boundary_ms=boundary,
            side=side,
            quantity=row["quantity"] if row else self.quantity,
            close_id=row["id"] if row else None,
        )

    async def broker(self, command, check=False):
        return await self.directory.request(
            "POST",
            self.directory.broker_url + "/accounts/demo-orders",
            params={"check": "true"} if check else {},
            headers={"X-Account-Id": self.account},
            json=command,
        )

    async def verify(self):
        self.market = await self.broker(
            self.command(time.time_ns() // 1_000_000, "BUY"), check=True
        )

    def start(self, execution):
        self.execution = execution
        self.runtime = execution.runtime
        self.url = execution.url + "/commands"
        self.runtime.listeners.add(self.account_changed)
        self.task = asyncio.create_task(self.run())

    def account_changed(self):
        if self.owned.intersection(self.runtime.manual_closes):
            self.signal = None
        self.wake.set()

    def decide(self, boundary, target, decision=None):
        if self.awaiting_positions:
            return
        if self.owned.intersection(self.runtime.manual_closes):
            return
        if self.pending() or self.signal:
            self.execution.status("Waiting for broker confirmation")
            return
        if decision:
            from domain.enums import StrategySignal

            rows = self.positions()
            exposure = (1 if rows[0]["side"] == "BUY" else -1) if rows else 0
            if not StrategySignal.applies(decision.signal, exposure):
                return
            self.protection = decision.protection
        self.signal = (boundary, "BUY" if target > 0 else "SELL" if target < 0 else None)
        self.wake.set()

    def pending(self):
        return any(order["status"] not in ("filled", "rejected") for order in self.orders.values())

    def positions(self):
        view = self.runtime.current_view()
        return [r for r in view["positions"] if r["id"] in self.owned] if view else []

    def eligible(self):
        view = self.runtime.current_view()
        return (
            not self.execution.stopped
            and view
            and view["permission"] == "Trading"
            and view["mode"] == "HEDGED"
            and not self.owned.intersection(self.runtime.manual_closes)
        )

    async def run(self):
        try:
            while not self.execution.stopped or self.pending():
                await self.wake.wait()
                self.wake.clear()
                try:
                    if not self.runtime.current_view():
                        await self.recover("demo", self.account)
                    await self.reconcile()
                    if self.signal and self.eligible() and not self.pending():
                        await self.advance(*self.signal)
                except Exception:
                    logger.warning("Checking Bot command outcome", exc_info=True)
                    self.execution.status("Checking broker outcome")
                    await asyncio.sleep(2)
                    self.wake.set()
        finally:
            self.runtime.listeners.discard(self.account_changed)

    async def advance(self, boundary, side):
        positions = self.positions()
        if any(
            order["close_id"] == row["id"] and order["status"] == "filled"
            for row in positions
            for order in self.orders.values()
        ):
            return
        if positions and positions[0]["side"] == side:
            self.signal = None
            return
        row = positions[0] if positions else None
        if not row and not side:
            self.signal = None
            return
        if not row:
            self.signal = None
        command = self.command(
            boundary, side or ("BUY" if row and row["side"] == "SELL" else "SELL"), row
        )
        if not row:
            try:
                command.update(entry_distances(self.settings, self.protection, self.market))
            except ArithmeticError:
                self.execution.status("Protection outside broker precision")
                return
            except ValueError as exc:
                self.execution.status(str(exc))
                return
        self.execution.status("Checking broker outcome")
        try:
            await self.submit(command, row)
        except Exception:
            self.signal = None
            raise

    async def submit(self, command, row):
        identity = command["command_id"]
        intent = {k: v for k, v in command.items() if k not in ("account_id", "instrument_id")}
        intent["execution_id"] = self.execution.run["execution_id"]
        generation = self.runtime.generation
        await self.directory.request("POST", self.url, json=intent)
        order = self.orders[identity] = dict(command, status="pending")
        if (
            not self.eligible()
            or generation != self.runtime.generation
            or (row and row not in self.positions())
        ):
            result = dict(status="rejected", reason="Account or management changed")
        else:
            try:
                result = await self.broker(command)
            except HTTPException as exc:
                result = dict(
                    status="rejected" if exc.status_code == 409 else "unknown",
                    reason=str(exc.detail),
                )
        order.update(result)
        if result["status"] == "rejected":
            self.signal = None
            self.execution.status(result.get("reason", "Broker rejected order"))
        await self.directory.request("PATCH", self.url + "/" + identity, json=result)
        self.execution.notify()
        self.wake.set()

    def match(self, deal):
        if (
            deal["instrumentId"] != self.instrument
            or not deal.get("orderId")
            or not deal.get("positionId")
            or not deal.get("price")
        ):
            return None
        for command in self.orders.values():
            if command["side"] != deal["side"]:
                continue
            if command.get("order_id") == deal["orderId"] or (
                not command.get("order_id") and deal.get("clientOrderId") == command["command_id"]
            ):
                return command
        return None

    async def reconcile(self):
        view = self.runtime.current_view()
        for deal in reversed(view["deals"]):
            if deal["id"] in self.seen:
                continue
            command = self.match(deal)
            if not command:
                continue
            fill = dict(
                deal_id=deal["id"],
                order_id=deal["orderId"],
                position_id=deal["positionId"],
                quantity=deal["quantity"],
                price=deal["price"],
                time=deal["time"],
            )
            result = await self.directory.request(
                "PATCH", self.url + "/" + command["command_id"], json=dict(fill=fill)
            )
            self.seen.add(deal["id"])
            command.update(status=result["status"], order_id=deal["orderId"])
            if not command["close_id"]:
                self.owned.add(deal["positionId"])
                self.entries[deal["positionId"]] = command
                if "stop_distance" in command or "target_distance" in command:
                    self.awaiting_positions[deal["positionId"]] = deal["time"]
            self.execution.notify()
        self.check_readback()

    def check_readback(self):
        rows = self.positions()
        for row in rows:
            self.awaiting_positions.pop(row["id"], None)
        for identity, filled_at in list(self.awaiting_positions.items()):
            if ("positions", identity) in self.runtime.evidence.terminal or (
                self.runtime.book and self.runtime.book.snapshot_time > filled_at
            ):
                del self.awaiting_positions[identity]
        if self.awaiting_positions:
            self.execution.status("Protection unconfirmed. Waiting for broker position")
            return
        for row in rows:
            if warning := protection_warning(row, self.entries[row["id"]]):
                self.execution.status(warning)
                return
        if not self.pending() and not self.signal and self.orders:
            if list(self.orders.values())[-1]["status"] == "filled":
                self.execution.status("")
