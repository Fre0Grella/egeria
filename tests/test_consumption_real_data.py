"""Index series, midnight index and daily consumption on the whole 2026-10-15 extraction.

Counts change when Smart Metering's regenerated extraction arrives. The counts of the first rule
(2026-11-03) no longer apply; the drop rule's are pinned after its first whole-history run.
"""

from datetime import date
from pathlib import Path

import polars as pl
import pytest

from egeria.adapters.extraction import load_readings
from egeria.core.consumption import daily_consumption, index_series, midnight_index

pytestmark = pytest.mark.real_data


def test_whole_history(readings_dir: Path) -> None:
    readings = load_readings(readings_dir, date(2023, 1, 1), date(2026, 9, 30))
    series_lf, rejected_lf = index_series(readings)
    series, rejected = series_lf.collect(), rejected_lf.collect()
    index = midnight_index(series.lazy()).collect()
    daily = daily_consumption(index.lazy()).collect()

    reasons = dict(
        rejected.group_by(pl.col("reading_type").cast(pl.String), pl.col("reason").cast(pl.String))
        .len()
        .select(pl.concat_str("reading_type", "reason", separator=" "), "len")
        .rows()
    )
    conflicts = (
        rejected.filter(pl.col("reason") == "conflicting_copy")
        .select("meter_id", day=pl.col("measured_at").dt.date())
        .unique()
        .join(
            index.select("meter_id", "day", kept=pl.lit(True)), on=["meter_id", "day"], how="left"
        )
    )
    with pl.Config(tbl_formatting="ASCII_MARKDOWN"):
        print(rejected.group_by("reading_type", "reason").len())
        print(f"conflicting midnights settled by current readings: "
              f"{conflicts['kept'].sum()} of {conflicts.height}")  # fmt: skip

    # TODO(#6): pin index, rejection and daily counts after the first whole-history run with the
    # drop rule (docs/design/consumption.md, Results).
    assert set(reasons) <= {
        f"{kind} {reason}"
        for kind in ("current_reading", "midnight_reading")
        for reason in (
            "negative",
            "conflicting_copy",
            "serial_overlap",
            "too_close",
            "outlier",
            "ambiguous",
            "pending",
        )
    }
    # Conservation: per meter, daily consumption adds up to last minus first index of each segment.
    spans = (
        index.sort("day")
        .group_by("meter_id", "segment")
        .agg(span=pl.col("index_l").last() - pl.col("index_l").first())
        .group_by("meter_id")
        .agg(pl.col("span").sum())
    )
    totals = daily.group_by("meter_id").agg(total=pl.col("consumption_l").sum())
    mismatched = spans.join(totals, on="meter_id", how="left").filter(
        pl.col("span") != pl.col("total").fill_null(0)
    )
    assert mismatched.is_empty()
