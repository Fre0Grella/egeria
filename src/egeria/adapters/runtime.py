"""The machine a run is on: what it offers, read once at the start of a run."""

import os
import threading

import psutil

from egeria.core.consumption import MEMORY_SHARE

# Set on a machine dedicated to these runs to let one batch use more of the available memory.
MEMORY_SHARE_VARIABLE = "EGERIA_MEMORY_SHARE"


def available_memory() -> int:
    """Bytes of memory that can be used now without swapping (what other programs leave)."""
    return psutil.virtual_memory().available


def memory_share() -> float:
    """Share of the available memory one batch may use: `EGERIA_MEMORY_SHARE`, or the default."""
    value = os.environ.get(MEMORY_SHARE_VARIABLE)
    return MEMORY_SHARE if value is None else float(value)


class PeakMemory:
    """The highest resident memory of this process while the block runs, sampled every 50 ms."""

    def __init__(self) -> None:
        self.peak = 0
        self._done = threading.Event()
        self._process = psutil.Process()

    def _sample(self) -> None:
        while not self._done.wait(0.05):
            self.peak = max(self.peak, self._process.memory_info().rss)

    def __enter__(self) -> "PeakMemory":
        self._thread = threading.Thread(target=self._sample, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        self._done.set()
        self._thread.join()
