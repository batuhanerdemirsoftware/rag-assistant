from __future__ import annotations

import os
from pathlib import Path

import pytest

from ragassist.model_files import ALL

MODEL_DIR = Path(os.environ.get("MODEL_DIR", "/opt/models"))


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Skip `models` tests when the pinned ONNX files are not present."""
    present = all(spec.local(MODEL_DIR, remote).is_file() for spec in ALL for remote in spec.files)
    if present:
        return
    skip = pytest.mark.skip(reason=f"pinned models not found in {MODEL_DIR}")
    for item in items:
        if item.get_closest_marker("models"):
            item.add_marker(skip)
