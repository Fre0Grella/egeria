"""Midnight index and daily consumption (docs/design/consumption.md)."""

import dataframely as dy
import polars as pl

from egeria.core.readings import TIME_ZONE, Readings, ReadingType
from egeria.core.rejected import Rejected, RejectReason

# Index decreases up to this many litres are normal (half are the 1-litre resolution).
INDEX_TOLERANCE_L = 10
# Current readings used to settle conflicting midnight copies must be this close to midnight.
BRACKET_WINDOW = "1d"

METER = "meter_id"


class MidnightIndex(dy.Schema):
    """One clean index per meter and day; a new segment starts where the index is not continuous."""

    meter_id = dy.String(nullable=False)
    device_serial = dy.String(nullable=False)
    day = dy.Date(nullable=False)
    index_l = dy.Int64(nullable=False)
    copies = dy.Int32(nullable=False, min=1)
    segment = dy.Int32(nullable=False, min=0)


class DailyConsumption(dy.Schema):
    meter_id = dy.String(nullable=False)
    day = dy.Date(nullable=False)
    consumption_l = dy.Int64(nullable=False)
    spread_days = dy.Int16(nullable=False, min=1)  # 1 = both midnights known
    day_hours = dy.Int8(nullable=False, min=23, max=25)
    decrease = dy.Bool(nullable=False)


def _litres(value: pl.Expr) -> pl.Expr:
    return (value * 1000).round(0).cast(pl.Int64)


def _rejected(frame: pl.LazyFrame, reason: RejectReason) -> pl.LazyFrame:
    return frame.select(
        METER,
        pl.lit(ReadingType.MIDNIGHT.value).alias("reading_type"),
        "measured_at",
        "value",
        pl.lit(reason.value).alias("reason"),
    )


def _bracketing_currents(readings: pl.LazyFrame) -> pl.LazyFrame:
    """Valid current readings in litres, sorted for as-of joins."""
    return (
        readings.filter(
            (pl.col("reading_type") == ReadingType.CURRENT.value) & (pl.col("value") >= 0)
        )
        .select(
            METER,
            "device_serial",
            pl.col("measured_at").alias("at"),
            _litres(pl.col("value")).alias("current_l"),
        )
        .sort("at")
    )


def _settle_copies(
    midnights: pl.LazyFrame, readings: pl.LazyFrame
) -> tuple[pl.LazyFrame, pl.LazyFrame]:
    """One value per (meter, serial, midnight): equal copies merge; disagreeing copies are settled
    by the current readings around midnight, or the midnight is dropped."""
    key = [METER, "device_serial", "measured_at"]
    copies = midnights.with_columns(
        index_l=_litres(pl.col("value")),
        copies=pl.len().over(key).cast(pl.Int32),
        distinct=pl.col("value").n_unique().over(key),
    )
    agreed = copies.filter(pl.col("distinct") == 1).unique(key, keep="first")
    disputed = copies.filter(pl.col("distinct") > 1)

    currents = _bracketing_currents(readings)
    bracketed = (
        disputed.sort("measured_at")
        .join_asof(
            currents.rename({"current_l": "before_l"}),
            left_on="measured_at",
            right_on="at",
            by=[METER, "device_serial"],
            strategy="backward",
            tolerance=BRACKET_WINDOW,
            # Both sides are sorted by time, hence within every meter and serial too.
            check_sortedness=False,
        )
        .drop("at")
        .join_asof(
            currents.rename({"current_l": "after_l"}),
            left_on="measured_at",
            right_on="at",
            by=[METER, "device_serial"],
            strategy="forward",
            tolerance=BRACKET_WINDOW,
            # Both sides are sorted by time, hence within every meter and serial too.
            check_sortedness=False,
        )
        .drop("at")
        .with_columns(
            fits=pl.col("index_l")
            .is_between(
                pl.col("before_l") - INDEX_TOLERANCE_L, pl.col("after_l") + INDEX_TOLERANCE_L
            )
            .fill_null(False)
        )
        # Several copies may carry the same right value: count distinct fitting values.
        .with_columns(fitting=pl.col("index_l").filter(pl.col("fits")).n_unique().over(key))
    )
    chosen = pl.col("fits") & (pl.col("fitting") == 1)
    settled = bracketed.filter(chosen).unique(key, keep="first")
    lost = bracketed.filter(~chosen)
    columns = [*key, "value", "index_l", "copies"]
    return pl.concat([agreed.select(columns), settled.select(columns)]), lost


def _keep_continuing_serial(index: pl.LazyFrame) -> tuple[pl.LazyFrame, pl.LazyFrame]:
    """Where two transducers report the same midnight, keep the one seen last for the meter."""
    ranked = index.with_columns(
        last_seen=pl.col("measured_at").max().over(METER, "device_serial"),
        seen=pl.len().over(METER, "device_serial"),
    ).with_columns(
        rank=pl.struct(pl.col("last_seen"), pl.col("seen"), pl.col("device_serial"))
        .rank("ordinal", descending=True)
        .over(METER, "measured_at")
    )
    return ranked.filter(pl.col("rank") == 1), ranked.filter(pl.col("rank") > 1)


def _segments(index: pl.LazyFrame) -> tuple[pl.LazyFrame, pl.LazyFrame]:
    """Reject single-point outliers, then number continuous segments per meter."""
    run_key = [METER, "serial_run"]
    with_runs = index.sort(METER, "measured_at").with_columns(
        serial_run=(pl.col("device_serial") != pl.col("device_serial").shift(1))
        .fill_null(True)
        .cum_sum()
        .over(METER)
    )
    prev, nxt = pl.col("index_l").shift(1).over(run_key), pl.col("index_l").shift(-1).over(run_key)
    outlier = (
        prev.is_not_null()
        & nxt.is_not_null()
        & (prev <= nxt + INDEX_TOLERANCE_L)
        & (
            (pl.col("index_l") - nxt > INDEX_TOLERANCE_L)
            | (prev - pl.col("index_l") > INDEX_TOLERANCE_L)
        )
    )
    flagged = with_runs.with_columns(outlier=outlier)
    kept = flagged.filter(~pl.col("outlier")).with_columns(
        segment=(
            (pl.col("serial_run") != pl.col("serial_run").shift(1).over(METER)).fill_null(True)
            | (pl.col("index_l").shift(1).over(METER) - pl.col("index_l") > INDEX_TOLERANCE_L)
        )
        .cum_sum()
        .over(METER)
        .cast(pl.Int32)
        - 1
    )
    return kept, flagged.filter(pl.col("outlier"))


def midnight_index(
    readings: dy.LazyFrame[Readings],
) -> tuple[dy.LazyFrame[MidnightIndex], dy.LazyFrame[Rejected]]:
    """Clean midnight index per meter and day, and the midnight readings left out."""
    midnights = readings.filter(pl.col("reading_type") == ReadingType.MIDNIGHT.value)
    negative = midnights.filter(pl.col("value") < 0)
    settled, conflicting = _settle_copies(midnights.filter(pl.col("value") >= 0), readings)
    continuing, overlapping = _keep_continuing_serial(settled)
    kept, outliers = _segments(continuing)

    index = kept.select(
        METER,
        "device_serial",
        pl.col("measured_at").dt.date().alias("day"),
        "index_l",
        "copies",
        "segment",
    )
    rejected = pl.concat(
        [
            _rejected(negative, RejectReason.NEGATIVE),
            _rejected(conflicting, RejectReason.CONFLICTING_COPY),
            _rejected(overlapping, RejectReason.SERIAL_OVERLAP),
            _rejected(outliers, RejectReason.OUTLIER),
        ]
    )
    return MidnightIndex.validate(index, cast=True), Rejected.validate(rejected, cast=True)


def _local_midnight(day: pl.Expr) -> pl.Expr:
    return day.cast(pl.Datetime("us")).dt.replace_time_zone(TIME_ZONE)


def daily_consumption(index: dy.LazyFrame[MidnightIndex]) -> dy.LazyFrame[DailyConsumption]:
    """Consumption per local day; a gap's total is spread evenly over its days."""
    segment_key = [METER, "segment"]
    steps = (
        index.sort(METER, "day")
        .with_columns(
            next_day=pl.col("day").shift(-1).over(segment_key),
            total=(pl.col("index_l").shift(-1) - pl.col("index_l")).over(segment_key),
        )
        .filter(pl.col("next_day").is_not_null())
        .with_columns(spread_days=(pl.col("next_day") - pl.col("day")).dt.total_days())
    )
    # Truncate towards zero so negative totals split like positive ones; the remainder goes on
    # the last day, keeping the sum exact.
    share = pl.col("total").abs() // pl.col("spread_days") * pl.col("total").sign()
    days = (
        steps.with_columns(
            share=share,
            dates=pl.date_ranges(pl.col("day"), pl.col("next_day"), closed="left"),
        )
        .explode("dates")
        .with_columns(
            consumption_l=pl.when(pl.col("dates") == pl.col("next_day") - pl.duration(days=1))
            .then(pl.col("total") - pl.col("share") * (pl.col("spread_days") - 1))
            .otherwise(pl.col("share"))
        )
    )
    day = pl.col("dates")
    result = days.select(
        METER,
        day.alias("day"),
        "consumption_l",
        "spread_days",
        (
            (_local_midnight(day + pl.duration(days=1)) - _local_midnight(day)).dt.total_hours()
        ).alias("day_hours"),
        (pl.col("consumption_l") < 0).alias("decrease"),
    )
    return DailyConsumption.validate(result, cast=True)
