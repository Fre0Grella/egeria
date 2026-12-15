"""Backtest runs, tracked in a local MLflow (development only, `experiments` group).

The one module that may import mlflow (import-linter contract). Runs and artifacts stay in the
gitignored `data/mlflow/`: their metrics come from Aset's data. Browse them with

    uv run --group experiments mlflow ui --backend-store-uri sqlite:///data/mlflow/mlflow.db
"""

import hashlib
import subprocess
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from pathlib import Path

import mlflow
from mlflow import ActiveRun

EXPERIMENT = "backtest"


def content_hash(path: Path) -> str:
    """SHA-256 of a file, or of every file under a folder (names and bytes, in sorted order)."""
    digest = hashlib.sha256()
    files = sorted(p for p in path.rglob("*") if p.is_file()) if path.is_dir() else [path]
    for file in files:
        digest.update(file.relative_to(path).as_posix().encode())  # "." for a single file
        with file.open("rb") as f:
            digest.update(hashlib.file_digest(f, "sha256").digest())
    return digest.hexdigest()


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
    root: Path = Path("data/mlflow"),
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
