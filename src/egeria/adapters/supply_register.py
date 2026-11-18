"""Aset's register of active water supplies: one row per meter, with its customer's contract.

The register holds customers' names, addresses and coordinates: only the columns below are read
(`workbook.allowed_rows`), and only what the detector uses is kept (design: detector.md, Cold
start).
"""

from datetime import date, datetime
from pathlib import Path

import dataframely as dy
import polars as pl

from egeria.adapters.workbook import allowed_rows
from egeria.core.detector import MeterProfile

# The sheet name as Dynamics exports it, cut at 30 characters.
REGISTER_SHEET = "Forniture idrico - con dati..."

# Source column -> canonical column. Everything else is dropped.
REGISTER_COLUMNS = {
    "Misuratore": "meter_id",
    "Tipologia utilizzo": "customer_type",
    "Componenti nucleo familiare": "people",
    "Data inizio": "contract_start",
}


def _text(value: object) -> str | None:
    text = None if value is None else str(value).strip()
    return text or None


def _day(value: object) -> date | None:
    return value.date() if isinstance(value, datetime) else None


def load_meter_profiles(path: Path) -> dy.DataFrame[MeterProfile]:
    """One profile per meter; rows without a meter id are dropped."""
    records = [
        {
            "meter_id": _text(row["meter_id"]),
            "customer_type": _text(row["customer_type"]),
            "people": None if row["people"] is None else int(str(row["people"])),
            "contract_start": _day(row["contract_start"]),
        }
        for row in allowed_rows(path, REGISTER_SHEET, REGISTER_COLUMNS)
    ]
    frame = pl.DataFrame(
        records,
        schema={
            "meter_id": pl.String,
            "customer_type": pl.String,
            "people": pl.Int16,
            "contract_start": pl.Date,
        },
    ).filter(pl.col("meter_id").is_not_null())
    return MeterProfile.validate(frame, cast=True)
