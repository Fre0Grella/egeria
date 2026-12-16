"""One evaluation of the band on the whole history: data in, the metrics table out, no MLflow
(design: evaluation.md, *Running it*). The backtest logs it; the review app reuses the input."""

import hashlib
import json
import time
from pathlib import Path
from typing import NamedTuple

import dataframely as dy
import polars as pl

from egeria.adapters.extraction import count_readings, load_readings
from egeria.adapters.leak_labels import load_leak_labels
from egeria.adapters.runtime import PeakMemory, available_memory, memory_share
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
from egeria.eval.labels import label_coverage
from egeria.eval.matching import Period, Protocol, match, show
from egeria.eval.metrics import Metrics, metrics
from egeria.eval.review import GroupCuts, Verdicts, estimate, review_precision

DATA = Path("data")
CUTS = Path("labels_work/group_cuts.json")  # under DATA: frozen with the first review sample
VERDICTS = Path("labels/verdicts.parquet")
CODE = Path(__file__).parents[1]  # src/egeria


def content_hash(path: Path) -> str:
    """SHA-256 of a file, or of every file under a folder (names and bytes, in sorted order)."""
    digest = hashlib.sha256()
    files = sorted(p for p in path.rglob("*") if p.is_file()) if path.is_dir() else [path]
    for file in files:
        digest.update(file.relative_to(path).as_posix().encode())  # "." for a single file
        with file.open("rb") as f:
            digest.update(hashlib.file_digest(f, "sha256").digest())
    return digest.hexdigest()


def build_detector_inputs(data: Path, protocol: Protocol) -> dy.DataFrame[DetectorInput]:
    """The daily series of every meter over the whole history, from the readings (two minutes)."""
    readings_dir = data / "readings"
    start, end = protocol.history_start, protocol.history_end
    readings = load_readings(readings_dir, start, end)
    batches = batches_for(
        count_readings(readings_dir, start, end), available_memory(), memory_share()
    )
    series, _ = index_series(readings, batches=batches)
    daily = daily_consumption(midnight_index(series)).collect()
    del series
    night, _ = night_interval(readings)
    return DetectorInput.validate(
        detector_input(daily.lazy(), night, daily_min_flow(readings)[0]).collect(), cast=True
    )


def detector_inputs(data: Path, protocol: Protocol) -> tuple[dy.DataFrame[DetectorInput], str]:
    """`build_detector_inputs`, cached in `data/cache/` once per version: the readings, the code
    that builds them (core and the extraction adapter) and the dates. Returns the version too."""
    code = [*sorted((CODE / "core").glob("*.py")), CODE / "adapters" / "extraction.py"]
    code_hash = hashlib.sha256("".join(map(content_hash, code)).encode()).hexdigest()
    readings_hash = content_hash(data / "readings")
    version = (
        f"{readings_hash[:16]}_{code_hash[:8]}_{protocol.history_start}_{protocol.history_end}"
    )
    cache = data / "cache" / f"detector_input_{version}.parquet"
    if cache.is_file():
        return DetectorInput.cast(pl.read_parquet(cache)), version  # validated before writing
    inputs = build_detector_inputs(data, protocol)
    cache.parent.mkdir(parents=True, exist_ok=True)
    partial = cache.with_suffix(".tmp")  # renamed when complete: a crash leaves no broken cache
    inputs.write_parquet(partial)
    partial.replace(cache)
    return inputs, version


def meter_profiles(data: Path) -> dy.DataFrame[MeterProfile]:
    path = data / "clean" / "meters.parquet"
    if not path.is_file():
        return MeterProfile.create_empty()
    return MeterProfile.validate(pl.read_parquet(path), cast=True)


def review_inputs(data: Path) -> tuple[dy.DataFrame[Verdicts], GroupCuts] | None:
    """The verdicts and the frozen group cuts, once the first review has started."""
    verdicts_path, cuts_path = data / VERDICTS, data / CUTS
    if not (verdicts_path.is_file() and cuts_path.is_file()):
        return None
    verdicts = Verdicts.validate(pl.read_parquet(verdicts_path), cast=True)
    cuts = json.loads(cuts_path.read_text(encoding="utf-8"))
    low, high = cuts["severity_l_day"]
    return verdicts, GroupCuts((low, high), cuts["duration_days"])


class Evaluation(NamedTuple):
    metrics: dy.DataFrame[Metrics]
    input_version: str  # of the cached detector input
    seconds: float
    peak_bytes: int


def evaluate(
    detector: BandDetector, protocol: Protocol, data: Path = DATA, final: bool = False
) -> Evaluation:
    """The band over the whole history, scored for every delay. Only the tune period unless
    `final`: the test period is scored once, at the end (evaluation.md, *Split*)."""
    started = time.perf_counter()
    with PeakMemory() as memory:
        inputs, input_version = detector_inputs(data, protocol)
        alarms = detector.detect(inputs, meter_profiles(data), protocol.history_end).alarms
        days = inputs.lazy().select("meter_id", "day")
        labels = label_coverage(load_leak_labels(data / "labels"), days)
        matches = match(alarms, labels, inputs.lazy(), protocol)
        meters_active = inputs.group_by("day").agg(meters=pl.len())
        shown = [show(alarms, delay, meters_active, protocol) for delay in protocol.delays]
        frames = [metrics(matches, s, meters_active, protocol) for s in shown]
        review = review_inputs(data)
        if review is not None:
            verdicts, cuts = review
            # shortcut: precision from this run's alarms that match a verdict; none match once the
            # parameters move, so #19 must store each verdict's group and take precision from it.
            precision = review_precision(matches.alarms, verdicts, cuts, protocol)
            if precision["precision"].is_not_null().any():  # some of this run's alarms judged
                frames += [estimate(matches, s, precision, verdicts, cuts, protocol) for s in shown]
        table = pl.concat(frames)
        if not final:
            table = table.filter(pl.col("period") == Period.TUNE.value)
    return Evaluation(
        Metrics.validate(table, cast=True),
        input_version,
        time.perf_counter() - started,
        memory.peak,
    )
