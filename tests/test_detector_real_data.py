"""Detector input on one month of the 2026-10-15 extraction, and the meter profiles.

March 2026 holds the spring clock change (29 March, a 23-hour day). Counts change when Smart
Metering's regenerated extraction or a new supply register arrives.
"""

import time
from datetime import date
from pathlib import Path

import polars as pl
import pytest

from egeria.adapters.extraction import load_readings
from egeria.core.consumption import (
    daily_consumption,
    daily_min_flow,
    index_series,
    midnight_index,
    night_interval,
)
from egeria.core.detector import DetectorInput, MeterProfile, detector_input

pytestmark = pytest.mark.real_data


def test_one_month(readings_dir: Path) -> None:
    readings = load_readings(readings_dir, date(2026, 3, 1), date(2026, 3, 31))
    started = time.perf_counter()
    series, _ = index_series(readings)
    daily = daily_consumption(midnight_index(series))
    night, _ = night_interval(readings)
    inputs = detector_input(daily, night, daily_min_flow(readings)[0]).collect()
    print(f"detector input: {inputs.height} rows in {time.perf_counter() - started:.1f} s")

    assert DetectorInput.is_valid(inputs)
    assert inputs.height == 556_683
    assert inputs.select("meter_id", "day").is_duplicated().sum() == 0
    with pl.Config(tbl_formatting="ASCII_MARKDOWN", tbl_cols=10):
        print(inputs.select(pl.len(), pl.all().exclude("meter_id", "day").null_count()))
        print(inputs.describe())
    # The 23-hour day is scaled up, not seen as a day of lower consumption.
    by_day = inputs.group_by("day").agg(pl.col("consumption_l_day").median())
    clock_change = by_day.filter(pl.col("day") == date(2026, 3, 29))["consumption_l_day"].item()
    others = by_day.filter(pl.col("day") != date(2026, 3, 29))["consumption_l_day"]
    assert others.min() <= clock_change <= others.max()


def test_meter_profiles_cover_the_extraction(readings_dir: Path) -> None:
    path = readings_dir.parent / "clean" / "meters.parquet"
    if not path.is_file():
        pytest.skip(f"meter profiles not found in {path} (egeria.app.strip_register)")
    meters = MeterProfile.validate(pl.scan_parquet(path), cast=True).collect()
    extracted = pl.scan_parquet(readings_dir / "*.parquet").select(
        pl.col("MATRICOLA").unique().alias("meter_id")
    )
    known = extracted.join(meters.lazy(), on="meter_id", how="left").select(
        pl.len(), pl.col("customer_type").is_not_null().sum()
    )
    assert known.collect().row(0) == (18_214, 18_179)
