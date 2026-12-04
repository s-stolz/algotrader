"""Worker ownership of per-Backtest shared memory across supervised Runs."""

from __future__ import annotations

import os
from multiprocessing import Pipe
from multiprocessing.shared_memory import SharedMemory
from threading import Event, Thread
from typing import Callable

from data.reuse.shared import CacheLease, Entry


class WorkerInputCache:
    def __init__(self) -> None:
        self.budget = max(0, int(os.getenv("BACKTESTER_CACHE_MIB", "512"))) * 1024**2
        self._entries: dict[str, dict[Entry, int]] = {}
        self._segments: dict[str, SharedMemory] = {}

    def begin(self, backtest: str, ordinal: int, future: dict[str, int]) -> RunAllocation | None:
        self.expire(backtest, ordinal)
        entries = self._entries.get(backtest, {})
        if not entries and not future:
            return None
        return RunAllocation(self, backtest, ordinal, entries, future)

    def expire(self, backtest: str, before: int) -> None:
        entries = self._entries.get(backtest, {})
        for entry, last in list(entries.items()):
            if last < before:
                self.release(entry.name)
                del entries[entry]
        if not entries:
            self._entries.pop(backtest, None)

    def reconcile(self, heads: dict[str, int], pending: Callable[[str], int | None]) -> None:
        for backtest in list(self._entries):
            ordinal = heads.get(backtest)
            if ordinal is None:
                # A paused Backtest has no queue turn, but still has future consumers.
                ordinal = pending(backtest)
            if ordinal is None:
                for entry in self._entries.pop(backtest):
                    self.release(entry.name)
            else:
                self.expire(backtest, ordinal)

    def close(self) -> None:
        for name in list(self._segments):
            self.release(name)
        self._entries.clear()

    def reserve(self, size: int) -> str:
        if size > self.budget - sum(s.size for s in self._segments.values()):
            return ""
        segment = None
        try:
            segment = SharedMemory(create=True, size=size)
            # ftruncate alone succeeds on a full tmpfs and the later write raises SIGBUS.
            reserve_space = getattr(os, "posix_fallocate", None)
            if reserve_space is not None:
                fd = os.open("/dev/shm/" + segment.name, os.O_RDWR)
                try:
                    reserve_space(fd, 0, size)
                finally:
                    os.close(fd)
        except (OSError, OverflowError):
            if segment is not None:
                segment.unlink()
                segment.close()
            return ""
        self._segments[segment.name] = segment
        return segment.name

    def publish(self, backtest: str, entry: Entry, last: int) -> None:
        self._entries.setdefault(backtest, {})[entry] = last

    def release(self, name: str) -> None:
        segment = self._segments.pop(name)
        segment.unlink()
        segment.close()


class RunAllocation:
    def __init__(
        self,
        owner: WorkerInputCache,
        backtest: str,
        ordinal: int,
        entries: dict[Entry, int],
        future: dict[str, int],
    ) -> None:
        self.owner = owner
        self.backtest = backtest
        self.ordinal = ordinal
        self._parent, client = Pipe()
        self.lease = CacheLease(tuple(entries), future, client)
        self._reserved: set[str] = set()
        self._stop = Event()
        self._thread = Thread(target=self._serve, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def _serve(self) -> None:
        try:
            while not self._stop.is_set():
                if self._parent.poll(0.05):
                    size = int.from_bytes(self._parent.recv_bytes(8), "big")
                    name = self.owner.reserve(size)
                    if name:
                        self._reserved.add(name)
                    self._parent.send_bytes(name.encode("ascii"))
        except (EOFError, OSError):
            return

    def disconnect(self) -> None:
        self._stop.set()
        self._thread.join()
        self._parent.close()
        self.lease.allocator.close()

    def finish(self, completed: tuple[Entry, ...]) -> None:
        for entry in completed:
            if entry.name in self._reserved and entry.group in self.lease.future:
                self.owner.publish(self.backtest, entry, self.lease.future[entry.group])
                self._reserved.remove(entry.name)
        for name in self._reserved:
            self.owner.release(name)
        self.owner.expire(self.backtest, self.ordinal + 1)
