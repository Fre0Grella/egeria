"""Leak labels: what was found on a meter after a letter, or without one (design: evaluation.md).

Two label sets, one schema: the technicians' year (letters from 2025-10, as Aset recorded them,
with Marco's corrections) and the letters of 2023-02 to 2025-09, labelled by Claude from the
charts and reviewed by Marco where uncertain.
"""

from enum import StrEnum

import dataframely as dy
import polars as pl


class LeakKind(StrEnum):
    """What the label says happened (glossary: *tipo di rottura*)."""

    HIDDEN_LEAK = "hidden_leak"  # Rottura tipica occulta: the detector's target
    CONSTANT_LEAK = "constant_leak"  # Rottura costante
    NO_LEAK = "no_leak"  # NO ROTTURA
    ANOMALOUS_CONSUMPTION = "anomalous_consumption"  # CONSUMO: use, not a leak
    UNCERTAIN = "uncertain"  # INCERTO: left out of any score


class LabelSource(StrEnum):
    TECHNICIANS = "technicians"  # recorded by Aset's technicians
    CLAUDE = "claude"  # labelled by Claude from the charts
    CLAUDE_REVIEWED = "claude_reviewed"  # labelled by Claude, checked or corrected by Marco
    MARCO = "marco"  # added by Marco (events without a letter)


class Confidence(StrEnum):
    """Claude's own confidence in a label it was not reviewed on."""

    HIGH = "high"
    MEDIUM = "medium"


LEAKS = (LeakKind.HIDDEN_LEAK, LeakKind.CONSTANT_LEAK)


class LeakLabels(dy.Schema):
    """One row per labelled letter, or per leak found without a letter."""

    meter_id = dy.String(nullable=False, min_length=1)
    sent_on = dy.Date(nullable=True)  # null: an event found without a letter
    kind = dy.Enum([k.value for k in LeakKind], nullable=True)  # null: not labelled
    leak_start = dy.Date(nullable=True)  # first day of the leak; null when not readable
    leak_end = dy.Date(nullable=True)  # the day it ended or was repaired
    still_leaking = dy.Bool(nullable=False)  # "DA RIPARARE": not repaired when labelled
    source = dy.Enum([s.value for s in LabelSource], nullable=False)
    confidence = dy.Enum([c.value for c in Confidence], nullable=True)

    @dy.rule()
    def ends_after_start(cls) -> pl.Expr:
        return pl.col("leak_end").is_null() | (pl.col("leak_end") >= pl.col("leak_start"))

    @dy.rule()
    def one_label_per_letter(cls) -> pl.Expr:
        return pl.col("sent_on").is_null() | (pl.len().over("meter_id", "sent_on") == 1)

    @dy.rule()
    def confidence_only_for_claude(cls) -> pl.Expr:
        return pl.col("confidence").is_null() | (pl.col("source") == LabelSource.CLAUDE.value)
