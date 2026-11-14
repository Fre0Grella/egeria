"""Data quality report on the extraction: the basis of the thesis data chapter (#9).

Run with `uv run --group notebooks marimo edit notebooks/data_quality.py`. Shows aggregates only,
never a meter id (CLAUDE.md, data rules).
"""

import marimo

__generated_with = "0.25.2"
app = marimo.App(width="medium")


@app.cell
def _():
    import os

    # Polars runtime settings, before Polars loads (docs/architecture.md, decision log 2026-11-14).
    for _name, _value in {
        "POLARS_MAX_CONCURRENT_SCANS": "4",
        "POLARS_ROW_GROUP_PREFETCH_SIZE": "32",
        "MIMALLOC_PURGE_DELAY": "0",
        "MIMALLOC_PURGE_DECOMMITS": "1",
    }.items():
        os.environ.setdefault(_name, _value)

    from datetime import date
    from pathlib import Path

    import altair as alt
    import marimo as mo
    import polars as pl

    from egeria.adapters.extraction import count_readings, load_readings
    from egeria.adapters.runtime import available_memory, memory_share
    from egeria.core import consumption
    from egeria.core.consumption import (
        batches_for,
        daily_consumption,
        daily_min_flow,
        index_series,
        midnight_index,
        night_interval,
    )

    root = Path(__file__).resolve().parents[1] / "data" / "readings"
    start, end = date(2023, 1, 1), date(2026, 9, 30)
    return (
        end,
        consumption,
        root,
        start,
        alt,
        available_memory,
        batches_for,
        count_readings,
        daily_consumption,
        daily_min_flow,
        index_series,
        load_readings,
        memory_share,
        midnight_index,
        mo,
        night_interval,
        os,
        pl,
    )


@app.cell
def _(end, start, mo):
    mo.md(
        f"""
        # Data quality of the Smart Metering extraction

        Remotely read water meters of Aset, readings from {start:%d %B %Y} to {end:%d %B %Y}
        (extraction of 15 October 2026). Four reading types: current readings (L0) and midnight
        readings (L1) of the meter's index, the night interval (Li) and the minimum flow (Lmin).
        Everything below is aggregated; no meter is shown.
        """
    )
    return


@app.cell
def _(end, root, start, load_readings, pl):
    readings = load_readings(root, start, end)
    month = pl.col("measured_at").dt.truncate("1mo").dt.date().alias("month")
    _monthly, _per_meter = pl.collect_all(
        [
            readings.group_by(month, "reading_type").agg(
                readings=pl.len(),
                meters=pl.col("meter_id").n_unique(),
                negative=(pl.col("value") < 0).sum(),
            ),
            readings.group_by("meter_id").agg(
                first=month.min(), last=month.max(), types=pl.col("reading_type").n_unique()
            ),
        ]
    )
    monthly = _monthly.with_columns(pl.col("reading_type").cast(pl.String)).sort(
        "month", "reading_type"
    )
    per_meter = _per_meter
    return month, monthly, per_meter, readings


@app.cell
def _(mo, monthly, per_meter, pl):
    _totals = monthly.group_by("reading_type").agg(
        pl.col("readings").sum(), pl.col("negative").sum()
    )
    mo.vstack(
        [
            mo.md("## Overview"),
            mo.md(
                f"{monthly['readings'].sum():,} readings on {per_meter.height:,} meters, "
                f"{monthly['month'].n_unique()} months."
            ),
            mo.ui.table(
                _totals.with_columns(negative_share=pl.col("negative") / pl.col("readings")).sort(
                    "reading_type"
                ),
                selection=None,
            ),
        ]
    )
    return


@app.cell
def _(alt, mo, monthly):
    _readings = (
        alt.Chart(monthly)
        .mark_line(point=True)
        .encode(
            x=alt.X("month:T", title="Month"),
            y=alt.Y("readings:Q", title="Readings"),
            color=alt.Color("reading_type:N", title="Reading type"),
        )
        .properties(title="Readings per month", width=640, height=260)
    )
    _meters = (
        alt.Chart(monthly)
        .mark_line(point=True)
        .encode(
            x=alt.X("month:T", title="Month"),
            y=alt.Y("meters:Q", title="Meters reporting"),
            color=alt.Color("reading_type:N", title="Reading type"),
        )
        .properties(title="Meters reporting each type", width=640, height=260)
    )
    mo.vstack([mo.md("## Coverage per reading type"), _readings, _meters])
    return


@app.cell
def _(alt, mo, monthly, per_meter, pl):
    _active = monthly.group_by("month").agg(pl.col("meters").max().alias("active"))
    _new = per_meter.group_by(pl.col("first").alias("month")).agg(pl.len().alias("new"))
    _lost = per_meter.group_by(pl.col("last").alias("month")).agg(pl.len().alias("last seen"))
    fleet = (
        _active.join(_new, on="month", how="left")
        .join(_lost, on="month", how="left")
        .fill_null(0)
        .sort("month")
    )
    _long = fleet.unpivot(index="month", variable_name="series", value_name="meters")
    _chart = (
        alt.Chart(_long)
        .mark_line(point=True)
        .encode(
            x=alt.X("month:T", title="Month"),
            y=alt.Y("meters:Q", title="Meters"),
            color=alt.Color("series:N", title=""),
        )
        .properties(title="Fleet", width=640, height=260)
    )
    mo.vstack(
        [
            mo.md(
                "## Fleet growth\n\n`active`: meters with a reading of the most reported type "
                "in the month; `new`: first month seen; `last seen`: last month seen (the last "
                "month of the extraction holds every meter still active)."
            ),
            _chart,
        ]
    )
    return (fleet,)


@app.cell
def _(alt, mo, monthly, pl):
    _negatives = monthly.filter(pl.col("negative") > 0)
    _chart = (
        alt.Chart(_negatives)
        .mark_bar()
        .encode(
            x=alt.X("month:T", title="Month"),
            y=alt.Y("negative:Q", title="Negative readings"),
            color=alt.Color("reading_type:N", title="Reading type"),
        )
        .properties(title="Negative values per month", width=640, height=220)
    )
    mo.vstack(
        [
            mo.md(
                "## Negative values\n\nOnly index readings go negative; the consumption series "
                "rejects them (`NEGATIVE`, docs/design/consumption.md)."
            ),
            _chart if _negatives.height else mo.md("No negative values."),
        ]
    )
    return


@app.cell
def _(mo, os):
    run_series = mo.ui.run_button(label="Compute the consumption series (about a minute, ~8 GB)")
    # Headless runs (`python notebooks/data_quality.py`) compute it with EGERIA_FULL_REPORT=1.
    full = os.environ.get("EGERIA_FULL_REPORT") == "1"
    mo.vstack(
        [
            mo.md(
                "## Cleaning and consistency\n\nThe rest needs the whole index series, sized to "
                "this machine's free memory."
            ),
            run_series,
        ]
    )
    return full, run_series


@app.cell
def _(
    end,
    root,
    start,
    available_memory,
    batches_for,
    count_readings,
    daily_consumption,
    daily_min_flow,
    full,
    index_series,
    midnight_index,
    mo,
    night_interval,
    pl,
    readings,
    run_series,
    memory_share,
):
    mo.stop(not (run_series.value or full), mo.md("_Press the button to compute._"))
    _batches = batches_for(count_readings(root, start, end), available_memory(), memory_share())
    _series_lf, _rejected_lf = index_series(readings, batches=_batches)
    series, rejected = _series_lf.collect(), _rejected_lf.collect()
    daily = daily_consumption(midnight_index(series.lazy())).collect()
    _li_lf, _overflow_lf = night_interval(readings)
    li, lmin, overflow = pl.collect_all([_li_lf, daily_min_flow(readings), _overflow_lf])
    return daily, li, lmin, overflow, rejected, series


@app.cell
def _(mo, overflow, pl, rejected, series):
    _previous = pl.col("index_l").shift(1).over("meter_id", "segment")
    _steps = series.with_columns(down=pl.col("index_l") < _previous).filter("step")
    _segments = (
        series.group_by("meter_id")
        .agg(segments=pl.col("segment").n_unique().clip(upper_bound=3))
        .group_by("segments")
        .agg(meters=pl.len())
        .sort("segments")
    )
    _reasons = (
        pl.concat([rejected, overflow])
        .group_by(pl.col("reading_type").cast(pl.String), pl.col("reason").cast(pl.String))
        .agg(rejected=pl.len())
        .sort("reading_type", "rejected", descending=[False, True])
    )
    _flagged = series.filter("flagged").select("meter_id", "device_serial").n_unique()
    mo.vstack(
        [
            mo.md("### What the cleaning removes and marks"),
            mo.ui.table(_reasons, selection=None),
            mo.md(
                f"- Clean index readings: {series.height:,}\n"
                f"- Register steps: {_steps.height:,} "
                f"({_steps['down'].sum():,} persistent drops, "
                f"{_steps.height - _steps['down'].sum():,} isolated rises) on "
                f"{_steps['meter_id'].n_unique():,} meters\n"
                f"- Flagged transducers (3+ drops in 90 days): {_flagged:,}\n"
                "- Meters by number of segments (1, 2, 3 or more):"
            ),
            mo.ui.table(_segments, selection=None),
        ]
    )
    return


@app.cell
def _(alt, consumption, daily, li, lmin, mo, pl):
    _days = daily.filter((pl.col("spread_days") == 1) & ~pl.col("step"))
    _on = ["meter_id", "day"]
    _month = pl.col("day").dt.truncate("1mo").alias("month")
    _checks = pl.concat(
        [
            li.join(_days, on=_on)
            .group_by(_month)
            .agg(share=(pl.col("litres") <= pl.col("consumption_l")).mean())
            .with_columns(check=pl.lit("Li ≤ daily")),
            lmin.join(_days, on=_on)
            .group_by(_month)
            .agg(share=(pl.col("min_flow_l_h") * 24 <= pl.col("consumption_l")).mean())
            .with_columns(check=pl.lit("Lmin x 24 ≤ daily")),
            lmin.join(li, on=_on)
            .group_by(_month)
            .agg(
                share=(
                    pl.col("min_flow_l_h") * pl.col("window_hours")
                    <= pl.col("litres") + consumption.INDEX_TOLERANCE_L
                ).mean()
            )
            .with_columns(check=pl.lit("Lmin x window ≤ Li + 10 l")),
        ]
    ).sort("month")
    _chart = (
        alt.Chart(_checks)
        .mark_line(point=True)
        .encode(
            x=alt.X("month:T", title="Month"),
            y=alt.Y("share:Q", title="Days passing", scale=alt.Scale(domain=[0.95, 1])),
            color=alt.Color("check:N", title="Check"),
        )
        .properties(
            title="Consistency of Li and Lmin with daily consumption", width=640, height=260
        )
    )
    mo.vstack(
        [
            mo.md(
                "### Consistency checks\n\nOn days without a gap or a register step. Li counts "
                "whole litres, hence the 10-litre resolution tolerance of the last check."
            ),
            _chart,
        ]
    )
    return


if __name__ == "__main__":
    app.run()
