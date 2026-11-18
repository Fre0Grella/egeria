from datetime import date
from pathlib import Path

import polars as pl
import pytest

from egeria.adapters.leak_labels import load_leak_labels
from egeria.eval.labels import label_coverage

COLUMNS = {
    "rid": pl.UInt32, "sent_on": pl.Date, "meter_id": pl.String, "break_type": pl.String,
    "leak_start": pl.Date, "repaired_on": pl.Date, "repaired": pl.String,
    "index_at_start_m3": pl.Int64, "index_at_end_m3": pl.Int64, "leak_volume_m3": pl.Int64,
    "confidence": pl.String, "note": pl.String, "nota_marco": pl.String, "label_source": pl.String,
}  # fmt: skip
D = date(2025, 3, 1)


def row(**values: object) -> dict[str, object]:
    base: dict[str, object] = {c: None for c in COLUMNS}
    base |= {"meter_id": "m1", "sent_on": D, "break_type": "Rottura tipica occulta"}
    return base | {"label_source": "claude", "confidence": "alta"} | values


Rows = list[dict[str, object]]


def label_dir(tmp_path: Path, claude: Rows, tech: Rows) -> Path:
    pl.DataFrame(claude, schema=COLUMNS).write_parquet(tmp_path / "labels_claude.parquet")
    pl.DataFrame(tech, schema=COLUMNS).write_parquet(tmp_path / "labels_tecnici.parquet")
    return tmp_path


def test_labels_are_translated_and_notes_left_out(tmp_path: Path) -> None:
    claude = [
        row(leak_start=date(2025, 2, 1), repaired_on=date(2025, 3, 20), repaired="2025-03-20",
            note="crescita lenta, sig. Rossi"),
        row(meter_id="m2", break_type="CONSUMO", confidence="controllata",
            label_source="claude+marco", nota_marco="piscina"),
        row(meter_id="m3", sent_on=None, break_type="Rottura costante", label_source="marco",
            confidence="controllata", leak_start=date(2024, 6, 1)),
    ]  # fmt: skip
    tech = [
        row(meter_id="m4", break_type="Rottura tipica occulta", repaired="DA RIPARARE",
            leak_start=date(2026, 1, 5), label_source="tecnici", confidence="tecnici"),
        row(meter_id="m5", break_type="NO ROTTURA", label_source="tecnici", confidence="tecnici"),
    ]  # fmt: skip

    labels = load_leak_labels(label_dir(tmp_path, claude, tech)).sort("meter_id")

    assert labels.columns == [
        "meter_id", "sent_on", "kind", "leak_start", "leak_end", "still_leaking", "source",
        "confidence",
    ]  # fmt: skip
    assert labels.select("meter_id", "kind", "still_leaking", "source", "confidence").rows() == [
        ("m1", "hidden_leak", False, "claude", "high"),
        ("m2", "anomalous_consumption", False, "claude_reviewed", None),
        ("m3", "constant_leak", False, "marco", None),
        ("m4", "hidden_leak", True, "technicians", None),
        ("m5", "no_leak", False, "technicians", None),
    ]
    assert labels.row(0, named=True)["leak_end"] == date(2025, 3, 20)


def test_an_unknown_kind_fails_instead_of_being_dropped(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="ROTTURA STRANA"):
        load_leak_labels(label_dir(tmp_path, [row(break_type="ROTTURA STRANA")], []))


def test_two_labels_for_one_letter_fail(tmp_path: Path) -> None:
    with pytest.raises(Exception, match="one_label_per_letter"):
        load_leak_labels(label_dir(tmp_path, [row()], [row(label_source="tecnici")]))


def test_coverage_says_why_a_label_cannot_be_matched(tmp_path: Path) -> None:
    claude = [
        row(meter_id="read", leak_start=date(2025, 2, 1)),
        row(meter_id="early", leak_start=date(2024, 12, 1)),
        row(meter_id="no_start"),
        row(meter_id="not_read", leak_start=date(2025, 2, 1)),
        row(meter_id="no_leak", break_type="NO ROTTURA"),  # needs no start
    ]
    labels = load_leak_labels(label_dir(tmp_path, claude, []))
    days = pl.LazyFrame(
        {"meter_id": ["read", "early", "no_start", "no_leak"] * 2,
         "day": [date(2025, 1, 1)] * 4 + [date(2025, 3, 1)] * 4},
    )  # fmt: skip

    coverage = label_coverage(labels, days).sort("meter_id")

    assert coverage.select("meter_id", "coverage").rows() == [
        ("early", "start_before_history"),
        ("no_leak", "matched"),
        ("no_start", "no_start"),
        ("not_read", "meter_not_read"),
        ("read", "matched"),
    ]
    assert coverage.filter(pl.col("meter_id") == "read")["first_day"].item() == date(2025, 1, 1)
