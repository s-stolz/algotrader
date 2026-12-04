"""One child process's view of shared input arrays."""

from __future__ import annotations

import mmap
import os
import sys
from contextvars import ContextVar
from dataclasses import dataclass
from multiprocessing.connection import Connection
from multiprocessing.shared_memory import SharedMemory

import numpy as np
from domain.types import BacktestRequest


@dataclass(frozen=True)
class Entry:
    group: str
    key: tuple
    name: str
    shape: tuple[int, ...]
    materialized: bool | None = None


@dataclass(frozen=True)
class CacheLease:
    entries: tuple[Entry, ...]
    future: dict[str, int]
    allocator: Connection


@dataclass
class ReuseCounts:
    candle_requests: int = 0
    candle_hits: int = 0
    indicator_hits: int = 0
    capacity_misses: int = 0


class RunCache:
    def __init__(self, lease: CacheLease, request: BacktestRequest) -> None:
        self.lease = lease
        self.request = request
        self.completed: list[Entry] = []
        self._segments: dict[str, SharedMemory] = {}
        self._readonly: dict[str, mmap.mmap] = {}
        self.counts = ReuseCounts()

    def find(self, group: str, key: tuple) -> Entry | None:
        return next((e for e in self.lease.entries if e.group == group and e.key == key), None)

    def allocate(
        self, group: str, key: tuple, shape: tuple[int, ...], *, materialized: bool | None = None
    ):
        if group not in self.lease.future:
            return None
        size = int(np.prod(shape)) * 8
        self.lease.allocator.send_bytes(max(1, size).to_bytes(8, "big"))
        name = self.lease.allocator.recv_bytes().decode("ascii")
        if not name:
            self.counts.capacity_misses += 1
            return None
        entry = Entry(group, key, name, shape, materialized)
        return entry, self.array(entry, writable=True)

    def array(self, entry: Entry, *, writable: bool = False) -> np.ndarray:
        if not writable and sys.platform == "linux":
            if entry.name not in self._readonly:
                fd = os.open("/dev/shm/" + entry.name, os.O_RDONLY)
                try:
                    self._readonly[entry.name] = mmap.mmap(fd, 0, access=mmap.ACCESS_READ)
                finally:
                    os.close(fd)
            return np.ndarray(entry.shape, dtype=np.float64, buffer=self._readonly[entry.name])
        if entry.name not in self._segments:
            self._segments[entry.name] = SharedMemory(name=entry.name)
        array = np.ndarray(entry.shape, dtype=np.float64, buffer=self._segments[entry.name].buf)
        array.setflags(write=writable)
        return array

    def close(self) -> None:
        for mapping in self._readonly.values():
            mapping.close()
        for segment in self._segments.values():
            segment.close()


active_cache: ContextVar[RunCache | None] = ContextVar("backtest_input_cache", default=None)
