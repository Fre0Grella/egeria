import importlib

import pytest


@pytest.mark.parametrize("layer", ["core", "adapters", "eval", "app"])
def test_layer_is_importable(layer: str) -> None:
    module = importlib.import_module(f"egeria.{layer}")
    assert module.__doc__
