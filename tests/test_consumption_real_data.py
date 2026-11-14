"""Consumption series on the whole 2026-10-15 extraction: index to night and minimum flow.

Counts change when Smart Metering's regenerated extraction arrives. Pinned with the drop rule on
2026-11-13 and with register steps on 2026-11-14 (docs/design/consumption.md, Results).
"""

from datetime import date
from pathlib import Path

import polars as pl
import pytest

from egeria.adapters.extraction import count_readings, load_readings
from egeria.adapters.runtime import available_memory, memory_share
from egeria.core.consumption import (
    INDEX_TOLERANCE_L,
    batches_for,
    daily_consumption,
    daily_min_flow,
    index_series,
    interval_flow,
    midnight_index,
    night_interval,
)

pytestmark = pytest.mark.real_data


def test_whole_history(readings_dir: Path) -> None:
    start, end = date(2023, 1, 1), date(2026, 9, 30)
    readings = load_readings(readings_dir, start, end)
    # Batches of meters sized to this machine's free memory (decision log, 2026-11-14).
    readings_count = count_readings(readings_dir, start, end)
    batches = batches_for(readings_count, available_memory(), memory_share())
    print(f"batches: {batches}")
    series_lf, rejected_lf = index_series(readings, batches=batches)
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

    assert series.height == 43_054_676
    assert index.height == 15_315_564
    assert reasons == {
        "current_reading negative": 8_092,
        "midnight_reading negative": 4_408,
        "midnight_reading conflicting_copy": 2_083,
        "current_reading serial_overlap": 5_639,
        "midnight_reading serial_overlap": 3_983,
        "current_reading too_close": 624_811,
        "current_reading outlier": 2_756,
        "midnight_reading outlier": 1_341,
        "current_reading ambiguous": 406,
        "midnight_reading ambiguous": 142,
        "current_reading pending": 57,
        "midnight_reading pending": 24,
    }
    assert (conflicts["kept"].sum(), conflicts.height) == (1_462, 1_766)
    assert daily.height == 16_043_522
    assert daily.filter(pl.col("spread_days") > 1).height == 954_824
    assert daily["decrease"].sum() == 22_348
    assert series.filter("flagged").select("meter_id", "device_serial").n_unique() == 92
    # Register steps: 148 persistent drops and 87 isolated rises, on 160 meters; segments only at
    # serial changes.
    previous = pl.col("index_l").shift(1).over("meter_id", "segment")
    steps = series.with_columns(down=pl.col("index_l") < previous).filter("step")
    assert (steps.height, steps["down"].sum()) == (235, 148)
    assert daily["step"].sum() == 1_423
    segments = (
        series.group_by("meter_id").agg(n=pl.col("segment").n_unique())["n"].clip(upper_bound=3)
    )
    assert segments.value_counts().sort("n").rows() == [(1, 17_774), (2, 330), (3, 110)]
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

    # Interval flow through aggregates, one lazy query: the 27.7 M intervals are never held.
    flow = interval_flow(series.lazy()).select(
        intervals=pl.len(),
        decreases=(pl.col("litres") < 0).sum(),
        flagged=pl.col("flagged").sum(),
        steps=pl.col("step").sum(),
        litres=pl.col("litres").sum(),
    )
    # Conservation: interval litres add up to last minus first current reading of each segment.
    time = pl.col("measured_at")
    spans = (
        series.lazy()
        .filter(pl.col("reading_type") == "current_reading")
        .group_by("meter_id", "segment")
        .agg(span=pl.col("index_l").get(time.arg_max()) - pl.col("index_l").get(time.arg_min()))
        .select(pl.col("span").sum())
    )
    flow_totals, span_total = pl.collect_all([flow, spans])
    assert flow_totals.row(0, named=True) == {
        "intervals": 27_720_197,
        "decreases": 26_057,
        "flagged": 20_084,
        "steps": 214,
        "litres": span_total.item(),
    }

    # Night interval and daily minimum flow (#8). Collected first: three fast outputs of one scan.
    del series, rejected, index
    li_lf, overflow_lf = night_interval(readings)
    li, lmin, overflow = pl.collect_all([li_lf, daily_min_flow(readings), overflow_lf])
    assert (li.height, li["implausible"].sum(), overflow.height) == (13_532_245, 37, 39)
    assert (lmin.height, lmin["readings"].sum()) == (10_447_419, 21_698_757)
    # Consistency with daily consumption, on days without a gap or a register step: at least 99%.
    days = daily.lazy().filter((pl.col("spread_days") == 1) & ~pl.col("step"))
    on = ["meter_id", "day"]
    shares = pl.collect_all(
        [
            li.lazy().join(days, on=on).select(pl.col("litres").le(pl.col("consumption_l")).mean()),
            lmin.lazy()
            .join(days, on=on)
            .select((pl.col("min_flow_l_h") * 24).le(pl.col("consumption_l")).mean()),
            # Li counts whole litres: within the 10-litre resolution tolerance of every index check
            # (strictly, 98.99% of days; half of the rest by 1-3 litres).
            lmin.lazy()
            .join(li.lazy(), on=on)
            .select(
                (pl.col("min_flow_l_h") * pl.col("window_hours"))
                .le(pl.col("litres") + INDEX_TOLERANCE_L)
                .mean()
            ),
        ]
    )
    li_le_daily, lmin_day_le_daily, lmin_night_le_li = (share.item() for share in shares)
    print(f"Li <= daily {li_le_daily:.4%}, Lmin x 24 <= daily {lmin_day_le_daily:.4%}, "
          f"Lmin x window <= Li + 10 l {lmin_night_le_li:.4%}")  # fmt: skip
    assert min(li_le_daily, lmin_day_le_daily, lmin_night_le_li) >= 0.99
