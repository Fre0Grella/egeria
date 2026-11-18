from collections.abc import Sequence
from datetime import date, datetime, time, timedelta
from itertools import pairwise

import dataframely as dy
import polars as pl
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from egeria.core.consumption import (
    batches_for,
    daily_consumption,
    daily_min_flow,
    index_series,
    interval_flow,
    midnight_index,
    night_interval,
)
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


def midnights(values: Sequence[float | None], meter: str = "A", serial: str = "S") -> list[Row]:
    """One midnight per day from 2026-03-01; None leaves the day out."""
    start = datetime(2026, 3, 1)
    return [
        (meter, serial, MID, start + timedelta(days=i), v)
        for i, v in enumerate(values)
        if v is not None
    ]


def day(i: int, hour: int = 0, minute: int = 0, start: datetime = datetime(2026, 3, 1)) -> datetime:
    return start + timedelta(days=i, hours=hour, minutes=minute)


def currents(
    points: list[tuple[datetime, float]], meter: str = "A", serial: str = "S"
) -> list[Row]:
    return [(meter, serial, CUR, at, v) for at, v in points]


def run(rows: list[Row]) -> tuple[pl.DataFrame, pl.DataFrame, pl.DataFrame]:
    series, rejected = index_series(readings(rows))
    index = midnight_index(series)
    return index.collect(), rejected.collect(), daily_consumption(index).collect()


def rejections(rejected: pl.DataFrame) -> list[tuple[str, float, str]]:
    """(reading type, value, reason), sorted."""
    return sorted(
        rejected.select(
            pl.col("reading_type").cast(pl.String), "value", pl.col("reason").cast(pl.String)
        ).rows()
    )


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


# Drops (docs/design/consumption.md, Drops) ------------------------------------------------


def test_midnight_dip_with_current_readings_rejects_only_the_dip() -> None:
    # 100.080 is 70 l below the current reading before it. Removing it costs one reading; calling
    # the readings before it a spike would cost two (100.150 and 100.100).
    rows = midnights([100.000, 100.100, 100.080, 100.300])
    rows += currents([(day(1, 12), 100.150), (day(2, 12), 100.200)])
    _, rejected, daily = run(rows)

    assert rejections(rejected) == [("midnight_reading", 100.08, "outlier")]
    assert daily["consumption_l"].to_list() == [100, 100, 100]


def test_lone_midnight_dip_is_ambiguous() -> None:
    # Without current readings, removing 100.100 or 100.080 costs one reading each.
    _, rejected, daily = run(midnights([100.000, 100.100, 100.080, 100.300]))

    assert rejections(rejected) == [
        ("midnight_reading", 100.08, "ambiguous"),
        ("midnight_reading", 100.1, "ambiguous"),
    ]
    assert daily["consumption_l"].to_list() == [100, 100, 100]


def test_dip_on_a_current_reading_is_rejected() -> None:
    rows = midnights([100.000, 100.200]) + currents([(day(0, 12), 99.900)])
    _, rejected, daily = run(rows)

    assert rejections(rejected) == [("current_reading", 99.9, "outlier")]
    assert daily["consumption_l"].to_list() == [200]


def test_tie_between_current_and_midnight_rejects_the_current() -> None:
    # Spike fix: reject the current 100.100. Dip fix: reject the midnight 100.030. One each.
    rows = midnights([100.000, 100.030, 100.200])
    rows += currents([(day(0, 12), 100.100), (day(1, 12), 100.150)])
    index, rejected, _ = run(rows)

    assert rejections(rejected) == [("current_reading", 100.1, "outlier")]
    assert index["index_l"].to_list() == [100000, 100030, 100200]


def test_readings_of_one_dip_are_rejected_together() -> None:
    _, rejected, daily = run(midnights([100.0, 100.1, 100.2, 60.0, 60.1, 60.2, 100.6, 100.7]))

    assert rejections(rejected) == [
        ("midnight_reading", 60.0, "outlier"),
        ("midnight_reading", 60.1, "outlier"),
        ("midnight_reading", 60.2, "outlier"),
    ]
    assert daily["consumption_l"].to_list() == [100, 100, 100, 100, 100, 100, 100]


@pytest.mark.parametrize("back_after_days", [7, 8])
def test_dip_must_come_back_within_7_days(back_after_days: int) -> None:
    low = [60.0 + i / 10 for i in range(back_after_days)]
    index, rejected, _ = run(midnights([100.0, 100.1, *low, 100.9, 101.0]))

    assert index["segment"].n_unique() == 1
    if back_after_days <= 7:  # a dip: its readings go
        assert set(rejected["reason"].cast(pl.String)) == {"outlier"}
        assert rejected.height == back_after_days
        assert not index["step"].any()
    else:  # still down after 7 days: a register step, nothing rejected, same segment
        assert rejected.is_empty()
        assert index.filter("step")["day"].to_list() == [date(2026, 3, 3)]


def test_small_persistent_drop_is_kept_as_a_decrease() -> None:
    # An idle meter: flat for a week, then 30 l lower for good. No reading of the week before is
    # low enough to call the flat week a spike.
    values = [100.100] * 8 + [100.070 + i / 1000 for i in range(9)]
    index, rejected, daily = run(midnights(values))

    assert rejected.is_empty()
    assert index["segment"].n_unique() == 1
    assert daily.filter(pl.col("decrease")).select("day", "consumption_l").rows() == [
        (date(2026, 3, 8), -30)
    ]


def test_large_persistent_drop_is_a_step_in_the_same_segment() -> None:
    index, rejected, daily = run(midnights([100.0, 100.2] + [3.0 + i / 10 for i in range(9)]))

    assert rejected.is_empty()
    assert index["segment"].to_list() == [0] * 11
    # The value is kept as read; the day holding the drop is marked, the others are not.
    assert daily.filter("step").select("day", "consumption_l", "decrease").rows() == [
        (date(2026, 3, 2), -97_200, True)
    ]
    assert daily["consumption_l"].sum() == 3_800 - 100_000


# Register steps (rises) ---------------------------------------------------------------------


def with_noon_currents(values: list[float]) -> list[Row]:
    """Midnights of `values` and, each day, a current reading at noon halfway to the next one."""
    rows = midnights(values)
    rows += currents([(day(i, 12), (a + b) / 2) for i, (a, b) in enumerate(pairwise(values))])
    return rows


def test_isolated_jump_is_a_step_and_the_series_goes_on() -> None:
    # 100 l a day; the register jumps by 3,000 m3 between midnight and noon of day 5.
    values = [100.0 + i / 10 + (3_000 if i >= 6 else 0) for i in range(10)]
    rows = midnights(values) + currents(
        [(day(i, 12), 100.05 + i / 10 + (3_000 if i >= 5 else 0)) for i in range(9)]
    )
    index, rejected, daily = run(rows)
    flow = flows(rows)

    assert rejected.is_empty()
    assert index["segment"].n_unique() == 1
    assert daily.filter("step")["day"].to_list() == [date(2026, 3, 6)]
    stepped = flow.filter("step").select(local("start"), local("end"))
    assert stepped.rows() == [(day(4, 12), day(5, 12))]
    assert not flow.filter(~pl.col("step"))["flow_l_h"].gt(10).any()


def test_sustained_high_flow_is_never_a_step() -> None:
    # A leak of 5 m3/h from day 4 on a 100 l/day meter, and a big meter at 10 m3/h throughout.
    leak = [100.0 + i / 10 + max(0, i - 4) * 120.0 for i in range(10)]
    big = [500.0 + i * 240.0 for i in range(10)]
    rows = with_noon_currents(leak) + [
        (m, s, kind, at, v) for (_, s, kind, at, v) in with_noon_currents(big) for m in ["B"]
    ]
    index, _, daily = run(rows)

    assert not index["step"].any()
    assert not daily["step"].any()
    assert not flows(rows)["step"].any()


def test_jump_under_the_domestic_maximum_flow_is_not_a_step() -> None:
    # +30 m3 between two midnights: 1.25 m3/h, possible for a domestic meter.
    values = [100.0 + i / 10 + (30 if i >= 5 else 0) for i in range(10)]
    _, _, daily = run(midnights(values))

    assert not daily["step"].any()


def test_step_inside_a_gap_marks_every_spread_day() -> None:
    values: list[float | None] = [100.0, 100.1, 100.2, None, None, 3_100.5, 3_100.6, 3_100.7]
    _, _, daily = run(midnights(values))

    assert daily.filter("step").select("day", "spread_days").rows() == [
        (date(2026, 3, 3), 3),
        (date(2026, 3, 4), 3),
        (date(2026, 3, 5), 3),
    ]


def test_readings_minutes_apart_do_not_make_a_step() -> None:
    # 60 l one minute after midnight: 3,600 l/h over a minute, but under an hour counts as an hour.
    rows = midnights([100.0 + i / 10 for i in range(6)])
    rows += currents([(day(3, 0, 1), 100.36)])
    index, _, daily = run(rows)

    assert not index["step"].any()
    assert not daily["step"].any()


def test_recent_drop_is_pending() -> None:
    index, rejected, _ = run(midnights([100.0, 100.2, 3.0, 3.1, 3.3]))

    assert index["index_l"].to_list() == [100000, 100200]
    assert rejections(rejected) == [
        ("midnight_reading", 3.0, "pending"),
        ("midnight_reading", 3.1, "pending"),
        ("midnight_reading", 3.3, "pending"),
    ]


def test_too_close_current_reading_is_skipped_before_the_drop_rule() -> None:
    rows = midnights([100.000, 100.200])
    rows += currents([(day(0, 10), 100.100), (day(0, 10, 3), 76.000)])
    _, rejected, daily = run(rows)

    assert rejections(rejected) == [("current_reading", 76.0, "too_close")]
    assert daily["consumption_l"].to_list() == [200]


def test_flag_needs_3_drops_in_90_days() -> None:
    # 100 l a day from 1 April (no clock change inside), with 1 m³ one-day dips on days 10, 20, 30.
    start = datetime(2026, 4, 1)
    dips = {10, 20, 30}
    rows = [
        ("A", "S", MID, day(i, start=start), 100 + i / 10 - (1.0 if i in dips else 0.0))
        for i in range(130)
    ]
    index, rejected, daily = run(rows)

    assert rejected.height == 3
    flagged = {(d - start.date()).days for d in index.filter("flagged")["day"]}
    # On from the third drop (day 30, itself rejected) until the first is 90 days old (day 100).
    assert flagged == set(range(31, 100))
    # Day D carries the flag at midnight D+1.
    daily_flagged = {(d - start.date()).days for d in daily.filter("flagged")["day"]}
    assert daily_flagged == set(range(29, 99))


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

    # Small decreases are kept. The only reading set aside is a drop above the tolerance at the end
    # of the data, which waits with every later reading for the days that decide it (PENDING).
    assert set(rejected["reason"].cast(pl.String)) <= {"pending"}
    if not rejected.is_empty():
        last_kept = index.select(pl.col("day").max()).item()
        assert rejected.select((pl.col("measured_at").dt.date() > last_kept).all()).item()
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


@settings(max_examples=30, deadline=None)
@given(
    meters=st.lists(st.tuples(jumpy, present), min_size=1, max_size=4),
    batches=st.integers(2, 6),
)
def test_batches_do_not_change_the_result(
    meters: list[tuple[list[int], list[bool]]], batches: int
) -> None:
    """Batches of meters (more batches than meters included) give the one-pass result."""
    rows = [row for i, (steps, keep) in enumerate(meters) for row in series(steps, keep, f"M{i}")]
    # One meter also changes transducer halfway, so batches carry several serials.
    rows += midnights([5.0, 5.1, 5.3], meter="M0", serial="T")

    def outputs(n: int) -> tuple[pl.DataFrame, list[tuple[str, float, str]]]:
        series_lf, rejected_lf = index_series(readings(rows), batches=n)
        return series_lf.collect(), rejections(rejected_lf.collect())

    one, many = outputs(1), outputs(batches)
    assert many[0].equals(one[0])
    assert many[1] == one[1]


GIB = 2**30


@pytest.mark.parametrize(
    ("readings_count", "available", "expected"),
    [
        (78_900_000, 64 * GIB, 1),  # a large machine runs the extraction in one pass
        (78_900_000, int(9.7 * GIB), 2),  # this laptop with its usual programs open
        (78_900_000, 4 * GIB, 3),
        (78_900_000, 2 * GIB, 6),
        (0, 4 * GIB, 1),
    ],
)
def test_batches_follow_the_memory_available(
    readings_count: int, available: int, expected: int
) -> None:
    # 80 bytes per reading against half the available memory.
    assert batches_for(readings_count, available) == expected


def test_batches_need_some_memory() -> None:
    with pytest.raises(ValueError, match="positive"):
        batches_for(1_000, 0)


def test_a_dedicated_machine_can_use_more_of_its_memory() -> None:
    laptop = int(9.7 * GIB)

    assert batches_for(78_900_000, laptop, share=0.9) == 1
    assert batches_for(78_900_000, laptop, share=0.25) == 3


@pytest.mark.parametrize("share", [0.0, -0.5, 1.5])
def test_memory_share_must_be_a_fraction(share: float) -> None:
    with pytest.raises(ValueError, match="share"):
        batches_for(1_000, 4 * GIB, share=share)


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

    # A spike fix may reject readings up to 7 days before a later drop (design: time and
    # availability), so only days more than 7 days before the end are final.
    settled = pl.col("day") < settled_until(early_rows) - timedelta(days=8)
    assert early.filter(settled).equals(full.filter(settled))


@settings(max_examples=60, deadline=None)
@given(
    steps=st.lists(st.integers(0, 60_000), min_size=2, max_size=30),
    noon=st.lists(st.integers(0, 100), min_size=30, max_size=30),
)
def test_a_series_that_never_goes_down_rejects_nothing(steps: list[int], noon: list[int]) -> None:
    """A leak only ever raises the index: no jump, however large, is rejected."""
    index = [100_000 + sum(steps[: i + 1]) for i in range(len(steps))]
    rows = midnights([v / 1000 for v in index])
    # A current reading at noon, anywhere between the two midnights around it.
    rows += currents(
        [
            (day(i, 12), (a + (b - a) * noon[i] // 100) / 1000)
            for i, (a, b) in enumerate(pairwise(index))
        ]
    )
    _, rejected, daily = run(rows)

    assert rejected.is_empty()
    assert daily["consumption_l"].sum() == index[-1] - index[0]


# Interval flow (#7) ------------------------------------------------------------------------


def flows(rows: list[Row]) -> pl.DataFrame:
    series, _ = index_series(readings(rows))
    return interval_flow(series).collect()


def local(column: str) -> pl.Expr:
    return pl.col(column).dt.replace_time_zone(None)


def test_interval_flow_on_irregular_intervals() -> None:
    rows = currents([(day(0, 6), 100.000), (day(0, 16), 100.050), (day(1, 4, 30), 100.075)])
    flow = flows(rows)

    assert flow.select(local("start"), local("end")).rows() == [
        (day(0, 6), day(0, 16)),
        (day(0, 16), day(1, 4, 30)),
    ]
    assert flow.select("litres", "hours", "flow_l_h").rows() == [(50, 10.0, 5.0), (25, 12.5, 2.0)]


def test_midnight_readings_do_not_split_intervals() -> None:
    rows = midnights([100.000, 100.200]) + currents([(day(0, 12), 100.100), (day(1, 12), 100.300)])
    flow = flows(rows)

    assert flow.select("litres", "hours").rows() == [(200, 24.0)]


def test_missing_readings_lengthen_the_interval() -> None:
    flow = flows(currents([(day(0, 12), 100.000), (day(3, 12), 100.600)]))

    assert flow.select("litres", "hours").rows() == [(600, 72.0)]
    assert flow["flow_l_h"].item() == pytest.approx(600 / 72)


def test_interval_runs_past_a_too_close_reading() -> None:
    rows = currents([(day(0, 10), 100.000), (day(0, 10, 3), 100.002), (day(0, 20), 100.050)])
    flow = flows(rows)

    assert flow.select(local("start"), local("end"), "litres").rows() == [
        (day(0, 10), day(0, 20), 50)
    ]


def test_interval_runs_past_a_rejected_dip() -> None:
    rows = currents([(day(0, 6), 100.000), (day(0, 12), 99.000), (day(0, 18), 100.060)])
    flow = flows(rows)

    assert flow.select("litres", "hours").rows() == [(60, 12.0)]


@pytest.mark.parametrize(
    ("start", "end", "hours"),
    [
        (datetime(2026, 3, 28, 22), datetime(2026, 3, 29, 4), 5.0),  # clocks go forward
        (datetime(2026, 10, 24, 22), datetime(2026, 10, 25, 4), 7.0),  # clocks go back
    ],
)
def test_hours_are_real_across_clock_changes(start: datetime, end: datetime, hours: float) -> None:
    flow = flows(currents([(start, 100.000), (end, 100.070)]))

    assert flow["hours"].item() == hours
    assert flow["flow_l_h"].item() == 70 / hours


def test_no_interval_across_a_serial_change() -> None:
    rows = currents([(day(0, 12), 100.000), (day(1, 12), 100.100)])
    rows += currents([(day(2, 12), 5.000), (day(3, 12), 5.200)], serial="T")
    flow = flows(rows)

    assert flow.select(local("start"), "litres").rows() == [(day(0, 12), 100), (day(2, 12), 200)]


def test_interval_carries_the_flag_at_its_end() -> None:
    # A current reading at noon, 100 l a day from 1 April, 1 m³ one-reading dips on days 10, 20, 30.
    start = datetime(2026, 4, 1)
    dips = {10, 20, 30}
    flow = flows(
        currents([(day(i, 12, start=start), 100 + i / 10 - (i in dips)) for i in range(40)])
    )

    flagged = {(e - start).days for e in flow.filter("flagged").select(local("end"))["end"]}
    # The flag is on from the third drop (day 30, itself rejected).
    assert flagged == set(range(31, 40))


@settings(max_examples=60, deadline=None)
@given(
    steps=st.lists(
        st.tuples(st.integers(60, 72 * 60), st.integers(0, 3000)), min_size=1, max_size=40
    )
)
def test_interval_flow_is_conserved(steps: list[tuple[int, int]]) -> None:
    """Litres and hours of the intervals add up to the span of the current readings."""
    at, litres, points = datetime(2026, 4, 1, 7), 100_000, [(datetime(2026, 4, 1, 7), 100.0)]
    for minutes, used in steps:
        at, litres = at + timedelta(minutes=minutes), litres + used
        points.append((at, litres / 1000))
    flow = flows(currents(points))

    assert flow.height == len(steps)
    assert flow["litres"].sum() == litres - 100_000
    assert flow["hours"].sum() == pytest.approx((at - points[0][0]).total_seconds() / 3600)


# Night interval and daily minimum flow (#8) ---------------------------------------------------

NIGHT, MIN_FLOW = "night_interval", "min_flow"


def nights(rows: list[Row]) -> tuple[pl.DataFrame, pl.DataFrame]:
    li, rejected = night_interval(readings(rows))
    return li.collect(), rejected.collect()


def night(on: date, litres: float, meter: str = "A") -> Row:
    return (meter, "S", NIGHT, datetime.combine(on, time(5)), litres)


def test_night_interval_is_one_value_per_day() -> None:
    li, rejected = nights([night(date(2026, 3, 1), 0.0), night(date(2026, 3, 2), 120.0)])

    assert rejected.is_empty()
    assert li.select("day", "litres", "window_hours", "implausible").rows() == [
        (date(2026, 3, 1), 0, 3, False),
        (date(2026, 3, 2), 120, 3, False),
    ]


@pytest.mark.parametrize(
    ("on", "hours"),
    [(date(2026, 3, 29), 2), (date(2026, 10, 25), 4), (date(2026, 6, 1), 3)],
)
def test_night_window_follows_clock_changes(on: date, hours: int) -> None:
    li, _ = nights([night(on, 10.0)])

    assert li["window_hours"].item() == hours


def test_overflowing_night_value_is_rejected() -> None:
    li, rejected = nights([night(date(2026, 3, 1), 32_768.0), night(date(2026, 3, 2), 32_767.0)])

    assert li["litres"].to_list() == [32_767]
    assert rejections(rejected) == [("night_interval", 32_768.0, "overflow")]


@pytest.mark.parametrize(
    ("on", "litres", "implausible"),
    [
        (date(2026, 6, 1), 9_375.0, False),  # 3 hours at 3,125 l/h
        (date(2026, 6, 1), 9_376.0, True),
        (date(2026, 10, 25), 12_000.0, False),  # a 4-hour night allows 12,500 l
        (date(2026, 3, 29), 7_000.0, True),  # a 2-hour night allows 6,250 l
    ],
)
def test_implausible_night_volume_follows_the_window(
    on: date, litres: float, implausible: bool
) -> None:
    li, _ = nights([night(on, litres)])

    assert li["implausible"].item() is implausible


def min_flows(rows: list[Row]) -> pl.DataFrame:
    return daily_min_flow(readings(rows)).collect().sort("meter_id", "day")


def test_daily_min_flow_is_the_lowest_reading_of_the_day() -> None:
    rows = [("A", "S", MIN_FLOW, day(0, h), v) for h, v in [(6, 12.0), (14, 3.0), (22, 5.0)]]
    rows += [("A", "S", MIN_FLOW, day(1, 6), 0.0)]

    assert min_flows(rows).select("day", "min_flow_l_h", "readings").rows() == [
        (date(2026, 3, 1), 3.0, 3),
        (date(2026, 3, 2), 0.0, 1),
    ]


def test_resent_copies_count_once_and_disagreeing_ones_join_the_minimum() -> None:
    rows = [("A", "S", MIN_FLOW, day(0, 6), v) for v in (8.0, 8.0, 2.0)]
    rows += [("A", "S", MIN_FLOW, day(0, 14), 5.0)]

    assert min_flows(rows).select("min_flow_l_h", "readings").rows() == [(2.0, 2)]


def test_min_flow_on_a_swap_day_is_over_both_serials() -> None:
    rows = [("A", "S", MIN_FLOW, day(0, 6), 4.0), ("A", "T", MIN_FLOW, day(0, 14), 0.0)]

    assert min_flows(rows).select("min_flow_l_h", "readings").rows() == [(0.0, 2)]
