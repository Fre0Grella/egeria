"""The machine a run is on: what it offers, read once at the start of a run."""

import os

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
