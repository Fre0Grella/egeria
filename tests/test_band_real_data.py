"""The band on the whole 2026-10-15 extraction: one run, time and peak memory recorded.

Counts change when Smart Metering's regenerated extraction or a new supply register arrives. Pinned
on 2026-12-22, without consumption as an alarm signal (docs/design/detector.md, Results).
"""

import time
from pathlib import Path

import polars as pl
import pytest

from egeria.adapters.runtime import PeakMemory
from egeria.app.evaluation import build_detector_inputs, meter_profiles
from egeria.core.band import BandDetector
from egeria.eval.matching import Protocol

pytestmark = pytest.mark.real_data


def test_whole_history(readings_dir: Path) -> None:
    data, protocol = readings_dir.parent, Protocol()
    inputs, meters = build_detector_inputs(data, protocol), meter_profiles(data)

    started = time.perf_counter()
    with PeakMemory() as memory:
        result = BandDetector().detect(inputs, meters, protocol.history_end)
    print(f"band: {time.perf_counter() - started:.0f} s, peak {memory.peak / 1e9:.1f} GB")

    scores, alarms = result.scores, result.alarms
    with pl.Config(tbl_formatting="ASCII_MARKDOWN"):
        print(alarms.group_by(pl.col("raised_day").dt.year()).len().sort("raised_day"))
    assert scores.height == inputs.height == 16_072_956
    assert dict(scores.group_by(pl.col("state").cast(pl.String)).len().rows()) == {
        "NEUTRAL": 4_090_982,
        "WITHIN": 11_404_248,
        "ABOVE": 249_790,
        "EPISODE": 327_936,
    }
    assert (alarms.height, alarms["end"].null_count()) == (7_447, 525)
    assert dict(alarms.group_by(pl.col("reason").cast(pl.String)).len().rows()) == {
        "MIN_FLOW_ABOVE_BAND": 4_545,
        "NIGHT_ABOVE_BAND": 2_902,
    }
    assert alarms["generic_profile"].sum() == 958
