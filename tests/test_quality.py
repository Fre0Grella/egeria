from datetime import datetime

import polars as pl

from egeria.core.quality import anomaly_counts
from egeria.core.readings import TIME_ZONE, Readings


def readings(rows: list[tuple[str, str, datetime, float]]) -> pl.LazyFrame:
    return pl.LazyFrame(
        [(m, "S", t, at, v) for m, t, at, v in rows],
        schema={
            "meter_id": pl.String,
            "device_serial": pl.String,
            "reading_type": pl.String,
            "measured_at": pl.Datetime("us", TIME_ZONE),
            "value": pl.Float64,
        },
        orient="row",
    )


def test_counts_negatives_overflows_and_duplicates() -> None:
    midnight = datetime(2026, 9, 1)
    frame = readings(
        [
            ("A", "midnight_reading", midnight, 10.0),
            ("A", "midnight_reading", midnight, 10.0),  # consistent copy
            ("B", "midnight_reading", midnight, 5.0),
            ("B", "midnight_reading", midnight, 6.0),  # conflicting copy
            ("C", "midnight_reading", midnight, -0.17),
            ("A", "night_interval", datetime(2026, 9, 1, 5), 32768.0),
            ("B", "night_interval", datetime(2026, 9, 1, 5), 40.0),
        ]
    ).with_columns(pl.col("measured_at").dt.replace_time_zone(TIME_ZONE))

    counts = anomaly_counts(Readings.validate(frame, cast=True))

    assert counts.to_dicts() == [
        {
            "reading_type": "midnight_reading",
            "rows": 5,
            "negative": 1,
            "night_interval_overflow": 0,
            "duplicate_keys": 2,
            "conflicting_keys": 1,
        },
        {
            "reading_type": "night_interval",
            "rows": 2,
            "negative": 0,
            "night_interval_overflow": 1,
            "duplicate_keys": 0,
            "conflicting_keys": 0,
        },
    ]
