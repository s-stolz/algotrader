# Indicator engine

The backtester and indicator API share numerical implementations. Batch inputs
have axes `(time, asset, field)`. Results have axes `(time, asset, output, param)`,
including singleton axes. Missing input propagates through the calculation.

## Batch and streaming calculations

```python
import numpy as np
import pandas as pd
from indicator_engine import ParamGrid, get_update_engine, run

prices = [100.0, 102.0, 104.0]
bars = pd.DataFrame({"close": prices}, index=pd.date_range("2026-01-01", periods=3, freq="min", tz="UTC"))
batch = run("sma", bars, params={"window": 2, "source": "close"})

stream = get_update_engine()
stream.register_indicator(
    indicator_id="sma", timeframe="M1", assets=["EURUSD"], fields=["close"],
    param_grid=ParamGrid({"window": [2], "source": ["close"]}),
)
for timestamp, close in zip(bars.index, prices):
    updates = stream.on_bar("M1", timestamp.value // 1_000_000, np.array([[close]]))
latest = updates["sma"].latest_value()
```

For multi-asset inputs, the stream waits for the required assets at a timestamp.
A daily indicator can also need session history and a predecessor per source.
Declare those requirements in its specification so historical and live adapters
can seed the same calculation.

## Adding an indicator

1. Implement the numerical calculation and its `IndicatorSpec` under
   [indicators](indicator_engine/indicators). The spec declares input history,
   parameters, and outputs.
2. Declare an `IndicatorRegistration` beside it and add it to the
   [built-in catalog](indicator_engine/builtin_catalog.py). Choose an unused
   stable public ID. Saved charts depend on existing identities. Presentation
   keys must match spec outputs.
3. Exercise batch values, warmup, and, for streaming support, same-candle
   revisions. Enable live chart use once the service can supply the required
   inputs and history. Incremental numerical support alone is insufficient.
   See the [ATR implementation](indicator_engine/indicators/atr.py) and
   [tests](tests/indicators/test_atr.py) for a working example.
