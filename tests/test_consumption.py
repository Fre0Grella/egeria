from datetime import date, datetime, timedelta

import dataframely as dy
import polars as pl
from hypothesis import given, settings
from hypothesis import strategies as st

from egeria.core.consumption import daily_consumption, midnight_index
from egeria.core.readings import TIME_ZONE, Readings

# (meter, serial, type, local time, value in m³)
Row = tuple[str, str, str, datetime, float]
MID, CUR = "midnight_reading", "current_reading"


def readings(rows: list[Row]) -> dy.LazyFrame[Readings]:
    frame = pl.LazyFrame(
        rows,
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


def midnights(values: list[float | None], meter: str = "A", serial: str = "S") -> list[Row]:
    """One midnight per day from 2026-03-01; None leaves the day out."""
    start = datetime(2026, 3, 1)
    return [
        (meter, serial, MID, start + timedelta(days=i), v)
        for i, v in enumerate(values)
        if v is not None
    ]


def run(rows: list[Row]) -> tuple[pl.DataFrame, pl.DataFrame, pl.DataFrame]:
    index, rejected = midnight_index(readings(rows))
    return index.collect(), rejected.collect(), daily_consumption(index).collect()


def test_consumption_is_the_difference_of_midnights() -> None:
    _, rejected, daily = run(midnights([100.0, 100.235, 100.500]))

    assert rejected.is_empty()
    assert daily["consumption_l"].to_list() == [235, 265]
    assert daily["day"].to_list() == [date(2026, 3, 1), date(2026, 3, 2)]
    assert daily["spread_days"].to_list() == [1, 1]


def test_negative_midnight_is_rejected() -> None:
    index, rejected, _ = run(midnights([100.0, -0.17, 100.5]))

    assert rejected["reason"].cast(pl.String).to_list() == ["negative"]
    assert index.height == 2


def test_equal_copies_merge() -> None:
    index, rejected, _ = run(midnights([100.0, 100.2]) + midnights([None, 100.2]))

    assert rejected.is_empty()
    assert index["copies"].to_list() == [1, 2]


def test_conflicting_copies_are_settled_by_current_readings() -> None:
    rows = midnights([183.734, 183.819, 183.900]) + midnights([None, 9848.017])
    rows += [
        ("A", "S", CUR, datetime(2026, 3, 1, 19, 55), 183.819),
        ("A", "S", CUR, datetime(2026, 3, 2, 10, 50), 183.819),
    ]
    index, rejected, _ = run(rows)

    assert index["index_l"].to_list() == [183734, 183819, 183900]
    assert rejected.select("value", "reason").rows() == [(9848.017, "conflicting_copy")]


def test_unsettled_conflict_drops_the_midnight() -> None:
    _, rejected, daily = run(midnights([100.0, 100.2, 100.4]) + midnights([None, 100.3]))

    assert sorted(rejected["value"].to_list()) == [100.2, 100.3]
    assert daily["spread_days"].to_list() == [2, 2]
    assert daily["consumption_l"].sum() == 400


def test_serial_change_starts_a_new_segment() -> None:
    rows = midnights([100.0, 100.2]) + midnights([None, None, 5.0, 5.3], serial="T")
    index, _, daily = run(rows)

    assert index["segment"].to_list() == [0, 0, 1, 1]
    # No consumption across the change, between 2 and 3 March.
    assert daily.select("day", "consumption_l").rows() == [
        (date(2026, 3, 1), 200),
        (date(2026, 3, 3), 300),
    ]


def test_overlapping_serials_keep_the_one_that_continues() -> None:
    rows = midnights([100.0, 100.2, 100.4]) + midnights([None, 5.0, 5.2, 5.4], serial="T")
    index, rejected, _ = run(rows)

    assert index.filter(pl.col("day") == date(2026, 3, 2))["device_serial"].item() == "T"
    assert set(rejected["reason"].cast(pl.String)) == {"serial_overlap"}
    assert rejected.height == 2


def test_spike_and_dip_are_outliers() -> None:
    _, rejected, daily = run(midnights([100.0, 190.0, 100.4, 100.6, 50.0, 100.9]))

    assert sorted(rejected["value"].to_list()) == [50.0, 190.0]
    assert daily["consumption_l"].sum() == 900


def test_persistent_drop_starts_a_new_segment() -> None:
    index, rejected, _ = run(midnights([100.0, 100.2, 3.0, 3.1, 3.3]))

    assert rejected.is_empty()
    assert index["segment"].to_list() == [0, 0, 1, 1, 1]


def test_small_decrease_is_kept() -> None:
    _, _, daily = run(midnights([100.0, 99.999, 100.2]))

    assert daily["consumption_l"].to_list() == [-1, 201]
    assert daily["decrease"].to_list() == [True, False]


def test_gap_total_is_spread_with_remainder_on_last_day() -> None:
    _, _, daily = run(midnights([100.0, None, None, 100.010]))

    assert daily["consumption_l"].to_list() == [3, 3, 4]
    assert daily["spread_days"].to_list() == [3, 3, 3]


def test_clock_change_days_last_23_and_25_hours() -> None:
    spring = [("A", "S", MID, datetime(2026, 3, 28 + i), 100.0 + i / 10) for i in range(3)]
    autumn = [("A", "S", MID, datetime(2026, 10, 24 + i), 200.0 + i / 10) for i in range(3)]
    _, _, daily = run(spring + autumn)

    hours = dict(daily.select("day", "day_hours").rows())
    assert hours[date(2026, 3, 29)] == 23
    assert hours[date(2026, 10, 25)] == 25
    assert hours[date(2026, 3, 28)] == 24


# Properties --------------------------------------------------------------------------------

increments = st.lists(st.integers(-5, 3000), min_size=2, max_size=40)
present = st.lists(st.booleans(), min_size=40, max_size=40)


def series(steps: list[int], keep: list[bool], meter: str = "A") -> list[Row]:
    """An index in litres; keep[i] False drops day i (never the first or last)."""
    index = 100_000 + pl.Series(steps).cum_sum()
    values: list[float | None] = [
        v / 1000 if keep[i] or i in (0, len(steps) - 1) else None for i, v in enumerate(index)
    ]
    return midnights(values, meter=meter)


@settings(max_examples=60, deadline=None)
@given(steps=increments, keep=present)
def test_consumption_is_conserved(steps: list[int], keep: list[bool]) -> None:
    index, rejected, daily = run(series(steps, keep))

    assert rejected.is_empty()
    first, last = index["index_l"][0], index["index_l"][-1]
    assert daily["consumption_l"].sum() == last - first
    assert daily.height == len(steps) - 1


@settings(max_examples=40, deadline=None)
@given(steps=increments, keep=present, resent=present)
def test_redundancy_does_not_change_the_result(
    steps: list[int], keep: list[bool], resent: list[bool]
) -> None:
    once = series(steps, keep)
    # Fixed redundancy resends every copy; variable redundancy resends only some.
    fixed = once + once + once
    variable = once + [row for row, again in zip(once, resent, strict=False) if again]

    expected = run(once)[2]
    assert run(fixed)[2].equals(expected)
    assert run(variable)[2].equals(expected)


@settings(max_examples=30, deadline=None)
@given(a=increments, b=increments, keep=present)
def test_meters_are_independent(a: list[int], b: list[int], keep: list[bool]) -> None:
    alone = run(series(a, keep, meter="A"))[2]
    together = run(series(a, keep, meter="A") + series(b, keep, meter="B"))[2]

    assert together.filter(pl.col("meter_id") == "A").equals(alone)


jumpy = st.lists(
    st.one_of(st.integers(-5, 3000), st.integers(-60_000, 60_000)), min_size=3, max_size=40
)


def settled_until(rows: list[Row]) -> date:
    """Consumption before the second-to-last valid midnight cannot change with later data."""
    days = sorted({r[3].date() for r in rows if r[4] >= 0})
    return days[-2] if len(days) >= 2 else days[0]


def test_open_gap_is_provisional() -> None:
    rows = midnights([100.0, 100.1, None, None, 100.5])
    early = [r for r in rows if r[3] <= datetime(2026, 3, 3)]

    assert settled_until(early) == date(2026, 3, 1)
    assert run(early)[2]["day"].to_list() == [date(2026, 3, 1)]


@settings(max_examples=100, deadline=None)
@given(steps=jumpy, keep=present, cut=st.integers(1, 39))
def test_no_lookahead(steps: list[int], keep: list[bool], cut: int) -> None:
    rows = series(steps, keep)
    last = datetime(2026, 3, 1) + timedelta(days=min(cut, len(steps) - 1))
    early_rows = [r for r in rows if r[3] <= last]
    full, early = run(rows)[2], run(early_rows)[2]

    settled = pl.col("day") < settled_until(early_rows)
    assert early.filter(settled).equals(full.filter(settled))
