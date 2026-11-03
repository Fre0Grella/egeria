from datetime import date, datetime
from pathlib import Path

import polars as pl
import pytest
from openpyxl import Workbook

from egeria.adapters.aset_letters import load_leak_reports, load_letters
from egeria.app.strip_letters import main

LETTER_HEADER = [
    None, "Giorno", "Mese", "Anno", "Data", "Codice fornitura", "Comune (POD) (POD)",
    "Via (POD) (POD)", "Numero civico (POD) (POD)", "Nominativo bolletta",
    "Indirizzo spedizione", "Civico bolletta", "CAP recapito", "Comune spedizione",
    "Provincia recapito", "Matricola", "Telefono",
]  # fmt: skip
LABEL_HEADER = [
    "Inizio consumo", "RIPARATA", "TIPO DI ROTTURA", "V inizio perdita", "V fine perdita",
    "Perdita in mc (escluso consumo medio)", "note", "richiesta perdita occulta",
    "Ottenuto rimborso", None, None, None,
]  # fmt: skip
PERSON = [
    1, 3, "marzo", 2026, datetime(2026, 3, 3), 12345, "FANO", "VIA ROMA", 7, "MARIO ROSSI",
    "VIA VERDI", 9, 61032, "FANO", "PU", 2230008044, 3331234567,
]  # fmt: skip
SECRETS = {"VIA ROMA", "MARIO ROSSI", "VIA VERDI", "3331234567", "chiamare il signor Rossi"}


def workbook(path: Path) -> Path:
    wb = Workbook()
    letters = wb.active
    assert letters is not None
    letters.title = "Dati"
    letters.append(LETTER_HEADER)
    letters.append(PERSON)
    letters.append([None] * len(LETTER_HEADER))  # empty rows are skipped
    reports = wb.create_sheet("Dati senza duplicati")
    reports.append(LETTER_HEADER + LABEL_HEADER)
    labels = [datetime(2026, 2, 20), "NO", "TUBO INTERRATO", 183, 201, 14,
              "chiamare il signor Rossi", None, None, None, None, None]  # fmt: skip
    reports.append([*PERSON, *labels])
    wb.save(path)
    return path


def test_letters_keep_only_allowed_columns(tmp_path: Path) -> None:
    letters = load_letters(workbook(tmp_path / "w.xlsx"))

    assert letters.columns == ["sent_on", "supply_code", "municipality", "meter_id"]
    assert letters.row(0) == (date(2026, 3, 3), "12345", "FANO", "2230008044")


def test_leak_reports_keep_labels_and_drop_notes(tmp_path: Path) -> None:
    reports = load_leak_reports(workbook(tmp_path / "w.xlsx"))

    assert reports.select("leak_start", "repaired", "break_type", "leak_volume_m3").row(0) == (
        date(2026, 2, 20),
        "NO",
        "TUBO INTERRATO",
        14,
    )
    assert "note" not in reports.columns


def test_written_files_contain_no_personal_data(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    main([str(workbook(tmp_path / "w.xlsx")), str(tmp_path / "out")])

    printed = capsys.readouterr().out
    files = sorted((tmp_path / "out").glob("*.parquet"))
    assert [f.name for f in files] == ["leak_reports.parquet", "letters.parquet"]
    for parquet in files:
        cells = pl.read_parquet(parquet).select(pl.all().cast(pl.String)).unpivot()["value"]
        assert not any(secret in str(cell) for cell in cells for secret in SECRETS), parquet.name
    assert not any(secret in printed for secret in SECRETS)


def test_missing_expected_column_fails(tmp_path: Path) -> None:
    wb = Workbook()
    sheet = wb.active
    assert sheet is not None
    sheet.title = "Dati"
    sheet.append(["Data", "Matricola"])
    wb.save(tmp_path / "w.xlsx")

    with pytest.raises(KeyError, match="Codice fornitura"):
        load_letters(tmp_path / "w.xlsx")
