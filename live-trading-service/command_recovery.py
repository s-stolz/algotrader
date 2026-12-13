"""Reconcile market commands without authority to submit an order."""

import asyncio
import logging
from decimal import Decimal
from functools import partial

from domain.schedule import DAY_MS

logger = logging.getLogger(__name__)


def unresolved(command):
    return "pending_deal" in command or command["status"] not in (
        "filled",
        "partially filled",
        "rejected",
        "cancelled",
    )


def order_candidates(command, view):
    # A close has no durable client ID on cTrader. Its position alone cannot
    # distinguish our close from another trader's intervention.
    identity = command["command_id"]
    candidates = {
        row[key]
        for rows, key in (
            (view.get("orderHistory", []), "id"),
            (view.get("orders", []), "id"),
            (view["deals"], "orderId"),
        )
        for row in rows
        if row.get("clientOrderId") == identity and row.get(key)
    }
    if command.get("order_id"):
        candidates.add(command["order_id"])
    return candidates


def correlated_order(command, view):
    candidates = order_candidates(command, view)
    if len(candidates) != 1:
        return None
    return candidates.pop()


def disputed_command(command, view):
    disputes = view.get("disputedDeals", {})
    if not disputes:
        return False
    if any(fill["deal_id"] in disputes for fill in command.get("fills", [])):
        return True
    order = correlated_order(command, view)
    return any(
        (order and order == candidate) or client == command["command_id"]
        for versions in disputes.values()
        for candidate, client in versions
    )


def order_agrees(row, requested, total, latest_fill):
    if row.get("time", latest_fill) < latest_fill:
        return False
    if row.get("quantity") is None or row.get("executedQuantity") is None:
        return False
    if Decimal(row["executedQuantity"]) != total or Decimal(row["quantity"]) != requested - total:
        return False
    match row.get("status"):
        case "ORDER_STATUS_FILLED":
            return total == requested
        case "ORDER_STATUS_REJECTED":
            return total == 0
        case "ORDER_STATUS_ACCEPTED" | "ORDER_STATUS_CANCELLED" | "ORDER_STATUS_EXPIRED":
            return total < requested
        case _:
            return False


def position_agrees(command, instrument, positions, identity, total):
    rows = [row for row in positions if row["id"] == identity]
    if not rows:
        return True
    row = rows[0]
    closing = bool(command.get("close_id"))
    limit = (
        Decimal(command.get("position_quantity", command.get("quantity"))) - total
        if closing
        else total
    )
    return (
        len(rows) == 1
        and row["instrumentId"] == instrument
        and row["side"] in ("BUY", "SELL")
        and (row["side"] != command["side"]) == closing
        and 0 < Decimal(row["quantity"]) <= limit
    )


def agrees_with_fill(deal, fill):
    return (
        deal["orderId"] == fill["order_id"]
        and deal["positionId"] == fill["position_id"]
        and deal["time"] == fill["time"]
        and Decimal(deal["price"]) == Decimal(fill["price"])
        and Decimal(deal["quantity"]) == Decimal(fill["quantity"])
    )


def reconcile_fill_history(commands, view, awaiting):
    deals = {row["id"]: row for row in view["deals"]}
    for command in commands:
        for fill in command.get("fills", []):
            identity = fill["deal_id"]
            deal = deals.get(identity)
            if identity in view.get("disputedDeals", {}):
                awaiting.add(identity)
            elif not deal:
                continue
            elif (
                deal.get("side") != command["side"]
                or deal.get("instrumentId") != command["instrument_id"]
                or (deal.get("clientOrderId") and deal["clientOrderId"] != command["command_id"])
                or not deal.get("price")
                or not agrees_with_fill(deal, fill)
            ):
                awaiting.add(identity)
            else:
                awaiting.discard(identity)


def confirmed_volume(command, history, deals, was_active, instrument, view):
    saved = {fill["deal_id"]: fill for fill in command.get("fills", [])}
    if any(
        deal["id"] in saved and not agrees_with_fill(deal, saved[deal["id"]])
        for deal in view["deals"]
    ):
        return None
    confirmed = {**saved, **deals}
    total = sum((Decimal(row["quantity"]) for row in confirmed.values()), Decimal(0))
    requested = Decimal(command["quantity"])
    positions = {row["position_id"] for row in saved.values()}
    positions.update(
        row["positionId"] for row in [*history, *deals.values()] if row.get("positionId")
    )
    # Resting fills can open distinct hedged positions. Their management
    # checks run on the quantity of each position independently.
    if "resting" in command:
        positions.clear()
    if total > requested or len(positions) > 1:
        return None
    if positions and not position_agrees(
        command, instrument, view.get("positions", []), positions.pop(), total
    ):
        return None
    latest_fill = max([command["boundary_ms"], *(row["time"] for row in confirmed.values())])
    if any(not order_agrees(row, requested, total, latest_fill) for row in history):
        return None
    statuses = {row["status"] for row in history}
    terminal = bool(statuses) and "ORDER_STATUS_ACCEPTED" not in statuses
    if len(statuses) > 1 or (was_active and (terminal or total == requested)):
        return None
    return total, terminal


def complete_deal(command, deal):
    return (
        deal.get("positionId")
        and deal.get("price")
        and deal.get("time") is not None
        and deal["time"] >= command["boundary_ms"]
        and Decimal(deal["quantity"]) > 0
        and Decimal(deal["price"]) > 0
    )


def command_evidence(command, instrument, view):
    order = correlated_order(command, view)
    if not order or disputed_command(command, view):
        return None
    history = [row for row in view.get("orderHistory", []) if row["id"] == order]
    active = [row for row in view.get("orders", []) if row["id"] == order]
    deals = {row["id"]: row for row in reversed(view["deals"]) if row.get("orderId") == order}
    close = command.get("close_id")
    if not all(complete_deal(command, row) for row in deals.values()) or any(
        row.get("instrumentId") != instrument
        or row.get("side") != command["side"]
        or (row.get("clientOrderId") and row["clientOrderId"] != command["command_id"])
        or (close and row.get("positionId") != close)
        for row in [*history, *active, *deals.values()]
    ):
        return None
    was_active = bool(active) or (
        ("resting" not in command or history) and order in view.get("removedActiveOrders", ())
    )
    evidence = confirmed_volume(command, history, deals, was_active, instrument, view)
    if evidence is None:
        return None
    total, terminal = evidence
    if not unresolved(command) and (was_active or (history and not terminal)):
        return None
    return order, history, deals, total, terminal


def conflicts_with_outcome(command, view):
    if disputed_command(command, view):
        return True
    if unresolved(command) or not order_candidates(command, view):
        return False
    evidence = command_evidence(command, command["instrument_id"], view)
    if evidence is None:
        return True
    _, _, deals, _, _ = evidence
    return not deals.keys() <= {fill["deal_id"] for fill in command.get("fills", [])}


async def persist_deal(directory, path, command, seen, record_entry):
    deal = command["pending_deal"]
    fill = dict(
        deal_id=deal["id"],
        order_id=deal["orderId"],
        position_id=deal["positionId"],
        quantity=deal["quantity"],
        price=deal["price"],
        time=deal["time"],
    )
    result = await directory.request("PATCH", path, json=dict(fill=fill))
    command.update(status=result["status"], order_id=fill["order_id"])
    command.setdefault("fills", []).append(fill)
    seen.add(deal["id"])
    del command["pending_deal"]
    if not command.get("close_id") and record_entry:
        record_entry(command, deal)


async def reconcile_command(directory, url, instrument, command, view, seen, record_entry=None):
    path = url + "/" + command["command_id"]
    # A lost response may follow a commit. Retry that exact deal before
    # interpreting a newer snapshot, even if it no longer lists the deal.
    changed = "pending_deal" in command
    if changed:
        await persist_deal(directory, path, command, seen, record_entry)
    evidence = command_evidence(command, instrument, view)
    if evidence is None:
        return changed
    order, history, deals, total, terminal = evidence
    if not unresolved(command) and not (terminal and total > 0):
        return changed
    if not deals and history and not command.get("order_id"):
        await directory.request("PATCH", path, json=dict(order_id=order))
        command["order_id"] = order
    if terminal and total == 0:
        result = await directory.request(
            "PATCH",
            path,
            json=dict(status="rejected", order_id=order, reason="Order ended without a fill"),
        )
        command.update(status=result["status"])
        return True
    for deal in deals.values():
        if deal["id"] in seen:
            continue
        command["pending_deal"] = deal.copy()
        await persist_deal(directory, path, command, seen, record_entry)
        changed = True
    if terminal and command["status"] == "partial" and deals.keys() <= seen:
        result = await directory.request(
            "PATCH", path, json=dict(order_id=order, executed_quantity=format(total, "f"))
        )
        command.update(status=result["status"])
        return True
    return changed


def correctable(command):
    return command["status"] in ("rejected", "partially filled") and bool(command.get("order_id"))


class ReadbackTimer:
    """Keep the original deadline while unrelated events wake a command writer."""

    def __init__(self):
        self.deadline = None

    async def due(self, changed: asyncio.Event, needed: bool) -> bool:
        loop = asyncio.get_running_loop()
        if not needed:
            self.deadline = None
        elif self.deadline is None:
            self.deadline = loop.time() + 10
        try:
            async with asyncio.timeout_at(self.deadline):
                await changed.wait()
        except TimeoutError:
            pass
        changed.clear()
        if self.deadline is None or loop.time() < self.deadline:
            return False
        self.deadline = None
        return True


class StoppedCommands:
    """Observe late fills without keeping the strategy or its dispatch authority alive."""

    def __init__(self, runtime):
        self.runtime = runtime
        self.commands = {}
        self.opening_deals: dict[str, dict[int, set[str]]] = {}
        self.changed = asyncio.Event()
        self.task: asyncio.Task | None = None

    def count_entry(self, bot_id, command, deal):
        by_day = self.opening_deals.setdefault(bot_id, {})
        by_day.setdefault(deal["time"] // DAY_MS, set()).add(deal["id"])

    def observe(self, directory, url, bot_id, instrument, command):
        if not correctable(command):
            return
        command["instrument_id"] = instrument
        self.commands[command["command_id"]] = (directory, url, bot_id, command)
        if not self.task or self.task.done():
            self.runtime.listeners.add(self.changed.set)
            self.task = asyncio.create_task(self.follow())
        self.changed.set()

    async def follow(self):
        timer = ReadbackTimer()
        retry = False
        try:
            while self.commands:
                if await timer.due(self.changed, retry):
                    self.runtime.recover(refresh=True)
                view = self.runtime.current_view()
                if not view:
                    self.runtime.recover()
                    continue
                retry = False
                for directory, url, bot_id, command in list(self.commands.values()):
                    try:
                        seen = {fill["deal_id"] for fill in command.get("fills", [])}
                        if await reconcile_command(
                            directory,
                            url,
                            command["instrument_id"],
                            command,
                            view,
                            seen,
                            partial(self.count_entry, bot_id),
                        ):
                            self.runtime.bot_changed(bot_id)
                        if command["status"] == "filled":
                            del self.commands[command["command_id"]]
                        elif unresolved(command) or conflicts_with_outcome(command, view):
                            retry = True
                    except Exception:
                        logger.warning("Cannot save late Bot fills", exc_info=True)
                        retry = True
        finally:
            self.runtime.listeners.discard(self.changed.set)


async def recover_account(
    directory, supervisor, snapshot, environment, account_id, local_runs, observe_resting
):
    route = f"{environment}:{account_id}"
    url = f"{directory.database_url}/bots/{environment}/{account_id}"
    delay = 1
    pending = None
    resting = {}
    while True:
        try:
            if pending is None:
                bots = await directory.request("GET", url)
                # A delayed startup read may include executions already handled by this process.
                resting = {
                    run["execution_id"]: (bot, run)
                    for bot in bots
                    for run in bot.get("history", [])
                    if run["ended_ms"] is not None
                    and run["execution_id"] not in local_runs
                    and any(
                        t.get("resting", {}).get("action") == "submit"
                        for t in run.get("trades", [])
                    )
                }
                pending = {
                    trade["command_id"]: (bot["id"], bot["instrument_id"], trade)
                    for bot in bots
                    for run in bot.get("history", [])
                    if run["ended_ms"] is not None and run["execution_id"] not in local_runs
                    for trade in run.get("trades", [])
                    if "resting" not in trade
                    and not (trade.get("oco_group") and run["execution_id"] in resting)
                    and (unresolved(trade) or correctable(trade))
                }
            if not pending and not resting:
                return
            boundaries = [trade["boundary_ms"] for _, _, trade in pending.values()]
            boundaries.extend(
                t["boundary_ms"] for _, run in resting.values() for t in run["trades"]
            )
            boundary = min(boundaries)
            view = await snapshot(environment, account_id, boundary, restore_cancels=bool(resting))
            runtime = supervisor.runtimes[route]
            for identity, (bot, run) in list(resting.items()):
                observe_resting(
                    directory,
                    url,
                    runtime,
                    account_id,
                    dict(bot, environment=environment),
                    run,
                    snapshot,
                )
                del resting[identity]
            for identity, (bot_id, instrument, command) in list(pending.items()):
                path = f"{url}/{bot_id}/commands"
                seen = {fill["deal_id"] for fill in command["fills"]}
                if await reconcile_command(
                    directory,
                    path,
                    instrument,
                    command,
                    view,
                    seen,
                    partial(runtime.stopped_commands.count_entry, bot_id),
                ):
                    runtime.bot_changed(bot_id)
                if not unresolved(command):
                    runtime.stopped_commands.observe(directory, path, bot_id, instrument, command)
                    del pending[identity]
            if not pending:
                return
        except Exception:
            logger.warning("Cannot reconcile interrupted commands for %s", route, exc_info=True)
        await asyncio.sleep(delay)
        delay = min(delay * 2, 60)
