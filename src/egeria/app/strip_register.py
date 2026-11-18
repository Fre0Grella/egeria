"""Write Aset's supply register without personal data.

    uv run python -m egeria.app.strip_register <register.xlsx> <output_dir>

Writes `meters.parquet` (`MeterProfile`) and prints only counts, never values.
"""

import sys
from pathlib import Path

import polars as pl

from egeria.adapters.supply_register import load_meter_profiles


def main(argv: list[str]) -> None:
    if len(argv) != 2:
        raise SystemExit(__doc__)
    register, output = Path(argv[0]), Path(argv[1])
    output.mkdir(parents=True, exist_ok=True)
    meters = load_meter_profiles(register)
    meters.write_parquet(output / "meters.parquet")
    known = meters.select(pl.all().exclude("meter_id").is_not_null().sum()).row(0, named=True)
    print(f"meters: {meters.height} rows; known: {known}")


if __name__ == "__main__":
    main(sys.argv[1:])
