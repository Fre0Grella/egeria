"""The final labels against the 2026-10-15 extraction: which can be matched, which cannot and why.

Counts change when the labels are revised (`data/labels/controlli.csv`) or the extraction is
regenerated. Pinned on 2026-11-18.
"""

from datetime import date
from pathlib import Path

import polars as pl
import pytest

from egeria.adapters.extraction import load_readings
from egeria.adapters.leak_labels import load_leak_labels
from egeria.eval.labels import label_coverage

pytestmark = pytest.mark.real_data


def test_labels_against_the_readings(readings_dir: Path) -> None:
    labels_dir = readings_dir.parent / "labels"
    if not labels_dir.is_dir():
        pytest.skip(f"labels not found in {labels_dir}")
    labels = load_leak_labels(labels_dir)
    readings = load_readings(readings_dir, date(2023, 1, 1), date(2026, 9, 30))
    days = readings.select("meter_id", day=pl.col("measured_at").dt.date())

    coverage = label_coverage(labels, days)
    counts = coverage.group_by(pl.col("kind").cast(pl.String), pl.col("coverage").cast(pl.String))
    table = counts.len().sort("kind", "coverage", nulls_last=True)
    with pl.Config(tbl_formatting="ASCII_MARKDOWN", tbl_rows=20):
        print(table)

    assert labels.height == 1_170
    assert labels["source"].value_counts().sort("source").rows() == [
        ("technicians", 421), ("claude", 608), ("claude_reviewed", 122), ("marco", 19),
    ]  # fmt: skip
    assert dict(table.select(pl.concat_str("kind", "coverage", separator=" "), "len").rows()) == {
        "anomalous_consumption matched": 81,
        "constant_leak matched": 314,
        "constant_leak no_start": 7,
        "hidden_leak matched": 577,
        "hidden_leak no_start": 26,
        "hidden_leak start_before_history": 4,
        "no_leak matched": 148,
        "uncertain matched": 11,
        None: 2,  # not labelled (kind null): out of every score
    }
