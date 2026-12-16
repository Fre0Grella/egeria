"""The harness on the whole 2026-10-15 extraction and the final labels: exact counts, pinned on
2026-12-16 (docs/design/evaluation.md, *Facts*). They change with a new extraction or new labels."""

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

    assert counts("recall", "kind=hidden_leak") == {"tune": (266, 293), "test": (255, 284)}
    assert counts("recall", "kind=constant_leak") == {"tune": (119, 142), "test": (129, 172)}
    assert counts("before_letter", "kind=hidden_leak") == {"tune": (233, 258), "test": (221, 252)}
    assert counts("labelled_negatives", "kind=no_leak") == {"tune": (14, 71), "test": (37, 77)}
    alarms = dict(
        d1.filter(metric="alarms")
        .select(pl.concat_str(pl.col("period").cast(pl.String), "group", separator="/"), "value")
        .rows()
    )
    assert alarms == {
        "tune/all": 4076,
        "tune/category=LEAK": 457,
        "tune/category=NO_LEAK": 24,
        "tune/category=ANOMALOUS_CONSUMPTION": 15,
        "tune/category=UNCERTAIN": 9,
        "tune/category=LABELLED_METER": 864,
        "tune/category=UNLABELLED_METER": 2707,
        "test/all": 4726,
        "test/category=LEAK": 470,
        "test/category=NO_LEAK": 53,
        "test/category=ANOMALOUS_CONSUMPTION": 12,
        "test/category=UNCERTAIN": 1,
        "test/category=LABELLED_METER": 772,
        "test/category=UNLABELLED_METER": 3418,
    }
    load = dict(
        d1.filter(pl.col("metric").is_in(["alarms_day_p95", "alarms_day_max", "days_over_budget"]))
        .select(pl.concat_str(pl.col("period").cast(pl.String), "metric", separator="/"), "value")
        .rows()
    )
    assert load == {
        "tune/alarms_day_p95": 11,
        "tune/alarms_day_max": 32,
        "tune/days_over_budget": 67,
        "test/alarms_day_p95": 18,
        "test/alarms_day_max": 37,
        "test/days_over_budget": 29,
    }
