"""Value-level anomalies in readings, counted but not corrected.

Correction rules belong to the consumption series (docs/design/consumption.md); this module only
measures how often each anomaly occurs.
"""

import dataframely as dy
import polars as pl

from egeria.core.readings import Readings, ReadingType

# Documented as the Li overflow value; the extraction also holds larger values, so this is a
# threshold to watch rather than a known limit.
NIGHT_INTERVAL_OVERFLOW = 32768.0


def anomaly_counts(readings: dy.LazyFrame[Readings]) -> pl.DataFrame:
    """Count rows, negative values, Li overflows and duplicate keys per reading type.

    A duplicate key is a (meter, reading type, instant) seen more than once; it is consistent when
    all copies carry the same value and conflicting otherwise.
    """
    key = ["meter_id", "reading_type", "measured_at"]
    per_row = readings.group_by("reading_type").agg(
        rows=pl.len(),
        negative=(pl.col("value") < 0).sum(),
        night_interval_overflow=(
            (pl.col("reading_type") == ReadingType.NIGHT_INTERVAL.value)
            & (pl.col("value") >= NIGHT_INTERVAL_OVERFLOW)
        ).sum(),
    )
    per_key = (
        readings.group_by(key)
        .agg(copies=pl.len(), values=pl.col("value").n_unique())
        .filter(pl.col("copies") > 1)
        .group_by("reading_type")
        .agg(
            duplicate_keys=pl.len(),
            conflicting_keys=(pl.col("values") > 1).sum(),
        )
    )
    counts = ["rows", "negative", "night_interval_overflow", "duplicate_keys", "conflicting_keys"]
    return (
        per_row.join(per_key, on="reading_type", how="left")
        .with_columns(pl.col(counts).fill_null(0).cast(pl.Int64))
        .sort("reading_type")
        .collect()
    )
