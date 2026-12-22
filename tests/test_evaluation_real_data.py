"""The harness on the whole 2026-10-15 extraction and the final labels: exact counts, pinned on
2026-12-22 (docs/design/evaluation.md, *Facts*). They change with a new extraction or new labels."""

from pathlib import Path

import polars as pl
import pytest

from egeria.app.evaluation import evaluate
from egeria.core.band import BandDetector
from egeria.eval.matching import Protocol

pytestmark = pytest.mark.real_data


def test_band_scored_on_both_periods(readings_dir: Path) -> None:
    result = evaluate(BandDetector(), Protocol(), readings_dir.parent, final=True)
    print(f"evaluation: {result.seconds:.0f} s, peak {result.peak_bytes / 1e9:.1f} GB")
    d1 = result.metrics.filter(pl.col("delay") == 1)

    def counts(metric: str, group: str) -> dict[str, tuple[int, int]]:
        """Per period: (value x n rounded, n), e.g. (leaks raised, leaks) for recall."""
        rows = d1.filter(metric=metric, group=group).select("period", "value", "n").rows()
        return {str(p): (round(v * n), n) for p, v, n in rows}

    assert counts("recall", "kind=hidden_leak") == {"tune": (270, 293), "test": (251, 284)}
    assert counts("recall", "kind=constant_leak") == {"tune": (119, 142), "test": (132, 172)}
    assert counts("before_letter", "kind=hidden_leak") == {"tune": (240, 261), "test": (215, 248)}
    assert counts("labelled_negatives", "kind=no_leak") == {"tune": (12, 71), "test": (33, 77)}
    alarms = dict(
        d1.filter(metric="alarms")
        .select(pl.concat_str(pl.col("period").cast(pl.String), "group", separator="/"), "value")
        .rows()
    )
    assert alarms == {
        "tune/all": 3417,
        "tune/category=LEAK": 414,
        "tune/category=NO_LEAK": 16,
        "tune/category=ANOMALOUS_CONSUMPTION": 14,
        "tune/category=UNCERTAIN": 5,
        "tune/category=LABELLED_METER": 722,
        "tune/category=UNLABELLED_METER": 2246,
        "test/all": 4030,
        "test/category=LEAK": 445,
        "test/category=NO_LEAK": 44,
        "test/category=ANOMALOUS_CONSUMPTION": 11,
        "test/category=UNCERTAIN": 1,
        "test/category=LABELLED_METER": 619,
        "test/category=UNLABELLED_METER": 2910,
    }
    load = dict(
        d1.filter(pl.col("metric").is_in(["alarms_day_p95", "alarms_day_max", "days_over_budget"]))
        .select(pl.concat_str(pl.col("period").cast(pl.String), "metric", separator="/"), "value")
        .rows()
    )
    assert load == {
        "tune/alarms_day_p95": 9,
        "tune/alarms_day_max": 15,
        "tune/days_over_budget": 26,
        "test/alarms_day_p95": 15,
        "test/alarms_day_max": 24,
        "test/days_over_budget": 8,
    }
