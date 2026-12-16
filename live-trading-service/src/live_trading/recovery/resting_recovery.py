"""Rejoin broker obligations without loading a strategy or opening a candle feed."""

from copy import deepcopy
from dataclasses import dataclass
from decimal import Decimal

from live_trading.accounts.workspace import Runtime
from live_trading.execution.resting_execution import Entry, RestingExecution


@dataclass
class StoppedRun:
    url: str
    bot_id: int
    run: dict
    runtime: Runtime
    stopped = True
    stop_pending = False

    @property
    def retain_entries(self):
        return self.run.get("retain_entries", False)

    def notify(self):
        self.runtime.bot_changed(self.bot_id)

    def status(self, reason):
        self.notify()


def restore_entry(trade):
    fields = ("order_id", "remaining", "status", "reason", "fills", "consumed", "executed_quantity")
    outcome = {k: trade[k] for k in fields if k in trade}
    return Entry(
        trade["entry"],
        trade["signal_ms"],
        trade["side"],
        trade["resting"],
        trade["quantity"],
        identity=trade["command_id"],
        executed=Decimal(trade.get("executed_quantity", "0")),
        oco_group=trade.get("oco_group"),
        outcome=outcome,
        saved=deepcopy(outcome),
    )


def resume_observation(directory, url, runtime, account_id, bot, run, snapshot):
    trades = [t for t in run["trades"] if "resting" in t]
    entries = [restore_entry(t) for t in trades if t["resting"]["action"] == "submit"]
    siblings = [t for t in run["trades"] if "resting" not in t and t.get("oco_group")]
    boundary = min(t["boundary_ms"] for t in [*trades, *siblings])

    async def readback(environment, account, refresh=False):
        await snapshot(environment, account, boundary)

    opening_deals = runtime.stopped_commands.opening_deals.setdefault(bot["id"], {})
    observer = RestingExecution(directory, bot, account_id, readback, opening_deals)
    observer.boundary = run["ended_ms"]
    observer.resting_entries = entries
    for sibling in siblings:
        observer.orders[sibling["command_id"]] = dict(sibling, instrument_id=observer.instrument)
        observer.seen.update(fill["deal_id"] for fill in sibling["fills"])
    observer.consumed.update(entry.signal for entry in entries if entry.outcome.get("consumed"))
    for trade in trades:
        if trade["resting"]["action"] == "cancel":
            observer.cancellations[trade["resting"]["target"]] = trade
    observer.start(StoppedRun(f"{url}/{bot['id']}", bot["id"], run, runtime))
    observer.account_changed()
