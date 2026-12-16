from pathlib import Path

import pytest

# MLflow is opt-in: `uv run --group experiments pytest` runs these, CI always does.
mlflow = pytest.importorskip("mlflow")
from egeria.app.backtest import tracked_run  # noqa: E402
from egeria.app.evaluation import content_hash  # noqa: E402


def test_folder_hash_follows_content(tmp_path: Path) -> None:
    (tmp_path / "2025-01.parquet").write_bytes(b"a")
    (tmp_path / "2025-02.parquet").write_bytes(b"b")
    before = content_hash(tmp_path)
    assert content_hash(tmp_path) == before
    (tmp_path / "2025-02.parquet").write_bytes(b"c")
    assert content_hash(tmp_path) != before


def test_run_records_params_inputs_and_version(tmp_path: Path) -> None:
    labels = tmp_path / "labels.parquet"
    labels.write_bytes(b"labels")
    root = tmp_path / "mlflow"

    with tracked_run("baseline", {"k": 3.0, "window": 60}, {"labels": labels}, root=root) as run:
        mlflow.log_metric("recall", 0.9)

    logged = mlflow.get_run(run.info.run_id).data
    assert logged.params == {"k": "3.0", "window": "60"}
    assert logged.metrics == {"recall": 0.9}
    assert logged.tags["hash.labels"] == content_hash(labels)
    assert logged.tags["git_version"]
    artifacts = mlflow.get_experiment(run.info.experiment_id).artifact_location
    assert Path.from_uri(artifacts).is_relative_to(root.resolve())
