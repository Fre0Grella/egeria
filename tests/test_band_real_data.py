"""The band on the whole 2026-10-15 extraction: one run, time and peak memory recorded.

Counts change when Smart Metering's regenerated extraction or a new supply register arrives. Pinned
on 2026-11-18 with cold start (docs/design/detector.md, Results).
"""

import threading
import time
from datetime import date
from pathlib import Path

import polars as pl
import psutil
import pytest

from egeria.adapters.extraction import count_readings, load_readings
from egeria.adapters.runtime import available_memory, memory_share
from egeria.core.band import BandDetector
from egeria.core.consumption import (
    batches_for,
    daily_consumption,
    daily_min_flow,
    index_series,
    midnight_index,
    night_interval,
)
from egeria.core.detector import DetectorInput, MeterProfile, detector_input

pytestmark = pytest.mark.real_data


class PeakMemory:
    """The highest resident memory of this process while the block runs, sampled every 50 ms."""

    def __init__(self) -> None:
        self.peak = 0
        self._done = threading.Event()
        self._process = psutil.Process()

    def _sample(self) -> None:
        while not self._done.wait(0.05):
            self.peak = max(self.peak, self._process.memory_info().rss)

    def __enter__(self) -> "PeakMemory":
        self._thread = threading.Thread(target=self._sample, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        self._done.set()
        self._thread.join()


def test_whole_history(readings_dir: Path) -> None:
    start, end = date(2023, 1, 1), date(2026, 9, 30)
    readings = load_readings(readings_dir, start, end)
    count = count_readings(readings_dir, start, end)
    batches = batches_for(count, available_memory(), memory_share())
    series, _ = index_series(readings, batches=batches)
    daily = daily_consumption(midnight_index(series)).collect()
    del series
    night, _ = night_interval(readings)
    inputs = DetectorInput.validate(
        detector_input(daily.lazy(), night, daily_min_flow(readings)[0]).collect(), cast=True
    )
    del daily
    path = readings_dir.parent / "clean" / "meters.parquet"
    meters = (
        MeterProfile.validate(pl.read_parquet(path), cast=True)
        if path.is_file()
        else MeterProfile.create_empty()
    )

    started = time.perf_counter()
    with PeakMemory() as memory:
        result = BandDetector().detect(inputs, meters, end)
    print(f"band: {time.perf_counter() - started:.0f} s, peak {memory.peak / 1e9:.1f} GB")

    scores, alarms = result.scores, result.alarms
    with pl.Config(tbl_formatting="ASCII_MARKDOWN"):
        print(alarms.group_by(pl.col("raised_day").dt.year()).len().sort("raised_day"))
    assert scores.height == inputs.height == 16_072_956
    assert dict(scores.group_by(pl.col("state").cast(pl.String)).len().rows()) == {
        "NEUTRAL": 2_466_084,
        "WITHIN": 12_952_900,
        "ABOVE": 306_145,
        "EPISODE": 347_827,
    }
    assert (alarms.height, alarms["end"].null_count()) == (8_802, 501)
    assert dict(alarms.group_by(pl.col("reason").cast(pl.String)).len().rows()) == {
        "MIN_FLOW_ABOVE_BAND": 4_694,
        "NIGHT_ABOVE_BAND": 3_283,
        "CONSUMPTION_ABOVE_BAND": 825,
    }
    assert alarms["generic_profile"].sum() == 932
