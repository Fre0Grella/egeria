from pathlib import Path

import pytest

DATA = Path(__file__).resolve().parents[1] / "data"


@pytest.fixture
def readings_dir() -> Path:
    path = DATA / "readings"
    if not path.is_dir():
        pytest.skip(f"private readings not found in {path}")
    return path
