from datetime import date, datetime, timedelta
from pathlib import Path

import polars as pl

from egeria.app.quality_report import TABLES, coverage, fleet, markdown, read, write
from egeria.core.readings import TIME_ZONE, Readings

MID = "midnight_reading"


def readings(rows: list[tuple[str, datetime, float]]) -> pl.LazyFrame:
    """Midnight readings of (meter, time, value)."""
    frame = pl.LazyFrame(
        [(meter, "S", MID, at, value) for meter, at, value in rows],
        schema={
            "meter_id": pl.String,
            "device_serial": pl.String,
            "reading_type": pl.String,
            "measured_at": pl.Datetime("us"),
            "value": pl.Float64,
        },
        orient="row",
    ).with_columns(pl.col("measured_at").dt.replace_time_zone(TIME_ZONE))
    return Readings.validate(frame, cast=True)


def daily(
    meter: str, first: date, days: int, value: float = 1.0
) -> list[tuple[str, datetime, float]]:
    start = datetime.combine(first, datetime.min.time())
    return [(meter, start + timedelta(days=i), value) for i in range(days)]


MARCH, APRIL = date(2026, 3, 1), date(2026, 4, 1)


def test_coverage_is_per_active_meter_day() -> None:
    # March: A every day, B half the days, one negative reading.
    rows = daily("A", MARCH, 31) + daily("B", MARCH, 15) + [("B", datetime(2026, 3, 20), -1.0)]
    out = coverage(readings(rows), MARCH, date(2026, 3, 31)).collect()

    assert out.select("readings", "meters", "negative", "active", "days").row(0) == (
        47,
        2,
        1,
        2,
        31,
    )
    assert out["per_meter_day"].item() == 47 / 62
    assert out["reporting"].item() == 1.0


def test_coverage_counts_only_the_days_inside_the_period() -> None:
    period = date(2026, 3, 10), date(2026, 3, 14)
    out = coverage(readings(daily("A", period[0], 5)), *period).collect()

    assert out.select("days", "per_meter_day").row(0) == (5, 1.0)


def test_fleet_leaves_the_edges_of_the_period_empty() -> None:
    # A in March and April, B from April, C only in March.
    rows = (
        daily("A", MARCH, 31) + daily("A", APRIL, 30) + daily("B", APRIL, 30) + daily("C", MARCH, 3)
    )
    out = fleet(readings(rows)).collect()

    assert out.select("month", "active", "new", "removed").rows() == [
        (MARCH, 2, None, 1),  # every meter is "new" in the first month: left empty
        (APRIL, 2, 1, None),  # every meter still active is "last seen" in the last month
    ]


def tables() -> dict[str, pl.DataFrame]:
    rows = daily("A", MARCH, 31) + daily("A", APRIL, 30) + daily("B", APRIL, 30)
    lf = readings(rows)
    return {
        "coverage": coverage(lf, MARCH, date(2026, 4, 30)).collect(),
        "fleet": fleet(lf).collect(),
        "cleaning": pl.DataFrame({"reading_type": [MID], "reason": ["negative"], "rejected": [3]}),
        "summary": pl.DataFrame(
            {
                "measure": ["period", "computed", "clean index readings"],
                "value": ["2026-03-01 to 2026-04-30", "2026-11-14 12:00", "91"],
            }
        ),
        "consistency": pl.DataFrame(
            {
                "month": [MARCH, APRIL],
                "check": ["Li <= daily", "Li <= daily"],
                "days": [100, 300],
                "share": [1.0, 0.99],
            }
        ),
    }


def test_markdown_shows_aggregates_and_never_a_meter() -> None:
    text = markdown(tables(), figures="data_quality")

    assert "# Data quality" in text
    assert "![Readings per active meter and day](data_quality/coverage.svg)" in text
    assert "99.25" in text  # the checks weighted by days: (100 x 1.0 + 300 x 0.99) / 400
    for meter in ("| A ", "| B ", '"A"', '"B"'):
        assert meter not in text


def test_tables_round_trip_through_csv(tmp_path: Path) -> None:
    written = tables()
    write(written, tmp_path)
    back = read(tmp_path)

    assert set(back) == set(TABLES)
    for name in TABLES:
        assert back[name].height == written[name].height
    assert back["coverage"]["month"].dtype == pl.Date
