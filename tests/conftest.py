import os

# Polars runtime settings (docs/architecture.md, decision log 2026-11-14). They are read when Polars
# loads, so they are set before anything imports it; a value already set in the shell wins.
# - Parquet reader: 4 files at once, 32 row groups read ahead, instead of 16 files and 512 groups:
#   the defaults decoded most of the extraction ahead of its consumers (4.4 GB for one scan).
# - mimalloc: give freed memory back at once, so each stage does not start from the last peak.
for name, value in {
    "POLARS_MAX_CONCURRENT_SCANS": "4",
    "POLARS_ROW_GROUP_PREFETCH_SIZE": "32",
    "MIMALLOC_PURGE_DELAY": "0",
    "MIMALLOC_PURGE_DECOMMITS": "1",
}.items():
    os.environ.setdefault(name, value)

from pathlib import Path  # noqa: E402

import pytest  # noqa: E402

DATA = Path(__file__).resolve().parents[1] / "data"


@pytest.fixture
def readings_dir() -> Path:
    path = DATA / "readings"
    if not path.is_dir():
        pytest.skip(f"private readings not found in {path}")
    return path
