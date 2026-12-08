from __future__ import annotations

import hashlib
import io
from pathlib import Path
from typing import Any

import pytest

from ragassist import model_files
from ragassist.model_files import ModelFileError, ModelSpec, fetch, sha256, verified_paths

CONTENT = {"onnx/model.onnx": b"model-bytes", "tokenizer.json": b"{}"}
SPEC = ModelSpec(
    name="tiny",
    repo="org/tiny",
    revision="abc123",
    files={k: hashlib.sha256(v).hexdigest() for k, v in CONTENT.items()},
)


def test_verified_paths(tmp_path: Path) -> None:
    with pytest.raises(ModelFileError, match="missing"):
        verified_paths(SPEC, tmp_path)
    (tmp_path / "tiny").mkdir()
    (tmp_path / "tiny" / "model.onnx").write_bytes(b"model-bytes")
    (tmp_path / "tiny" / "tokenizer.json").write_bytes(b"tampered")
    with pytest.raises(ModelFileError, match="does not match"):
        verified_paths(SPEC, tmp_path)
    (tmp_path / "tiny" / "tokenizer.json").write_bytes(b"{}")
    model, tokenizer = verified_paths(SPEC, tmp_path)
    assert model.name == "model.onnx" and tokenizer.name == "tokenizer.json"
    assert sha256(model) == SPEC.files["onnx/model.onnx"]


def test_fetch_downloads_pinned_revision_verifies_and_skips_good_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    urls: list[str] = []

    def fake_urlopen(url: str, timeout: float) -> Any:
        urls.append(url)
        return io.BytesIO(CONTENT[url.split("/abc123/", 1)[1]])

    monkeypatch.setattr(model_files, "ALL", (SPEC,))
    monkeypatch.setattr(model_files.urllib.request, "urlopen", fake_urlopen)
    fetch(tmp_path)
    assert urls == [
        "https://huggingface.co/org/tiny/resolve/abc123/onnx/model.onnx",
        "https://huggingface.co/org/tiny/resolve/abc123/tokenizer.json",
    ]
    verified_paths(SPEC, tmp_path)
    fetch(tmp_path)  # everything already verified: no new downloads
    assert len(urls) == 2


def test_fetch_refuses_a_file_with_the_wrong_hash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(model_files, "ALL", (SPEC,))
    monkeypatch.setattr(
        model_files.urllib.request, "urlopen", lambda url, timeout: io.BytesIO(b"evil")
    )
    with pytest.raises(ModelFileError, match="does not match"):
        fetch(tmp_path)
    assert list((tmp_path / "tiny").iterdir()) == []


def test_pins_are_full_revisions_and_hashes() -> None:
    for spec in model_files.ALL:
        assert len(spec.revision) == 40
        assert all(len(h) == 64 for h in spec.files.values())
