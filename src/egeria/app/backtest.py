"""Backtest runs, tracked in a local MLflow (development only, `experiments` group).

    uv run --group experiments python -m egeria.app.backtest [--final] [--name NAME]

The one module that may import mlflow (import-linter contract). Runs and artifacts stay in the
gitignored `data/mlflow/`: their metrics come from Aset's data. Browse them with

    uv run --group experiments mlflow ui --backend-store-uri sqlite:///data/mlflow/mlflow.db
"""

import argparse
import subprocess
import tempfile
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path

import dataframely as dy
import mlflow
import polars as pl
from mlflow import ActiveRun

from egeria.app.evaluation import CUTS, DATA, VERDICTS, content_hash, evaluate
from egeria.core.band import BandDetector
from egeria.eval.matching import Protocol
from egeria.eval.metrics import Metrics

EXPERIMENT = "backtest"
BAND, PROTOCOL = BandDetector(), Protocol()  # frozen: safe as defaults


def _git_version() -> str:
    """The commit, with `-dirty` when the working tree has changes the run may depend on."""
    return subprocess.run(
        ["git", "describe", "--always", "--dirty"], capture_output=True, text=True, check=True
    ).stdout.strip()


@contextmanager
def tracked_run(
    name: str,
    params: Mapping[str, object],
    inputs: Mapping[str, Path],
    root: Path = DATA / "mlflow",
) -> Generator[ActiveRun]:
    """A run logging its parameters, the git version and a hash of every input (data, labels,
    verdicts), so a thesis table can be traced to the exact code and data that made it."""
    root = root.resolve()
    root.mkdir(parents=True, exist_ok=True)
    mlflow.set_tracking_uri(f"sqlite:///{(root / 'mlflow.db').as_posix()}")
    if mlflow.get_experiment_by_name(EXPERIMENT) is None:
        # Not the default ./mlartifacts: artifacts may hold meter ids.
        mlflow.create_experiment(EXPERIMENT, artifact_location=(root / "artifacts").as_uri())
    mlflow.set_experiment(EXPERIMENT)
    with mlflow.start_run(run_name=name) as run:
        mlflow.log_params(dict(params))
        mlflow.set_tags(
            {"git_version": _git_version()}
            | {f"hash.{key}": content_hash(path) for key, path in inputs.items()}
        )
        yield run


def headline(table: dy.DataFrame[Metrics]) -> dict[str, float]:
    """The `all` rows as MLflow metrics, e.g. `tune.d3.recall`; the full table is an artifact."""
    rows = table.filter(pl.col("group") == "all", pl.col("value").is_not_null())
    columns = rows.select("period", "delay", "metric", "value").rows()
    return {f"{p}.d{d}.{m}": v for p, d, m, v in columns}


def run(
    detector: BandDetector = BAND,
    protocol: Protocol = PROTOCOL,
    name: str = "band",
    final: bool = False,
    data: Path = DATA,
) -> dy.DataFrame[Metrics]:
    """Evaluate the band and log the run: parameters, headline metrics, the metrics table, time
    and peak memory. A `final` run also scores the test period and is tagged `final`."""
    result = evaluate(detector, protocol, data, final)
    params = {f"detector.{k}": v for k, v in asdict(detector).items()}
    params |= {f"protocol.{k}": v for k, v in asdict(protocol).items()}
    inputs = {  # the readings are in the input version, hashed once by `evaluate`
        "labels": data / "labels",  # verdicts.parquet included
        "meters": data / "clean" / "meters.parquet",
    }
    if (data / CUTS).is_file():
        inputs["group_cuts"] = data / CUTS
    with tracked_run(name, params, inputs, data / "mlflow"):
        mlflow.log_metrics(
            headline(result.metrics)
            | {"run_seconds": result.seconds, "peak_gb": result.peak_bytes / 1e9}
        )
        mlflow.set_tag("input_version", result.input_version)
        mlflow.set_tag("verdicts", str((data / VERDICTS).is_file()).lower())
        if final:
            mlflow.set_tag("final", "true")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "metrics.parquet"
            result.metrics.write_parquet(path)
            mlflow.log_artifact(str(path))
    return result.metrics


def main() -> None:
    parser = argparse.ArgumentParser(description="One run of the default band, logged to MLflow.")
    parser.add_argument("--final", action="store_true", help="also score the test period, once")
    parser.add_argument("--name", default="band")
    args = parser.parse_args()
    table = run(name=args.name, final=args.final)
    with pl.Config(tbl_rows=-1, tbl_formatting="ASCII_MARKDOWN"):
        print(table.filter(pl.col("group") == "all").sort("period", "delay", "metric"))


if __name__ == "__main__":
    main()
