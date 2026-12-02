# Hold the execution slot until worker exit is verified

A quiet worker may still be running a long strategy, and its descendants can outlive the original process group. Releasing the single slot on a timeout could start a second Run alongside the first, so uncertain exit stops the queue until an operator verifies cleanup. See [worker recovery](../operations/backtest-worker-recovery.md#recover-a-held-or-faulted-slot).
