"""Read Aset's Excel exports through an allow-list of columns.

The exports hold names, addresses and phone numbers. Only the listed columns are read, so a personal
column never enters a data frame, and a new or renamed column is left out until it is reviewed.
"""

from collections.abc import Iterator, Mapping
from datetime import date, datetime
from pathlib import Path

from openpyxl import load_workbook


def allowed_rows(path: Path, sheet: str, columns: Mapping[str, str]) -> Iterator[dict[str, object]]:
    """Rows of `sheet` as {canonical name: cell}, for the source columns in `columns` only."""
    workbook = load_workbook(path, read_only=True, data_only=True)
    try:
        cells = workbook[sheet].iter_rows(values_only=True)
        header = [str(h).strip() if h is not None else "" for h in next(cells)]
        missing = [c for c in columns if c not in header]
        if missing:
            raise KeyError(f"sheet {sheet!r} lacks columns {missing}")
        positions = {target: header.index(source) for source, target in columns.items()}
        for row in cells:
            if all(v is None for v in row):
                continue
            yield {target: row[i] for target, i in positions.items()}
    finally:
        workbook.close()


def cell_text(value: object) -> str | None:
    """A cell as trimmed text, a date as ISO text; empty is None."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date().isoformat()
    text = str(value).strip()
    return text or None


def cell_date(value: object) -> date | None:
    """A date cell; anything else but an empty cell fails instead of being dropped."""
    if isinstance(value, datetime):
        return value.date()
    if value is None:
        return None
    raise ValueError(f"expected a date, got {type(value).__name__}")


def cell_int(value: object) -> int | None:
    return None if value is None else int(str(value))
