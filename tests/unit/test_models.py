"""The real pinned ONNX models (skipped when they are not installed)."""

from __future__ import annotations

import math

import pytest

from ragassist.models import EMBEDDING_DIM, OnnxEmbedder, OnnxReranker
from tests.conftest import MODEL_DIR

pytestmark = pytest.mark.models


def test_embeddings_are_normalised_and_semantic() -> None:
    embedder = OnnxEmbedder(MODEL_DIR, batch_size=2)
    passages = embedder.embed_passages(
        [
            "Employees receive 25 days of paid annual leave.",
            "Lost laptops must be reported within 24 hours.",
            "Hotels are reimbursed up to EUR 180 per night.",
        ]
    )
    query = embedder.embed_query("How much vacation do I get?")
    assert len(query) == EMBEDDING_DIM
    assert math.isclose(sum(x * x for x in passages[0]), 1.0, rel_tol=1e-4)
    sims = [sum(a * b for a, b in zip(query, p, strict=True)) for p in passages]
    assert sims.index(max(sims)) == 0
    assert embedder.embed_passages([]) == []


def test_reranker_separates_relevant_from_unrelated() -> None:
    scores = OnnxReranker(MODEL_DIR).score(
        "What is the deadline for expense receipts?",
        [
            "Receipts must be submitted within 30 days of the expense.",
            "The office dog policy is still being discussed.",
        ],
    )
    assert scores[0] > 0 > scores[1]
    assert OnnxReranker(MODEL_DIR).score("q", []) == []
