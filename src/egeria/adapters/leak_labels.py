"""The final label files in `data/labels/`, as the labelling scripts write them.

Columns are read by name and translated into `LeakLabels`; the free-text notes and the index and
volume columns are left out.
"""

from collections.abc import Mapping
from enum import StrEnum
from pathlib import Path

import dataframely as dy
import polars as pl

from egeria.core.labels import Confidence, LabelSource, LeakKind, LeakLabels

LABEL_FILES = ("labels_tecnici.parquet", "labels_claude.parquet")
TO_REPAIR = "DA RIPARARE"
SOURCE_COLUMNS = ["meter_id", "sent_on", "break_type", "leak_start", "repaired_on", "repaired",
                  "label_source", "confidence"]  # fmt: skip

KINDS = {
    "Rottura tipica occulta": LeakKind.HIDDEN_LEAK,
    "Rottura costante": LeakKind.CONSTANT_LEAK,
    "NO ROTTURA": LeakKind.NO_LEAK,
    "CONSUMO": LeakKind.ANOMALOUS_CONSUMPTION,
    "INCERTO": LeakKind.UNCERTAIN,
}
SOURCES = {
    "tecnici": LabelSource.TECHNICIANS,
    "claude": LabelSource.CLAUDE,
    "claude+marco": LabelSource.CLAUDE_REVIEWED,
    "marco": LabelSource.MARCO,
}
CONFIDENCES = {"alta": Confidence.HIGH, "media": Confidence.MEDIUM}


def _translate(column: str, mapping: Mapping[str, StrEnum]) -> pl.Expr:
    values = {source: target.value for source, target in mapping.items()}
    return pl.col(column).replace_strict(values, default=None, return_dtype=pl.String)


def load_leak_labels(labels_dir: Path) -> dy.DataFrame[LeakLabels]:
    """Both label sets in one frame; an unknown kind or source fails instead of being dropped."""
    frames = [pl.scan_parquet(labels_dir / name) for name in LABEL_FILES]
    raw = pl.concat([f.select(SOURCE_COLUMNS) for f in frames]).collect()
    unknown = {
        column: sorted(set(raw[column].drop_nulls().to_list()) - set(mapping))
        for column, mapping in (("break_type", KINDS), ("label_source", SOURCES))
    }
    if any(unknown.values()):
        raise ValueError(f"values without a translation: {unknown}")
    labels = raw.select(
        "meter_id",
        "sent_on",
        _translate("break_type", KINDS).alias("kind"),
        "leak_start",
        pl.col("repaired_on").alias("leak_end"),
        (pl.col("repaired") == TO_REPAIR).fill_null(False).alias("still_leaking"),
        _translate("label_source", SOURCES).alias("source"),
        _translate("confidence", CONFIDENCES).alias("confidence"),
    )
    return LeakLabels.validate(labels, cast=True)
