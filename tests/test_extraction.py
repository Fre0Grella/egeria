import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path

import dataframely as dy
import polars as pl
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from egeria.adapters.extraction import READING_TYPES, count_readings, load_readings, month_files
from egeria.core.readings import Readings

Row = tuple[datetime, str, float, str, str]


def write_month(root: Path, month: str, rows: list[Row]) -> None:
    pl.DataFrame(
        rows,
        schema={
            "DATA": pl.Datetime("us"),
            "MATRICOLA": pl.String,
            "VALORE": pl.Float64,
            "TIPOLOGIA": pl.String,
            "SERIALE": pl.String,
        },
        orient="row",
    ).write_parquet(root / f"letture_{month}.parquet")


def test_maps_columns_and_types_to_canonical(tmp_path: Path) -> None:
    write_month(
        tmp_path,
        "2026-09",
        [
            (datetime(2026, 9, 1, 0, 0), "0012345", 100.123, "LETTURA STORICA L1", "S1"),
            (datetime(2026, 9, 1, 5, 0), "DM25003224", 12.0, "LETTURA INTERVALLO", "S2"),
            (datetime(2026, 9, 1, 7, 31, 12), "0012345", 100.2, "LETTURA ATTUALE", "S1"),
            (datetime(2026, 9, 1, 7, 31, 12), "0012345", 0.0, "PORTATA MINIMA", "S1"),
        ],
    )
    df = load_readings(tmp_path, date(2026, 9, 1), date(2026, 9, 1)).collect()

    assert df["meter_id"].to_list() == ["0012345", "DM25003224", "0012345", "0012345"]
    assert df["reading_type"].cast(pl.String).to_list() == [
        "midnight_reading",
        "night_interval",
        "current_reading",
        "min_flow",
    ]
    assert df["value"].to_list() == [100.123, 12.0, 100.2, 0.0]


def test_timestamps_are_rome_local_time(tmp_path: Path) -> None:
    write_month(
        tmp_path,
        "2026-07",
        [(datetime(2026, 7, 1, 0, 0), "1", 1.0, "LETTURA STORICA L1", "S")],
    )
    df = load_readings(tmp_path, date(2026, 7, 1), date(2026, 7, 1)).collect()
    assert df["measured_at"].dtype == pl.Datetime("us", "Europe/Rome")
    utc = df.select(pl.col("measured_at").dt.convert_time_zone("UTC").dt.replace_time_zone(None))
    assert utc.item() == datetime(2026, 6, 30, 22, 0)


def test_repeated_october_hour_is_its_first_occurrence(tmp_path: Path) -> None:
    write_month(
        tmp_path,
        "2025-10",
        [(datetime(2025, 10, 26, 2, 30), "1", 1.0, "LETTURA ATTUALE", "S")],
    )
    df = load_readings(tmp_path, date(2025, 10, 26), date(2025, 10, 26)).collect()
    offset = df.select(pl.col("measured_at").dt.base_utc_offset()).item()
    assert offset + df.select(pl.col("measured_at").dt.dst_offset()).item() == timedelta(hours=2)


def test_count_readings_counts_whole_months_of_the_period(tmp_path: Path) -> None:
    rows: list[Row] = [
        (datetime(2026, 8, 31, 0, 0), "1", 1.0, "LETTURA STORICA L1", "S"),
        (datetime(2026, 9, 1, 0, 0), "1", 2.0, "LETTURA STORICA L1", "S"),
        (datetime(2026, 9, 30, 23, 59), "1", 3.0, "LETTURA ATTUALE", "S"),
    ]
    write_month(tmp_path, "2026-08", rows[:1])
    write_month(tmp_path, "2026-09", rows[1:])

    assert count_readings(tmp_path, date(2026, 8, 1), date(2026, 9, 30)) == 3
    # An upper bound: a period inside September still counts all of September.
    assert count_readings(tmp_path, date(2026, 9, 2), date(2026, 9, 3)) == 2


def test_period_is_inclusive_and_reads_only_its_months(tmp_path: Path) -> None:
    rows: list[Row] = [
        (datetime(2026, 8, 31, 0, 0), "1", 1.0, "LETTURA STORICA L1", "S"),
        (datetime(2026, 9, 1, 0, 0), "1", 2.0, "LETTURA STORICA L1", "S"),
        (datetime(2026, 9, 30, 23, 59), "1", 3.0, "LETTURA ATTUALE", "S"),
    ]
    write_month(tmp_path, "2026-08", rows[:1])
    write_month(tmp_path, "2026-09", rows[1:])

    df = load_readings(tmp_path, date(2026, 9, 1), date(2026, 9, 30)).collect()

    assert df["value"].to_list() == [2.0, 3.0]
    assert month_files(tmp_path, date(2026, 9, 1), date(2026, 9, 30)) == [
        tmp_path / "letture_2026-09.parquet"
    ]


def test_missing_month_inside_the_period_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        month_files(tmp_path, date(2026, 9, 1), date(2026, 9, 2))


@pytest.mark.parametrize(
    "row",
    [
        (datetime(2026, 9, 1), "1", 1.0, "LETTURA STORICA L2", "S"),  # unknown type
        (datetime(2026, 9, 1), "", 1.0, "LETTURA STORICA L1", "S"),  # empty meter id
    ],
)
def test_invalid_rows_fail_validation(tmp_path: Path, row: Row) -> None:
    write_month(tmp_path, "2026-09", [row])
    with pytest.raises(Exception):  # noqa: B017 - dataframely and polars raise different types
        load_readings(tmp_path, date(2026, 9, 1), date(2026, 9, 1)).collect()


# Hour 2 is avoided: it does not exist on the March clock-change days.
local_times = st.datetimes(datetime(2024, 1, 1), datetime(2024, 12, 31, 23, 59)).filter(
    lambda t: t.hour != 2
)
rows_strategy = st.lists(
    st.tuples(
        local_times,
        st.text("0123456789ABDM", min_size=1, max_size=12),
        st.floats(-1e6, 1e6, allow_nan=False),
        st.sampled_from(list(READING_TYPES)),
        st.text("0123456789", min_size=1, max_size=8),
    ),
    max_size=30,
)


@settings(max_examples=50, deadline=None)
@given(rows=rows_strategy)
def test_loading_keeps_every_row_and_value(rows: list[Row]) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        for month in range(1, 13):
            in_month = [r for r in rows if r[0].month == month]
            write_month(root, f"2024-{month:02d}", in_month)
        df: dy.DataFrame[Readings] = load_readings(
            root, date(2024, 1, 1), date(2024, 12, 31)
        ).collect()

    assert df.height == len(rows)
    assert sorted(df["value"].to_list()) == sorted(r[2] for r in rows)
    assert sorted(df["meter_id"].to_list()) == sorted(r[1] for r in rows)
