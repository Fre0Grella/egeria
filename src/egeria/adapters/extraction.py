"""Smart Metering historical extraction: one Parquet file per month, `letture_YYYY-MM.parquet`.

The files keep the supplier's columns and values unchanged. Timestamps are Italian local time
without an offset; the repeated hour at the October clock change is read as its first occurrence.
Smart Metering fills each day's L1 from the L2-L4 copies of later packets, so the slot that
carried a midnight index is unknown here.
"""

from datetime import date, datetime, time, timedelta
from pathlib import Path

import dataframely as dy
import polars as pl

from egeria.core.readings import TIME_ZONE, Readings, ReadingType

READING_TYPES = {
    "LETTURA ATTUALE": ReadingType.CURRENT,
    "LETTURA STORICA L1": ReadingType.MIDNIGHT,
    "LETTURA INTERVALLO": ReadingType.NIGHT_INTERVAL,
    "PORTATA MINIMA": ReadingType.MIN_FLOW,
}


class ExtractionReadings(dy.Schema):
    """Columns of the extraction files, as delivered."""

    DATA = dy.Datetime(nullable=False)
    MATRICOLA = dy.String(nullable=False, min_length=1)
    VALORE = dy.Float64(nullable=False)
    TIPOLOGIA = dy.Enum(list(READING_TYPES), nullable=False)
    SERIALE = dy.String(nullable=False, min_length=1)


def month_files(root: Path, start: date, end: date) -> list[Path]:
    """Files covering `start`..`end` (inclusive); raises if one is missing."""
    if end < start:
        raise ValueError(f"end {end} is before start {start}")
    files: list[Path] = []
    year, month = start.year, start.month
    while (year, month) <= (end.year, end.month):
        path = root / f"letture_{year:04d}-{month:02d}.parquet"
        if not path.is_file():
            raise FileNotFoundError(path)
        files.append(path)
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    return files


def load_readings(root: Path, start: date, end: date) -> dy.LazyFrame[Readings]:
    """Readings measured from `start` to `end` (inclusive, local dates), validated lazily."""
    raw = pl.scan_parquet(month_files(root, start, end)).filter(
        pl.col("DATA").is_between(
            datetime.combine(start, time()),
            datetime.combine(end + timedelta(days=1), time()),
            closed="left",
        )
    )
    raw = ExtractionReadings.validate(raw, cast=True)
    measured_at = pl.col("DATA").dt.replace_time_zone(
        TIME_ZONE, ambiguous="earliest", non_existent="raise"
    )
    # Current readings and minimum flow are measured when the packet is sent.
    sent_with_packet = pl.col("TIPOLOGIA").is_in(["LETTURA ATTUALE", "PORTATA MINIMA"])
    canonical = raw.select(
        meter_id=pl.col("MATRICOLA"),
        device_serial=pl.col("SERIALE"),
        reading_type=pl.col("TIPOLOGIA").replace_strict(
            {raw_type: t.value for raw_type, t in READING_TYPES.items()}, return_dtype=pl.String
        ),
        measured_at=measured_at,
        value=pl.col("VALORE"),
        midnight_slot=pl.lit(None, dtype=pl.String),
        transmitted_at=pl.when(sent_with_packet).then(measured_at),
    )
    return Readings.validate(canonical, cast=True)
