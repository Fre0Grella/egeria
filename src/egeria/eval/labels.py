"""Which labels the readings can score: each label checked against its meter's history."""

from enum import StrEnum

import dataframely as dy
import polars as pl

from egeria.core.labels import LEAKS, LeakLabels


class Coverage(StrEnum):
    """Why a label can or cannot be matched with alarms (first that applies)."""

    METER_NOT_READ = "meter_not_read"  # the meter has no daily data at all
    NO_START = "no_start"  # a leak whose start could not be read
    START_BEFORE_HISTORY = "start_before_history"  # a leak that started before the meter's data
    MATCHED = "matched"


class LabelCoverage(LeakLabels):
    first_day = dy.Date(nullable=True)  # the meter's first and last day with data
    last_day = dy.Date(nullable=True)
    coverage = dy.Enum([c.value for c in Coverage], nullable=False)


def label_coverage(
    labels: dy.DataFrame[LeakLabels], days: pl.LazyFrame
) -> dy.DataFrame[LabelCoverage]:
    """Each label with its meter's span of days (`days`: `meter_id`, `day`) and its coverage."""
    spans = days.group_by("meter_id").agg(
        first_day=pl.col("day").min(), last_day=pl.col("day").max()
    )
    is_leak = pl.col("kind").is_in([k.value for k in LEAKS])
    coverage = (
        pl.when(pl.col("first_day").is_null())
        .then(pl.lit(Coverage.METER_NOT_READ.value))
        .when(is_leak & pl.col("leak_start").is_null())
        .then(pl.lit(Coverage.NO_START.value))
        .when(is_leak & (pl.col("leak_start") < pl.col("first_day")))
        .then(pl.lit(Coverage.START_BEFORE_HISTORY.value))
        .otherwise(pl.lit(Coverage.MATCHED.value))
    )
    joined = labels.lazy().join(spans, on="meter_id", how="left").with_columns(coverage=coverage)
    return LabelCoverage.validate(joined.collect(), cast=True)
