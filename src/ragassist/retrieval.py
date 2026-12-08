"""Hybrid retrieval: pgvector similarity + PostgreSQL full-text, fused, then reranked.

1. Vector search (HNSW, cosine) finds paraphrases ("vacation" vs "annual leave").
2. Full-text search finds exact terms the embedding may blur (product names, "VPN").
3. Reciprocal-rank fusion merges both lists without comparing their incomparable scores.
4. A cross-encoder reads question and chunk together and scores the fused top N; that
   score orders the result and is what the answer guard trusts.

Only chunks of *active* documents are searched.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from pgvector.sqlalchemy import Vector
from sqlalchemy import Connection, bindparam, text

from ragassist.models import EMBEDDING_DIM, Embedder, Reranker
from ragassist.text import STOPWORDS

RRF_K = 60
_TERM = re.compile(r"[a-z0-9]+")

_VECTOR_SQL = text(
    """
    SELECT c.id
      FROM rag.chunks c JOIN rag.documents d ON d.id = c.document_id AND d.active
     ORDER BY c.embedding <=> :q
     LIMIT :k
    """
).bindparams(bindparam("q", type_=Vector(EMBEDDING_DIM)))

_TEXT_SQL = text(
    """
    SELECT c.id
      FROM rag.chunks c JOIN rag.documents d ON d.id = c.document_id AND d.active,
           to_tsquery('english', :terms) query
     WHERE c.tsv @@ query
     ORDER BY ts_rank_cd(c.tsv, query) DESC, c.id
     LIMIT :k
    """
)

_DETAILS_SQL = text(
    """
    SELECT c.id, c.document_id, d.title, d.filename, c.heading, c.page, c.text
      FROM rag.chunks c JOIN rag.documents d ON d.id = c.document_id AND d.active
     WHERE c.id = ANY(:ids)
    """
)


@dataclass(frozen=True)
class Candidate:
    """A retrieved chunk with everything needed to cite it, and its rerank score."""

    chunk_id: int
    document_id: int
    title: str
    filename: str
    heading: str
    page: int | None
    text: str
    score: float

    @property
    def label(self) -> str:
        """Human-readable source, e.g. 'Employee handbook / 3.1 Annual leave (p. 4)'."""
        parts = [self.title]
        if self.heading:
            parts.append(self.heading)
        label = " › ".join(parts)
        return f"{label} (p. {self.page})" if self.page else label


def tsquery_terms(question: str) -> str:
    """OR-query of the question's non-stopwords; only [a-z0-9] reaches `to_tsquery`."""
    words = [w for w in _TERM.findall(question.lower()) if w not in STOPWORDS and len(w) > 1]
    return " | ".join(dict.fromkeys(words))


def fuse(*rankings: list[int]) -> list[int]:
    """Reciprocal-rank fusion: sum of 1 / (60 + rank) over the lists an id appears in."""
    scores: dict[int, float] = {}
    for ranking in rankings:
        for rank, chunk_id in enumerate(ranking, start=1):
            scores[chunk_id] = scores.get(chunk_id, 0.0) + 1.0 / (RRF_K + rank)
    return sorted(scores, key=lambda cid: (-scores[cid], cid))


def retrieve(
    conn: Connection,
    question: str,
    embedder: Embedder,
    reranker: Reranker,
    *,
    candidates: int,
    rerank: int,
) -> list[Candidate]:
    """Return up to `rerank` chunks, best first, scored by the cross-encoder."""
    # Iterative index scans keep returning rows when the `active` filter removes some.
    conn.execute(text("SET LOCAL hnsw.ef_search = 100"))
    conn.execute(text("SET LOCAL hnsw.iterative_scan = relaxed_order"))
    vector_ids = list(
        conn.execute(_VECTOR_SQL, {"q": embedder.embed_query(question), "k": candidates}).scalars()
    )
    terms = tsquery_terms(question)
    text_ids = (
        list(conn.execute(_TEXT_SQL, {"terms": terms, "k": candidates}).scalars()) if terms else []
    )
    fused = fuse(vector_ids, text_ids)[:rerank]
    if not fused:
        return []
    rows = {r.id: r for r in conn.execute(_DETAILS_SQL, {"ids": fused})}
    found = [rows[cid] for cid in fused if cid in rows]
    scores = reranker.score(
        question, [f"{r.title} — {r.heading}\n{r.text}" if r.heading else r.text for r in found]
    )
    ranked = [
        Candidate(r.id, r.document_id, r.title, r.filename, r.heading, r.page, r.text, s)
        for r, s in zip(found, scores, strict=True)
    ]
    return sorted(ranked, key=lambda c: -c.score)
