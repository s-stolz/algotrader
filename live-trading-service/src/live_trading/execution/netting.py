"""Reconcile the shared instrument against this execution's broker evidence."""

from decimal import Decimal

from live_trading.execution.entry_protection import protection_warning
from live_trading.recovery.command_recovery import correlated_order, unresolved

HANDOFF = "Manual management. Waiting for a flat instrument and settled orders."
WAITING = "Waiting for broker confirmation"
EXTERNAL_ORDER = "Waiting for external orders to clear"
LEVELS = (("stop", "stopLoss"), ("profit", "takeProfit"))


def volume(row):
    quantity = Decimal(row["quantity"])
    return quantity if row["side"] == "BUY" else -quantity


def levels(row):
    return {key: Decimal(row[name]) for key, name in LEVELS if row.get(name)}


class Netting:
    def __init__(self, instrument, view):
        self.instrument = instrument
        self.seen = {d["id"] for d in view["deals"]}
        self.exposure: dict[str, Decimal] = {}
        self.instructions: dict[str, dict] = {}
        self.unconfirmed: set[tuple[str, str]] = set()
        self.manual = False
        self.reason = ""
        self.last_fill = 0
        self.eligible_from_ms = 0
        self.relinquished: set[str] = set()

    def accepts_decision(self, boundary_ms):
        return not self.reason and boundary_ms >= self.eligible_from_ms

    def observe(self, book, commands, amendments, unsettled) -> tuple[str, bool]:
        view = book.view
        positions = [r for r in view["positions"] if r["instrumentId"] == self.instrument]
        orders = [r for r in view["orders"] if r["instrumentId"] == self.instrument]
        owned = {
            order: command for command in commands if (order := correlated_order(command, view))
        }
        closing = {c["close_id"]: c for c in commands if c.get("close_id") and unresolved(c)}
        self.observe_deals(view, owned, closing)
        waiting = self.check_positions(book, positions, amendments, closing)
        if self.manual:
            self.relinquished.update(command["command_id"] for command in commands)
            if positions or orders or waiting or unsettled:
                return HANDOFF, True
            self.manual = False
            # Settlement restores eligibility but still consumes pre-handoff decisions.
            return "", True
        if any(row["id"] not in owned for row in orders):
            return EXTERNAL_ORDER, False
        if waiting or self.unconfirmed:
            return WAITING, False
        return "", False

    def observe_deals(self, view, owned, closing):
        submitting = {k: c for k, c in closing.items() if c["status"] == "submitting"}
        for identity, order in self.unconfirmed.copy():
            if any(c["command_id"] == identity for c in submitting.values()):
                continue
            if owned.get(order, {}).get("command_id") != identity:
                self.manual = True
            self.unconfirmed.remove((identity, order))

        for deal in reversed(view["deals"]):
            if deal["id"] in self.seen or deal["instrumentId"] != self.instrument:
                continue
            self.seen.add(deal["id"])
            self.last_fill = max(self.last_fill, deal["time"] or 0)
            order = deal.get("orderId")
            command = owned.get(order)
            if not command and order and not deal.get("protectionExit"):
                # Count the change once, but withhold management until the response
                # confirms the broker order ID for this particular close.
                command = submitting.get(deal["positionId"])
                if command:
                    self.unconfirmed.add((command["command_id"], order))
            self.apply(deal, command)

    def check_positions(self, book, positions, amendments, closing):
        waiting = False
        for row in positions:
            key = row["id"]
            # A deal precedes its position update on the account stream.
            if ("positions", key) in book.updated and ("positions", key) not in book.observed:
                waiting = True
                continue
            if volume(row) != self.exposure.get(key) or not self.protected(row, amendments):
                self.manual = True

        for key in list(self.exposure):
            if any(row["id"] == key for row in positions):
                continue
            if self.exposure[key] and key in closing:
                waiting = True
                continue
            if ("positions", key) in book.terminal or book.snapshot_time > self.last_fill:
                if self.exposure.pop(key):
                    self.manual = True
                self.instructions.pop(key, None)
            else:
                waiting = True

        return waiting

    def apply(self, deal, command):
        key = deal["positionId"]
        prior = self.exposure.get(key, Decimal(0))
        change = volume(deal)
        instruction = self.instructions.get(key, {})
        if (
            command
            and command["side"] == deal["side"]
            and (not deal.get("clientOrderId") or deal["clientOrderId"] == command["command_id"])
        ):
            if command["command_id"] in self.relinquished:
                self.manual = True
            elif not command.get("close_id"):
                self.instructions[key] = command.get("resting", command)
            elif command["close_id"] != key:
                self.manual = True
        elif not (
            deal.get("protectionExit") == "1"
            and prior * change < 0
            and abs(change) <= abs(prior)
            and any(
                k in instruction for k in ("stop", "profit", "stop_distance", "target_distance")
            )
        ):
            self.manual = True
        self.exposure[key] = prior + change

    def protected(self, row, amendments):
        instruction = self.instructions.get(row["id"])
        if instruction is None:
            return False
        actual = levels(row)
        if "command_id" in instruction:
            requested = {
                k
                for k, field in (("stop", "stop_distance"), ("profit", "target_distance"))
                if field in instruction
            }
            return actual.keys() == requested and not protection_warning(row, instruction)
        expected = {key: Decimal(instruction[key]) for key, _ in LEVELS if key in instruction}
        if actual == expected:
            return True
        for amendment in amendments:
            if amendment.matches(row, self.instrument) and actual == expected | {
                key: Decimal(value) for key, value in amendment.fields.items()
            }:
                amendment.observed = True
                self.instructions[row["id"]] = dict(instruction, **amendment.fields)
                return True
        return False
