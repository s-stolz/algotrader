# Order-based backtests

Order-mode runs use `execution.execution_mode="orders"` and require a
`candle_quote` of `bid`, `ask`, or `mid`.

## Two clocks

`request.timeframe` remains the strategy timeframe. Its completed candles produce
commands; fills and equity use M1 candles. Market-data runs load both resolutions
(reusing M1 for an M1 strategy). Caller-provided runs pass `execution_bars` for
higher-timeframe strategies. They must actually contain M1 data; timestamp spacing
alone cannot establish a candle's aggregation interval. No coarse fallback occurs.

Commands carry the **close boundary**, not the strategy candle's opening timestamp.
A decision at 10:10 first affects the minute opening at 10:10. Execution of the
preceding minute happens before that decision. Monthly closes use calendar months.
Earlier warmup candles supply indicators. Unfinished strategy candles do not
produce commands. Array builders must use causal calculations, just as existing
vectorized strategies must; sequential builders only receive the previous and
current completed feature snapshots.

`OrderStrategyModel.build_commands(features, close_timestamps)` produces an array
of commands. `evaluate_close(close_timestamp, previous, current)` implements the
same decisions sequentially. The vector runtime merges commands into one minute
scan and uses cumulative portfolio arrays. The event runtime owns independent
matching and sequential cash/position updates. Both have bounded path evaluations
per minute and matching work proportional to the active orders and touched levels;
there is no scan of every historical order for every minute.

## Order lifecycle

- `submit`: provide a new run-unique ID and a `LimitOrder` or `StopMarketOrder`.
- `update`: provide a complete replacement with the same active ID. Submission
  priority is retained. Missing/filled/cancelled/expired IDs produce an
  `inactive_noop` diagnostic; updates never recreate orders.
- `cancel`: remove the referenced active order; inactive IDs are recorded no-ops.
- `protect`: replace the net position's protection using `OrderProtection`.
  A flat position produces an inactive no-op.

Orders persist until filled, cancelled, or expired. Optional expiry is exclusive
and minute-aligned. At 10:30 an order expiring at 10:30 cannot fill or be updated
back into existence. Run end expires remaining orders; open positions retain the
existing mark-to-market treatment. Commands without a remaining execution minute
are recorded as `run_end_unexecuted`.

Orders specify trade quantities, not desired positions. Buys and sells adjust one
net position. `reduce_only` caps an exit to the remaining opposing exposure and
never reverses it. All other fills execute their whole quantity or none; liquidity,
queue position, and partial order fills are not modeled. `oco_group` cancels
siblings on a fill, including a reduce-only capped fill.

`max_position_quantity`, allowed directions, daily entry limits, and entry windows
are checked against actual exposure at execution. Violations cancel the whole
order and record `constraint_cancelled`. Target-array sizing/risk transforms are
rejected for order strategies; order builders own quantities, and execution
configuration owns exposure limits. Scheduled exits close remaining exposure at
the first valid minute open at or after the deadline and cancel pending entries.

## Protection

`OrderProtection` supports one fixed stop and multiple `TakeProfitTier` prices.
Each tier specifies either an absolute quantity or a fraction. A `protect` command
resolves fractions against current exposure once, at submission. An entry's attached
protection resolves fractions against that entry order's submitted quantity, which
is already fixed; it becomes active on the fill. Attaching new protection explicitly
replaces existing position protection. Entries without attached protection retain
the existing levels and tier quantities.

Fixed strategy levels keep their prices when the position grows. Percentage
stops and targets from either Setup or the strategy follow the quantity-weighted
average of actual entry fills. Each covers the full remaining position. For
example, buying one unit at 100 and two at 103 gives an average entry of 102
and a 10% stop at 91.80. A percentage target uses a single tier. A partial take
profit consumes its tier, retains other tiers, and keeps the stop over the entire
remainder. Going flat cancels protection. A stop-out also cancels pending entries.
Position protection is separate from entry OCO groups.

## Prices and ambiguous minutes

`spread` is a fixed price-unit difference between ask and bid, not bps or pips.
For bid candles ask is candle price plus spread; for ask candles bid is candle
price minus spread; for mid candles the offsets are half the spread. The quote
convention is an explicit run assumption because the storage contract does not
identify it. Buy limits match ask; sells match bid. Touches qualify, favorable
opening gaps improve price, and adverse `slippage_bps` is bounded by a limit price.
A buy stop-market entry triggers when the stored candle price reaches or exceeds
its level. A sell triggers when the candle price reaches or falls below its level.
Buys fill at the executable ask and sells at the bid, including spread and adverse
slippage. A gap through the trigger uses the opening price.
Market-like stop/scheduled exits can slip beyond their trigger. Commission is charged per fill, either in basis points on notional or as half the round-turn rate times quantity in lots.

`intrabar_execution_policy` is `conservative`, `optimistic`, or `error`. The legacy
`intrabar_exit_policy` remains accepted and maps to the corresponding behavior;
conflicting explicit choices are rejected. Each minute evaluates O-H-L-C and
O-L-H-C paths. Conservative/optimistic chooses lower/higher closing equity for
that minute, with O-H-L-C as a deterministic tie-break. Error rejects different
execution outcomes. All prices are evaluated causally along each path, so a target
reached before entry cannot close that entry. At an identical price protection
executes before entries, and independent entries use submission order.

This is a documented OHLC path model, not the worst/best possible tick history.
Prices can oscillate more often than either path. Diagnostics record ambiguous
minutes. Fills identify the minute, not a fabricated intraminute timestamp.

Missing minutes produce `execution_gap` diagnostics. `skip` retains pending orders,
`expire` cancels orders exposed to the gap, and `error` rejects the run. Without a
market-session calendar, closed-market intervals and missing observations cannot
be distinguished reliably; both are reported rather than silently guessed.

## Saved results and scope

`diagnostics.order_events` preserves submissions, updates, cancellations, fills,
expiry, constraint failures, ambiguity, and gaps. Ordered Fills and partial Closed
Trades use existing persistence. Equity Replay fingerprints and fetches M1 closes
for order mode while the immutable request retains the strategy timeframe.

Minute-level strategy decisions inside unfinished higher-timeframe candles,
ticks, liquidity simulation, and hedged positions remain outside this version.

The Workspace Execution section supports order mode, candle quote, spread in
price units, an optional maximum position quantity, and intrabar execution policy.
The selected strategy determines execution mode automatically. Saved runs retain these
settings when copied into a new draft.

## Sized order execution

New Runs apply the [shared sizing and margin contract](../docs/contracts/backtests.md#sizing-and-costs)
to exposure-increasing orders at submission. Partial reductions keep their requested
quantity. A replacement releases the previous reservation before sizing the new
order; cancelling or expiring an order releases its reservation. An OCO group
reserves the largest margin required by any single sibling. Shared protection
is authoritative on its selected side even if a strategy submits a protection
update. Strategy-owned initial stops are resolved at submission for sizing.
Depletion participates in both candidate OHLC paths and their closing-equity score.

## Native take-profit tiers on demo Bots

If a builder requires quantity-specific targets, set
`metadata={"requires_native_take_profit_tiers": True}` on its
`StrategyDefinition`. Review and the saved Bot explain why demo orders cannot
start. Start checks the resolved revision again. With strategy-provided targets,
a decision that introduces such tiers dynamically is withheld before any of its
commands are sent. A single target with `fraction=1` uses the ordinary full-position
take-profit field. Recording and backtests can still inspect tier instructions.

### Installed binding

With `ctrader-open-api` 0.9.2, `ProtoOANewOrderReq` and `ProtoOAAmendOrderReq`
have one absolute or relative take-profit. Their volume belongs to the entry.
`ProtoOAAmendPositionSLTPReq` has one absolute take-profit. The order and position
rows in `ProtoOAReconcileRes` lack a list of active target prices and quantities.
Deal history reports executed volume and price but cannot prove remaining targets.
The [binding test](../broker-service/tests/infrastructure/test_demo_orders.py)
checks the scalar fields. Keep native tiers disabled pending a decision on
binding support and successful demo qualification. Splitting orders or managing
targets in the application would change the protection guarantee.

### Replay and outstanding broker checks

The [independent tier builder](../live-trading-service/tests/live_trading/execution/test_executions.py)
uses a 101.75 buy limit and a 99.75 stop. With 0.05 units on simulated hedged
BTCUSD M5, 0.01 at 103.25 and 50% at 104.50 leave 0.015 untargeted. The second
exit needs 0.025 units. Rounding to 0.02 or 0.03 changes the requested exit on a
0.01 step. The demo adapter withholds the decision. In a separate backtest replay
the first exit left 0.04, the second left 0.015 and the stop remained at 99.75
through target replacement and clearing.

No broker behavior was observed. Before enabling support, record the build,
account mode, actual tick and volume constraints and UTC sequence on BTCUSD M5.
Compare the requested and reconciled stops, prices and quantities after entry,
partial and late fills, amendment rejection, replacement, clearing and reconnect.
Check each deal against its intended exit and the untargeted remainder. Report
any protection gap or quantity change for a user decision.
