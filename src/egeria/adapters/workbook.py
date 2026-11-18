"""Read Aset's Excel exports through an allow-list of columns.

The exports hold names, addresses and phone numbers. Only the listed columns are read, so a personal
column never enters a data frame, and a new or renamed column is left out until it is reviewed.
"""

from collections.abc import Iterator, Mapping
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
