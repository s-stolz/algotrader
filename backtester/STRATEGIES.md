# Registering a backtest strategy

In a source checkout, put public strategy builders under `../libs/strategy_engine/src/strategies/examples/` and local-only
builders under `src/strategies/custom/`, one builder per Python file. Decorate it
with `register_strategy(strategy_id, strategy_version)` from
`strategies.registry`. The identifier stays stable;
increase the positive integer version whenever the public parameters **or
executable behavior** change. The live catalog publishes only the current
version.

Annotate every public builder parameter with `bool`, `int`, `float`, `str`, or
`T | None`. Signature order is catalog and parameter order. A parameter with
no default is required; a default is materialized into each accepted immutable
request. Use `Annotated[T, ParameterInfo(...)]` for numeric bounds, restricted choices,
display names, and descriptions. The Parameters tab shows descriptions in help
popovers beside the field labels. For a local clock time stored as an `HH:mm`
string, set `input_format="time"` to show a time picker.
Boolean choices are implicit. Keep internal constants in the builder body, not in its
signature. There is no second registry manifest to update.

Order builders declare `execution_mode="orders"` on `register_strategy`; the
Workspace uses this catalog metadata to configure execution automatically.
Target builders keep the default `targets`.

An optional decorator `validator` receives the fully resolved parameter mapping.
It must be pure and deterministic: no Candles, clock, network, database, or
mutable external state. For an expected invalid relationship, call
`reject_combination("field_one", "field_two", message="Safe explanation")`.
Other exceptions are configuration errors and do not become ordinary validation
issues. Keep any independent bounds in `ParameterInfo` so they can be shown
before submission.

## Release installations

Each private builder uses dependencies already in the backtester image. Give a
copied strategy a distinct ID in both the decorator and the returned definition.
The installer assigns private versions on reload. For folder locations and
activation, see [private strategies](../release/docs/operations.md#private-strategies).

## Developing in a checkout

Compose mounts local builders into both the API and worker. Put private builders
in `src/strategies/custom/` and their tests or exports in `private/`. Both stay
outside version control and image builds. API clients can see local strategy
names and parameters, and accepted Runs persist in the database.
Restart the API and worker together
between Runs so both discover the same builders. For private tests, run this
from `backtester/`:

```sh
PYTHONPATH=src .venv/bin/python -m unittest discover -s private/tests
```

## Signals and execution

A target strategy evaluates a completed candle and can fill at the next
executable open. Warmup can supply inputs before the requested period. It
creates no trades. A final signal expires if there is no further in-range open.
Keep vectorized and sequential signals causal and check that both engines agree
on fills, including exits and reversals.

Declare indicator inputs with `IndicatorFeatureRequirement`. Additional input
Markets feed calculations while each Run trades one Market. A caller supplying
bars directly must pass additional sources in `feature_bars`. Missing inputs
can suppress entries while existing positions still require management.
Successful Runs retain the resolved indicator settings for the chart.

A daily schedule applies at the fill's UTC open. A position keeps its entry
day's exit deadline across gaps. The daily entry limit counts actual
exposure-increasing fills and always permits reductions and exits.

Use [SMA crossover](../libs/strategy_engine/src/strategies/examples/sma_crossover.py) for basic position
rules, [MACD/EMA](../libs/strategy_engine/src/strategies/examples/macd_ema.py) for independent long and
short rules, and [opening range breakout](../libs/strategy_engine/src/strategies/examples/opening_range_breakout.py)
for persistent stop-market orders. The [order guide](ORDERS.md) explains how M1 fills relate
to strategy candle closes.

## Setup-owned sizing and protective settings

Declare strategy-provided sources independently on the registration decorator, e.g.
`provides=("stop_loss",)` for a stop-only strategy or `provides=()` for a pure
signal strategy. Registrations without this declaration retain all three choices
for compatibility. A source can be supplied without any dedicated parameter.

Use `ParameterInfo(purpose="stop_loss")`, `"take_profit"`, or `"sizing"` only
for inputs exclusive to that source. Give each such argument a valid default, e.g.
`multiplier: Annotated[float, ParameterInfo(purpose="stop_loss")] = 3.0`.
Under a Setup override the field is disabled, the form omits its input, and the
builder receives its declared default. Leave shared inputs untagged. See [sizing and margin](../docs/contracts/backtests.md#sizing-and-costs)
for submission-time sizing, pending-order reservations, and account depletion.

Quantities are instrument units rather than lots. `contract_multiplier` supplies
the value per quantity unit; do not apply leverage to a strategy's requested size.
The engine rounds quantities and enforces margin for strategy-provided sizing too.

[RSI momentum](../libs/strategy_engine/src/strategies/examples/rsi_momentum.py) captures ATR at signal
time and resolves protective distances against the actual fill. For example, a
long filled at 102 with a three-point stop distance has a stop at 99.
