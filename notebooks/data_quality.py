"""Data quality report on the extraction: the basis of the thesis data chapter (#9).

Run with `uv run --group notebooks marimo run notebooks/data_quality.py`. It shows the tables
committed in `docs/reports/`, so it works without the data; with the data, the button recomputes
them and rewrites the report (`docs/reports/data_quality.md`, its CSV tables and SVG charts).
Aggregates only, never a meter id (CLAUDE.md, data rules).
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

    from egeria.app import quality_report

    repo = Path(__file__).resolve().parents[1]
    data_root = repo / "data" / "readings"
    report_dir = repo / "docs" / "reports"
    tables_dir = report_dir / "data_quality"
    start, end = date(2023, 1, 1), date(2026, 9, 30)
    return alt, data_root, end, mo, os, pl, quality_report, report_dir, start, tables_dir


@app.cell
def _(alt, pl):
    def charts(tables: dict[str, pl.DataFrame]) -> dict[str, alt.TopLevelMixin]:
        """The report's charts, drawn from its tables."""
        month = alt.X("month:T", title="Month")
        coverage = (
            alt.Chart(tables["coverage"])
            .mark_line(point=True)
            .encode(
                x=month,
                y=alt.Y("per_meter_day:Q", title="Readings per active meter and day"),
                color=alt.Color("reading_type:N", title="Reading type"),
            )
            .properties(title="Readings per active meter and day", width=640, height=260)
        )
        fleet = tables["fleet"]
        active = (
            alt.Chart(fleet)
            .mark_line(point=True)
            .encode(x=month, y=alt.Y("active:Q", title="Active meters"))
            .properties(title="Active meters", width=640, height=200)
        )
        changes = (
            alt.Chart(
                fleet.unpivot(
                    index="month",
                    on=["new", "removed"],
                    variable_name="series",
                    value_name="meters",
                ).drop_nulls("meters")
            )
            .mark_bar()
            .encode(
                x=month,
                y=alt.Y("meters:Q", title="Meters"),
                color=alt.Color("series:N", title=""),
                xOffset="series:N",
            )
            .properties(title="Meters seen for the first and the last time", width=640, height=200)
        )
        consistency = (
            alt.Chart(tables["consistency"])
            .mark_line(point=True)
            .encode(
                x=month,
                y=alt.Y("share:Q", title="Days passing", scale=alt.Scale(domain=[0.95, 1])),
                color=alt.Color("check:N", title="Check"),
            )
            .properties(title="Consistency checks per month", width=640, height=260)
        )
        return {
            "coverage": coverage,
            "fleet": alt.vconcat(active, changes),
            "consistency": consistency,
        }

    return (charts,)


@app.cell
def _(data_root, mo, os):
    has_data = data_root.is_dir()
    recompute = mo.ui.run_button(label="Recompute from the data (about a minute, ~8 GB)")
    # Headless runs recompute with EGERIA_RECOMPUTE_REPORT=1 (`marimo export html ...`).
    forced = os.environ.get("EGERIA_RECOMPUTE_REPORT") == "1"
    mo.vstack(
        [
            mo.md("# Data quality of the Smart Metering extraction"),
            recompute
            if has_data
            else mo.md("_Showing the committed report: the private data is not on this machine._"),
        ]
    )
    return forced, has_data, recompute


@app.cell
def _(
    charts,
    data_root,
    end,
    forced,
    has_data,
    quality_report,
    recompute,
    report_dir,
    start,
    tables_dir,
):
    if has_data and (recompute.value or forced):
        tables = quality_report.compute(data_root, start, end)
        quality_report.write(tables, tables_dir)
        for _name, _chart in charts(tables).items():
            _chart.save(tables_dir / f"{_name}.svg")
        (report_dir / "data_quality.md").write_text(
            quality_report.markdown(tables, figures="data_quality"), encoding="utf-8", newline="\n"
        )
    else:
        tables = quality_report.read(tables_dir)
    return (tables,)


@app.cell
def _(charts, mo, quality_report, tables):
    _figures = charts(tables)
    mo.vstack(
        [
            _figures["coverage"],
            _figures["fleet"],
            _figures["consistency"],
            mo.md(quality_report.markdown(tables)),
        ]
    )
    return


if __name__ == "__main__":
    app.run()
