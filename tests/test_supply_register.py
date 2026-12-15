from collections.abc import Sequence
from datetime import date, datetime
from pathlib import Path

import polars as pl
import pytest
from openpyxl import Workbook

from egeria.adapters.supply_register import REGISTER_SHEET, load_meter_profiles
from egeria.app.strip_register import main

HEADER = [
    "(Non modificare) Contratto di fornitura", "Codice fornitura", "Cliente", "POD",
    "Tipologia utilizzo", "Comune (POD) (POD)", "Via (POD) (POD)", "Civico (POD) (POD)",
    "Data inizio", "Data fine", "Misuratore", "Latitudine (POD) (POD)",
    "Longitudine (POD) (POD)", "Consumo stimato annuale", "Componenti nucleo familiare",
]  # fmt: skip
Row = list[str | datetime | float | int | None]
ROWS: list[Row] = [
    ["c-1", "S1", "MARIO ROSSI", "IT001", "Domestico residente", "FANO", "VIA ROMA", "7",
     datetime(2024, 5, 2), None, " 2230008044 ", 43.84, 13.01, 120, 3],
    ["c-2", "S2", "BAR CENTRALE SRL", "IT002", "Uso artigianale e commerciale", "FANO",
     "VIA VERDI", "9", datetime(2019, 1, 1), None, "XYZ123", 43.85, 13.02, 300, None],
    ["c-3", "S3", "LUCIA BIANCHI", "IT003", "Domestico residente", "FANO", "VIA NERI", "1",
     datetime(2020, 1, 1), None, "", 43.86, 13.03, 80, 1],
]  # fmt: skip
SECRETS = {"MARIO ROSSI", "BAR CENTRALE", "LUCIA BIANCHI", "VIA ROMA", "VIA VERDI", "43.84", "IT0"}


def register(path: Path, rows: Sequence[Row] = ROWS) -> Path:
    wb = Workbook()
    sheet = wb.active
    assert sheet is not None
    sheet.title = REGISTER_SHEET
    sheet.append(HEADER)
    for row in rows:
        sheet.append(row)
    wb.save(path)
    return path


def test_profiles_keep_only_the_detector_columns(tmp_path: Path) -> None:
    meters = load_meter_profiles(register(tmp_path / "r.xlsx"))

    assert meters.columns == ["meter_id", "customer_type", "people", "contract_start"]
    assert meters.sort("meter_id").rows() == [
        ("2230008044", "Domestico residente", 3, date(2024, 5, 2)),
        ("XYZ123", "Uso artigianale e commerciale", None, date(2019, 1, 1)),
    ]  # the meter id is trimmed; the row without one is dropped


def test_written_file_and_output_contain_no_personal_data(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    main([str(register(tmp_path / "r.xlsx")), str(tmp_path / "out")])

    printed = capsys.readouterr().out
    cells = pl.read_parquet(tmp_path / "out" / "meters.parquet").cast(pl.String).unpivot()["value"]
    assert not any(secret in str(cell) for cell in cells for secret in SECRETS)
    assert not any(secret in printed for secret in SECRETS)
    assert "2230008044" not in printed


def test_a_meter_listed_twice_fails(tmp_path: Path) -> None:
    with pytest.raises(Exception, match="primary_key"):
        load_meter_profiles(register(tmp_path / "r.xlsx", [*ROWS, ROWS[0]]))


def test_a_contract_start_that_is_not_a_date_fails(tmp_path: Path) -> None:
    row = [*ROWS[0]]
    row[HEADER.index("Data inizio")] = "02/05/2024"

    with pytest.raises(ValueError, match="expected a date"):
        load_meter_profiles(register(tmp_path / "r.xlsx", [row]))


def test_missing_expected_column_fails(tmp_path: Path) -> None:
    wb = Workbook()
    sheet = wb.active
    assert sheet is not None
    sheet.title = REGISTER_SHEET
    sheet.append(["Misuratore", "Tipologia utilizzo"])
    wb.save(tmp_path / "r.xlsx")

    with pytest.raises(KeyError, match="Data inizio"):
        load_meter_profiles(tmp_path / "r.xlsx")
