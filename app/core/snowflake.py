"""Snowflake ID generator: globally unique, roughly time-ordered 64-bit integers.

Bit layout (most significant first):
    1 bit   sign (always 0)
    41 bits milliseconds since CUSTOM_EPOCH  (~69 years of IDs)
    10 bits worker ID (0-1023), leased from ZooKeeper so no two processes share one
    12 bits per-millisecond sequence (4096 IDs per ms per worker)

Uniqueness across machines comes from the worker ID; uniqueness inside one process
comes from the lock below, which makes "read clock -> bump sequence -> build ID" atomic.
"""
import threading
import time

CUSTOM_EPOCH_MS = 1_704_067_200_000  # 2024-01-01T00:00:00Z

WORKER_ID_BITS = 10
SEQUENCE_BITS = 12
MAX_WORKER_ID = (1 << WORKER_ID_BITS) - 1   # 1023
MAX_SEQUENCE = (1 << SEQUENCE_BITS) - 1     # 4095
WORKER_ID_SHIFT = SEQUENCE_BITS
TIMESTAMP_SHIFT = SEQUENCE_BITS + WORKER_ID_BITS


class ClockMovedBackwardsError(RuntimeError):
    """Raised when the system clock jumps back further than we are willing to wait."""


class WorkerIdUnavailableError(RuntimeError):
    """Raised when this process currently holds no worker ID (e.g. ZooKeeper session lost)."""


class SnowflakeGenerator:
    def __init__(self, worker_id: int | None = None, max_backwards_wait_ms: int = 5):
        self._lock = threading.Lock()
        self._worker_id: int | None = None
        self._last_ms = -1
        self._sequence = 0
        self._max_backwards_wait_ms = max_backwards_wait_ms
        if worker_id is not None:
            self.set_worker_id(worker_id)

    @property
    def worker_id(self) -> int | None:
        return self._worker_id

    def set_worker_id(self, worker_id: int | None) -> None:
        if worker_id is not None and not 0 <= worker_id <= MAX_WORKER_ID:
            raise ValueError(f"worker_id must be in [0, {MAX_WORKER_ID}], got {worker_id}")
        with self._lock:
            self._worker_id = worker_id

    @staticmethod
    def _now_ms() -> int:
        return time.time_ns() // 1_000_000

    def next_id(self) -> int:
        with self._lock:
            if self._worker_id is None:
                raise WorkerIdUnavailableError("no worker ID leased from ZooKeeper")

            now = self._now_ms()
            if now < self._last_ms:
                # Small NTP corrections: wait them out. Big jumps: refuse (could duplicate IDs).
                drift = self._last_ms - now
                if drift > self._max_backwards_wait_ms:
                    raise ClockMovedBackwardsError(f"clock moved back {drift} ms")
                time.sleep(drift / 1000)
                now = self._now_ms()

            if now == self._last_ms:
                self._sequence = (self._sequence + 1) & MAX_SEQUENCE
                if self._sequence == 0:  # 4096 IDs used this ms: spin to the next ms
                    while now <= self._last_ms:
                        now = self._now_ms()
            else:
                self._sequence = 0

            self._last_ms = now
            return (
                ((now - CUSTOM_EPOCH_MS) << TIMESTAMP_SHIFT)
                | (self._worker_id << WORKER_ID_SHIFT)
                | self._sequence
            )


def parse_snowflake(snowflake_id: int) -> dict:
    """Split an ID back into its parts (handy for debugging and interviews)."""
    return {
        "timestamp_ms": (snowflake_id >> TIMESTAMP_SHIFT) + CUSTOM_EPOCH_MS,
        "worker_id": (snowflake_id >> WORKER_ID_SHIFT) & MAX_WORKER_ID,
        "sequence": snowflake_id & MAX_SEQUENCE,
    }
