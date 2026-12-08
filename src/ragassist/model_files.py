"""Pinned model files: exact Hugging Face revisions, verified by SHA-256.

Both models run locally with ONNX Runtime; no text ever leaves the machine for
embedding or reranking. Files are fetched once (at image build time, or into the CI
cache) and verified again every time they are loaded.

This module uses the standard library only, so the Docker build can run it before the
project is installed:  python src/ragassist/model_files.py /opt/models
"""

from __future__ import annotations

import hashlib
import sys
import urllib.request
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class ModelSpec:
    """One model: where it comes from and what its files must hash to."""

    name: str
    repo: str
    revision: str
    files: dict[str, str]  # remote path -> sha256

    def local(self, root: Path, remote: str) -> Path:
        """Local path of one file: <root>/<name>/<basename>."""
        return root / self.name / Path(remote).name


EMBEDDER = ModelSpec(
    name="bge-small-en-v1.5",
    repo="BAAI/bge-small-en-v1.5",
    revision="5c38ec7c405ec4b44b94cc5a9bb96e735b38267a",
    files={
        "onnx/model.onnx": "828e1496d7fabb79cfa4dcd84fa38625c0d3d21da474a00f08db0f559940cf35",
        "tokenizer.json": "d241a60d5e8f04cc1b2b3e9ef7a4921b27bf526d9f6050ab90f9267a1f9e5c66",
    },
)
RERANKER = ModelSpec(
    name="ms-marco-MiniLM-L6-v2",
    repo="cross-encoder/ms-marco-MiniLM-L6-v2",
    revision="233902d25c440f23af6f7d6e94d2946bac0bee0a",
    files={
        "onnx/model.onnx": "5d3e70fd0c9ff14b9b5169a51e957b7a9c74897afd0a35ce4bd318150c1d4d4a",
        "tokenizer.json": "d241a60d5e8f04cc1b2b3e9ef7a4921b27bf526d9f6050ab90f9267a1f9e5c66",
    },
)
ALL = (EMBEDDER, RERANKER)


class ModelFileError(RuntimeError):
    """A model file is missing or does not match its pinned hash."""


def sha256(path: Path) -> str:
    """Hex SHA-256 of a file, read in 1 MiB blocks."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def verified_paths(spec: ModelSpec, root: Path) -> tuple[Path, Path]:
    """Return (model.onnx, tokenizer.json) after checking both hashes."""
    paths = []
    for remote, expected in spec.files.items():
        path = spec.local(root, remote)
        if not path.is_file():
            raise ModelFileError(f"{path} is missing: run `rag fetch-models {root}`")
        if sha256(path) != expected:
            raise ModelFileError(f"{path} does not match its pinned SHA-256")
        paths.append(path)
    return paths[0], paths[1]


def fetch(root: Path) -> None:
    """Download every pinned file that is missing or wrong; verify before keeping it."""
    for spec in ALL:
        for remote, expected in spec.files.items():
            target = spec.local(root, remote)
            if target.is_file() and sha256(target) == expected:
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            url = f"https://huggingface.co/{spec.repo}/resolve/{spec.revision}/{remote}"
            partial = target.with_suffix(target.suffix + ".part")
            with urllib.request.urlopen(url, timeout=60) as response, partial.open("wb") as out:
                while block := response.read(1 << 20):
                    out.write(block)
            if sha256(partial) != expected:
                partial.unlink()
                raise ModelFileError(f"{url} does not match its pinned SHA-256")
            partial.replace(target)


if __name__ == "__main__":
    fetch(Path(sys.argv[1]))
