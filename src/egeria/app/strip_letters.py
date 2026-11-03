"""Write the Aset letters workbook without personal data.

    uv run python -m egeria.app.strip_letters <workbook.xlsx> <output_dir>

Writes `letters.parquet` and `leak_reports.parquet` and prints only row counts, never values.
"""

import sys
from pathlib import Path

from egeria.adapters.aset_letters import load_leak_reports, load_letters


def main(argv: list[str]) -> None:
    if len(argv) != 2:
        raise SystemExit(__doc__)
    workbook, output = Path(argv[0]), Path(argv[1])
    output.mkdir(parents=True, exist_ok=True)
    letters = load_letters(workbook)
    leak_reports = load_leak_reports(workbook)
    letters.write_parquet(output / "letters.parquet")
    leak_reports.write_parquet(output / "leak_reports.parquet")
    print(f"letters: {letters.height} rows, leak reports: {leak_reports.height} rows")


if __name__ == "__main__":
    main(sys.argv[1:])
