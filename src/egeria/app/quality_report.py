"""Data quality report: aggregate tables computed once on the private data, read by anyone.

`compute` needs the readings; `write` stores the tables as small CSV files and `markdown` renders
them, so that the report can live in the repository and be read without the data. Aggregates only:
no table holds a meter id (CLAUDE.md, data rules).
"""

from datetime import date, datetime
from pathlib import Path

import polars as pl

from egeria.adapters.extraction import count_readings, load_readings
from egeria.adapters.runtime import available_memory, memory_share
from egeria.core.consumption import (
    INDEX_TOLERANCE_L,
    batches_for,
    daily_consumption,
    daily_min_flow,
    index_series,
    midnight_index,
    night_interval,
)

TABLES = ("coverage", "fleet", "cleaning", "summary", "consistency")
FIGURES = ("coverage", "fleet", "consistency")

MONTH = pl.col("measured_at").dt.truncate("1mo").dt.date().alias("month")


def _days_in_period(start: date, end: date) -> pl.Expr:
    """Days of each month that fall inside the period."""
    first = pl.max_horizontal(pl.col("month"), pl.lit(start))
    last = pl.min_horizontal(pl.col("month").dt.month_end(), pl.lit(end))
    return ((last - first).dt.total_days() + 1).cast(pl.Int64)


def coverage(readings: pl.LazyFrame, start: date, end: date) -> pl.LazyFrame:
    """Per month and reading type: readings, meters, negatives, and readings per active meter-day.

    A meter is active in a month when it sent any reading in it; per-meter-day values separate data
    completeness from the growth of the fleet.
    """
    by_type = readings.group_by(MONTH, "reading_type").agg(
        readings=pl.len(),
        meters=pl.col("meter_id").n_unique(),
        negative=(pl.col("value") < 0).sum(),
    )
    active = readings.group_by(MONTH).agg(active=pl.col("meter_id").n_unique())
    return (
        by_type.join(active, on="month")
        .with_columns(pl.col("reading_type").cast(pl.String), days=_days_in_period(start, end))
        .with_columns(
            per_meter_day=pl.col("readings") / (pl.col("active") * pl.col("days")),
            reporting=pl.col("meters") / pl.col("active"),
        )
        .sort("month", "reading_type")
    )


def fleet(readings: pl.LazyFrame) -> pl.LazyFrame:
    """Per month: active meters, meters seen for the first time and for the last time.

    The first month of the period counts every meter already installed as new, and the last month
    every meter still active as last seen: both edges are left empty.
    """
    span = readings.group_by("meter_id").agg(first=MONTH.min(), last=MONTH.max())
    active = readings.group_by(MONTH).agg(active=pl.col("meter_id").n_unique())
    new = span.group_by(pl.col("first").alias("month")).agg(new=pl.len())
    removed = span.group_by(pl.col("last").alias("month")).agg(removed=pl.len())
    months = pl.col("month")
    return (
        active.join(new, on="month", how="left")
        .join(removed, on="month", how="left")
        .with_columns(pl.col("new", "removed").fill_null(0).cast(pl.Int64))
        .with_columns(
            new=pl.when(months == months.min()).then(None).otherwise(pl.col("new")),
            removed=pl.when(months == months.max()).then(None).otherwise(pl.col("removed")),
        )
        .sort("month")
    )


def cleaning(
    series: pl.DataFrame, rejected: pl.DataFrame
) -> tuple[pl.DataFrame, list[tuple[str, int]]]:
    """Rejections by reading type and reason, and the register steps, flags and segments."""
    reasons = (
        rejected.group_by(pl.col("reading_type").cast(pl.String), pl.col("reason").cast(pl.String))
        .agg(rejected=pl.len())
        .sort("reading_type", "rejected", descending=[False, True])
    )
    previous = pl.col("index_l").shift(1).over("meter_id", "segment")
    steps = series.with_columns(down=pl.col("index_l") < previous).filter("step")
    down = int(steps["down"].sum())
    segments = series.group_by("meter_id").agg(n=pl.col("segment").n_unique())["n"]
    measures = [
        ("clean index readings", series.height),
        ("register steps: persistent drops", down),
        ("register steps: isolated rises", steps.height - down),
        ("meters with a register step", steps["meter_id"].n_unique()),
        (
            "flagged transducers",
            series.filter("flagged").select("meter_id", "device_serial").n_unique(),
        ),
        ("meters with 1 segment", int((segments == 1).sum())),
        ("meters with 2 segments", int((segments == 2).sum())),
        ("meters with 3 or more segments", int((segments >= 3).sum())),
    ]
    return reasons, measures


def consistency(daily: pl.DataFrame, li: pl.DataFrame, lmin: pl.DataFrame) -> pl.DataFrame:
    """Per month and check: days compared and the share passing, on days without gap or step."""
    days = daily.lazy().filter((pl.col("spread_days") == 1) & ~pl.col("step"))
    on = ["meter_id", "day"]
    month = pl.col("day").dt.truncate("1mo").alias("month")
    checks = [
        ("Li <= daily", li.lazy().join(days, on=on), pl.col("litres") <= pl.col("consumption_l")),
        (
            "Lmin x 24 <= daily",
            lmin.lazy().join(days, on=on),
            pl.col("min_flow_l_h") * 24 <= pl.col("consumption_l"),
        ),
        (
            "Lmin x window <= Li + 10 l",
            lmin.lazy().join(li.lazy(), on=on),
            pl.col("min_flow_l_h") * pl.col("window_hours") <= pl.col("litres") + INDEX_TOLERANCE_L,
        ),
    ]
    parts = pl.collect_all(
        [
            frame.group_by(month)
            .agg(days=pl.len(), share=passes.mean())
            .with_columns(check=pl.lit(name))
            for name, frame, passes in checks
        ]
    )
    return pl.concat(parts).select("month", "check", "days", "share").sort("check", "month")


def compute(root: Path, start: date, end: date) -> dict[str, pl.DataFrame]:
    """Every table of the report from the readings in `root` (about a minute on the extraction)."""
    readings = load_readings(root, start, end)
    cover, fleet_table = pl.collect_all([coverage(readings, start, end), fleet(readings)])
    batches = batches_for(count_readings(root, start, end), available_memory(), memory_share())
    series_lf, rejected_lf = index_series(readings, batches=batches)
    series, rejected = series_lf.collect(), rejected_lf.collect()
    daily = daily_consumption(midnight_index(series.lazy())).collect()
    li_lf, overflow_lf = night_interval(readings)
    li, lmin, overflow = pl.collect_all([li_lf, daily_min_flow(readings), overflow_lf])
    reasons, measures = cleaning(series, pl.concat([rejected, overflow]))
    del series, rejected
    computed = datetime.now().strftime("%Y-%m-%d %H:%M")
    summary = pl.DataFrame(
        [("period", f"{start} to {end}"), ("computed", computed)]
        + [(name, f"{value:,}") for name, value in measures],
        schema={"measure": pl.String, "value": pl.String},
        orient="row",
    )
    return {
        "coverage": cover,
        "fleet": fleet_table,
        "cleaning": reasons,
        "summary": summary,
        "consistency": consistency(daily, li, lmin),
    }


def write(tables: dict[str, pl.DataFrame], directory: Path) -> None:
    """Store each table as a small CSV file in `directory`."""
    directory.mkdir(parents=True, exist_ok=True)
    for name in TABLES:
        tables[name].write_csv(directory / f"{name}.csv")


def read(directory: Path) -> dict[str, pl.DataFrame]:
    """The tables written by `write`."""
    return {name: pl.read_csv(directory / f"{name}.csv", try_parse_dates=True) for name in TABLES}


def _table(frame: pl.DataFrame) -> str:
    with pl.Config(
        tbl_formatting="MARKDOWN",
        tbl_hide_column_data_types=True,
        tbl_hide_dataframe_shape=True,
        tbl_rows=-1,
        tbl_cols=-1,
        tbl_width_chars=1_000,
        fmt_str_lengths=200,
        thousands_separator=",",
    ):
        return str(frame)


def markdown(tables: dict[str, pl.DataFrame], figures: str | None = None) -> str:
    """The report as Markdown; `figures` is the folder of the charts, relative to the report."""
    summary = dict(tables["summary"].select("measure", "value").iter_rows())
    cover, fleet_table = tables["coverage"], tables["fleet"]
    totals = (
        cover.group_by("reading_type")
        .agg(pl.col("readings").sum(), pl.col("negative").sum())
        .with_columns(negative_pct=(pl.col("negative") / pl.col("readings") * 100).round(4))
        .sort("reading_type")
    )
    completeness = (
        cover.group_by("reading_type")
        .agg(
            per_meter_day_median=pl.col("per_meter_day").median().round(2),
            per_meter_day_min=pl.col("per_meter_day").min().round(2),
            per_meter_day_max=pl.col("per_meter_day").max().round(2),
            meters_reporting_pct=(pl.col("reporting").median() * 100).round(1),
        )
        .sort("reading_type")
    )
    active = fleet_table.drop_nulls("active").sort("month")
    checks = (
        tables["consistency"]
        .group_by("check")
        .agg(
            days=pl.col("days").sum(),
            passing_pct=(
                (pl.col("share") * pl.col("days")).sum() / pl.col("days").sum() * 100
            ).round(2),
        )
        .sort("check")
    )

    def figure(name: str, title: str) -> str:
        return f"![{title}]({figures}/{name}.svg)\n\n" if figures else ""

    return f"""# Data quality of the Smart Metering extraction

Readings {summary["period"]}, computed {summary["computed"]}. Aggregates only: no meter is shown.
Generated by `notebooks/data_quality.py` (`egeria.app.quality_report`); the tables are in CSV next
to this file.

## Readings and negative values

{_table(totals)}

Only index readings (current and midnight) can be negative; the consumption series rejects them.

## Coverage per reading type

Readings per active meter and day (a meter is active in a month when it sent any reading), which
separates how complete the data is from the growth of the fleet; and the share of active meters
sending each type.

{figure("coverage", "Readings per active meter and day")}{_table(completeness)}

## Fleet

Active meters went from {active["active"][0]:,} in {active["month"][0]:%B %Y} to
{active["active"][-1]:,} in {active["month"][-1]:%B %Y}: {fleet_table["new"].sum():,} meters
joined after the first month, {fleet_table["removed"].sum():,} stopped reporting before the last
one. The first and last month are left out of these counts: they hold every meter already
installed and every meter still active.

{figure("fleet", "Active, new and removed meters")}
## What the cleaning removes and marks

{_table(tables["cleaning"])}

{_table(tables["summary"].filter(~pl.col("measure").is_in(["period", "computed"])))}

## Consistency of the night interval and minimum flow with daily consumption

On days without a gap or a register step. Li counts whole litres, hence the 10-litre resolution
tolerance of the last check.

{figure("consistency", "Consistency checks per month")}{_table(checks)}
"""
