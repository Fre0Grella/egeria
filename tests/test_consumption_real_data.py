"""Midnight index and daily consumption on the whole 2026-10-15 extraction.

Counts measured on 2026-11-03; they change when Smart Metering's regenerated extraction arrives.
"""

from datetime import date
from pathlib import Path

import polars as pl
import pytest

from egeria.adapters.extraction import load_readings
from egeria.core.consumption import daily_consumption, midnight_index

pytestmark = pytest.mark.real_data


def test_whole_history(readings_dir: Path) -> None:
    readings = load_readings(readings_dir, date(2023, 1, 1), date(2026, 9, 30))
    index_lf, rejected_lf = midnight_index(readings)
    index, rejected = index_lf.collect(), rejected_lf.collect()
    daily = daily_consumption(index.lazy()).collect()

    reasons = dict(rejected.group_by(pl.col("reason").cast(pl.String)).len().rows())
    conflicts = (
        rejected.filter(pl.col("reason") == "conflicting_copy")
        .select("meter_id", day=pl.col("measured_at").dt.date())
        .unique()
        .join(
            index.select("meter_id", "day", kept=pl.lit(True)), on=["meter_id", "day"], how="left"
        )
    )
    with pl.Config(tbl_formatting="ASCII_MARKDOWN"):
        print(rejected.group_by("reason").len())
        print(f"conflicting midnights settled by current readings: "
              f"{conflicts['kept'].sum()} of {conflicts.height}")  # fmt: skip

    assert index.height == 15_316_275
    assert reasons == {
        "negative": 4_408,
        "conflicting_copy": 2_083,
        "serial_overlap": 3_983,
        "outlier": 796,
    }
    assert daily.height == 16_041_539
    assert daily.filter(pl.col("spread_days") > 1).height == 952_682
    assert daily["decrease"].sum() == 20_530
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
