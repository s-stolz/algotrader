from contextlib import contextmanager

from data.reuse.shared import RunCache, active_cache
from tests.app.test_backtest_child import _request


@contextmanager
def run_cache(owner, ordinal, future):
    allocation = owner.begin("experiment", ordinal, future)
    assert allocation is not None
    allocation.start()
    cache = RunCache(allocation.lease, _request())
    token = active_cache.set(cache)
    try:
        yield cache
    finally:
        active_cache.reset(token)
        allocation.disconnect()
        allocation.finish(tuple(cache.completed))
        cache.close()
