import pytest

from egeria.adapters.runtime import MEMORY_SHARE_VARIABLE, available_memory, memory_share
from egeria.core.consumption import MEMORY_SHARE


def test_available_memory_is_a_positive_byte_count() -> None:
    memory = available_memory()

    assert isinstance(memory, int)
    assert memory > 0


def test_memory_share_defaults_to_half(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(MEMORY_SHARE_VARIABLE, raising=False)

    assert memory_share() == MEMORY_SHARE == 0.5


def test_memory_share_is_tunable_per_machine(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(MEMORY_SHARE_VARIABLE, "0.85")

    assert memory_share() == 0.85
