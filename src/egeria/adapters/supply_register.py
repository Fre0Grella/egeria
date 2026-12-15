"""Aset's register of active water supplies: one row per meter, with its customer's contract.

The register holds customers' names, addresses and coordinates: only the columns below are read
(`workbook.allowed_rows`), and only what the detector uses is kept (design: detector.md, Cold
start).
"""

from pathlib import Path

import dataframely as dy
import polars as pl

from egeria.adapters.workbook import allowed_rows, cell_date, cell_int, cell_text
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


def load_meter_profiles(path: Path) -> dy.DataFrame[MeterProfile]:
    """One profile per meter; rows without a meter id are dropped."""
    records = [
        {
            "meter_id": cell_text(row["meter_id"]),
            "customer_type": cell_text(row["customer_type"]),
            "people": cell_int(row["people"]),
            "contract_start": cell_date(row["contract_start"]),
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
