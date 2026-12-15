"""Aset letters workbook: letters for anomalous consumption and the leaks found after them.

The workbook holds names, addresses and phone numbers: columns are read through the allow-lists
below (`workbook.allowed_rows`).
"""

from collections.abc import Iterator
from pathlib import Path

import dataframely as dy
import polars as pl

from egeria.adapters.workbook import allowed_rows, cell_date, cell_int, cell_text

LETTERS_SHEET = "Dati"
LEAK_REPORTS_SHEET = "Dati senza duplicati"

# Source column -> canonical column. Everything else in the sheets is dropped, including the
# unnamed first column (the date as a number, for sorting), Giorno/Mese/Anno (derived from Data) and
# the empty "richiesta perdita occulta" and "Ottenuto rimborso" columns.
LETTER_COLUMNS = {
    "Data": "sent_on",
    "Codice fornitura": "supply_code",
    "Comune (POD) (POD)": "municipality",
    "Matricola": "meter_id",
}
LEAK_REPORT_COLUMNS = {
    **LETTER_COLUMNS,
    "Inizio consumo": "leak_start",
    "RIPARATA": "repaired",
    "TIPO DI ROTTURA": "break_type",
    "V inizio perdita": "index_at_start_m3",
    "V fine perdita": "index_at_end_m3",
    "Perdita in mc (escluso consumo medio)": "leak_volume_m3",
}


class Letters(dy.Schema):
    """One row per letter sent, reminders included."""

    sent_on = dy.Date(nullable=False)
    supply_code = dy.String(nullable=True)
    municipality = dy.String(nullable=True)
    meter_id = dy.String(nullable=True, min_length=1)


class LeakReports(Letters):
    """One row per reported meter, with what Aset found. Labels are kept as delivered."""

    leak_start = dy.Date(nullable=True)
    # A repair date or a free-form status; parsed when labels are built (#16).
    repaired = dy.String(nullable=True)
    break_type = dy.String(nullable=True)
    index_at_start_m3 = dy.Int64(nullable=True)
    index_at_end_m3 = dy.Int64(nullable=True)
    leak_volume_m3 = dy.Int64(nullable=True)


def _frame(rows: Iterator[dict[str, object]], dates: set[str], integers: set[str]) -> pl.DataFrame:
    def convert(name: str, value: object) -> object:
        if name in dates:
            return cell_date(value)
        if name in integers:
            return cell_int(value)
        return cell_text(value)

    records = [{name: convert(name, value) for name, value in row.items()} for row in rows]
    return pl.DataFrame(records, infer_schema_length=None)


def load_letters(path: Path) -> dy.DataFrame[Letters]:
    frame = _frame(allowed_rows(path, LETTERS_SHEET, LETTER_COLUMNS), {"sent_on"}, set())
    return Letters.validate(frame, cast=True)


def load_leak_reports(path: Path) -> dy.DataFrame[LeakReports]:
    frame = _frame(
        allowed_rows(path, LEAK_REPORTS_SHEET, LEAK_REPORT_COLUMNS),
        {"sent_on", "leak_start"},
        {"index_at_start_m3", "index_at_end_m3", "leak_volume_m3"},
    )
    return LeakReports.validate(frame, cast=True)
