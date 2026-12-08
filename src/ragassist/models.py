"""Local embedding and reranking models (ONNX Runtime, CPU).

* `OnnxEmbedder` - bge-small-en-v1.5: 384-dimensional, CLS pooling, L2-normalised.
  Queries get the instruction prefix the model was trained with; passages do not.
* `OnnxReranker` - ms-marco-MiniLM-L6-v2 cross-encoder: reads question and passage
  together and returns a relevance logit. It is far better calibrated than embedding
  cosine similarity, so it is what the "can I answer this?" gate is based on.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Protocol

import numpy as np
import numpy.typing as npt
import onnxruntime as ort
from tokenizers import Encoding, Tokenizer

from ragassist.model_files import EMBEDDER, RERANKER, verified_paths

EMBEDDING_DIM = 384
EMBEDDING_MODEL = EMBEDDER.name
QUERY_PREFIX = "Represent this sentence for searching relevant passages: "
Vector = npt.NDArray[np.float32]


class Embedder(Protocol):
    """Turns text into unit-length vectors."""

    model_name: str

    def embed_passages(self, texts: Sequence[str]) -> list[list[float]]:
        """Vectors for document chunks."""
        ...

    def embed_query(self, text: str) -> list[float]:
        """Vector for a search query."""
        ...


class Reranker(Protocol):
    """Scores (query, passage) pairs; higher means more relevant."""

    def score(self, query: str, passages: Sequence[str]) -> list[float]:
        """One relevance score per passage."""
        ...


def _session(model: Path) -> ort.InferenceSession:
    ort.disable_telemetry_events()  # second layer; the env opt-out is set in __init__
    options = ort.SessionOptions()
    options.intra_op_num_threads = 2  # predictable latency next to the web server
    options.log_severity_level = 3
    return ort.InferenceSession(str(model), options, providers=["CPUExecutionProvider"])


def _tokenizer(path: Path, max_length: int) -> Tokenizer:
    tokenizer = Tokenizer.from_file(str(path))
    tokenizer.enable_truncation(max_length=max_length)
    tokenizer.enable_padding()
    return tokenizer


def _arrays(encodings: list[Encoding]) -> dict[str, npt.NDArray[np.int64]]:
    return {
        "input_ids": np.array([e.ids for e in encodings], dtype=np.int64),
        "attention_mask": np.array([e.attention_mask for e in encodings], dtype=np.int64),
        "token_type_ids": np.array([e.type_ids for e in encodings], dtype=np.int64),
    }


class OnnxEmbedder:
    """bge-small-en-v1.5 on ONNX Runtime."""

    model_name = EMBEDDING_MODEL

    def __init__(self, model_dir: Path, batch_size: int = 16) -> None:
        model, tokenizer = verified_paths(EMBEDDER, model_dir)
        self._session = _session(model)
        self._tokenizer = _tokenizer(tokenizer, 512)
        self._batch = batch_size

    def _encode(self, texts: Sequence[str]) -> Vector:
        out: list[Vector] = []
        for start in range(0, len(texts), self._batch):
            batch = self._tokenizer.encode_batch(list(texts[start : start + self._batch]))
            hidden = self._session.run(None, _arrays(batch))[0]
            cls = np.asarray(hidden[:, 0], dtype=np.float32)
            out.append(cls / np.linalg.norm(cls, axis=1, keepdims=True))
        return np.vstack(out) if out else np.zeros((0, EMBEDDING_DIM), dtype=np.float32)

    def embed_passages(self, texts: Sequence[str]) -> list[list[float]]:
        """Vectors for document chunks (no prefix)."""
        return [[float(x) for x in row] for row in self._encode(texts)]

    def embed_query(self, text: str) -> list[float]:
        """Vector for a question, with bge's retrieval instruction prefix."""
        return [float(x) for x in self._encode([QUERY_PREFIX + text])[0]]


class OnnxReranker:
    """ms-marco-MiniLM-L6-v2 cross-encoder on ONNX Runtime."""

    def __init__(self, model_dir: Path) -> None:
        model, tokenizer = verified_paths(RERANKER, model_dir)
        self._session = _session(model)
        self._tokenizer = _tokenizer(tokenizer, 512)

    def score(self, query: str, passages: Sequence[str]) -> list[float]:
        """Relevance logits; around -11 means unrelated, above 0 means a strong match."""
        if not passages:
            return []
        batch = self._tokenizer.encode_batch([(query, p) for p in passages])
        logits = self._session.run(None, _arrays(batch))[0]
        return [float(x) for x in np.asarray(logits)[:, 0]]
