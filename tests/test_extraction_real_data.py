"""Facts about the 2026-10-15 Smart Metering extraction, checked against the files.

These counts were measured on 2026-10-29. A failure means the files changed or a loader rule
changed; update the numbers only after understanding which.
"""

from datetime import date, timedelta
from pathlib import Path

import polars as pl
import pytest

from egeria.adapters.extraction import load_readings
from egeria.core.quality import anomaly_counts

pytestmark = pytest.mark.real_data

FIRST_MONTH = date(2023, 1, 1)
MONTHS = 45  # January 2023 to September 2026


def month_starts() -> list[date]:
    return [
        date(
            FIRST_MONTH.year + (FIRST_MONTH.month - 1 + i) // 12,
            (FIRST_MONTH.month - 1 + i) % 12 + 1,
            1,
        )
        for i in range(MONTHS)
    ]


def test_every_month_validates_and_anomalies_match(readings_dir: Path) -> None:
    per_month: list[pl.DataFrame] = []
    for start in month_starts():
        end = (start + timedelta(days=32)).replace(day=1) - timedelta(days=1)
        per_month.append(anomaly_counts(load_readings(readings_dir, start, end)))

    totals = (
        pl.concat(per_month)
        .group_by("reading_type")
        .agg(pl.exclude("reading_type").sum())
        .sort("reading_type")
    )
    with pl.Config(tbl_formatting="ASCII_MARKDOWN", tbl_cols=-1):
        print(totals)  # the violation report: run with -s to see it

    assert totals.to_dicts() == [
        {
            "reading_type": "current_reading",
            "rows": 28_380_873,
            "negative": 8_092,
            "night_interval_overflow": 0,
            "duplicate_keys": 8,
            "conflicting_keys": 1,
        },
        {
            "reading_type": "midnight_reading",
            "rows": 15_327_545,
            "negative": 4_408,
            "night_interval_overflow": 0,
            "duplicate_keys": 5_818,
            "conflicting_keys": 5_793,
        },
        {
            "reading_type": "night_interval",
            "rows": 13_532_284,
            "negative": 0,
            "night_interval_overflow": 39,
            "duplicate_keys": 0,
            "conflicting_keys": 0,
        },
        {
            "reading_type": "min_flow",
            "rows": 21_698_801,
            "negative": 0,
            "night_interval_overflow": 0,
            "duplicate_keys": 44,
            "conflicting_keys": 40,
        },
    ]
