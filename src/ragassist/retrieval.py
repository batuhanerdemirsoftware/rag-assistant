"""Hybrid retrieval: pgvector similarity + PostgreSQL full-text, fused, then reranked.

1. Vector search (HNSW, cosine) finds paraphrases ("vacation" vs "annual leave").
2. Full-text search finds exact terms the embedding may blur (product names, "VPN").
3. Reciprocal-rank fusion merges both lists without comparing their incomparable scores.
4. A cross-encoder reads question and chunk together and scores the fused top N; that
   score orders the result and is what the answer guard trusts.

Only chunks of *active*, non-quarantined documents that share a group with the person
asking are searched. That filter is part of each SQL query below (the join condition),
so it shapes the ranking itself: the top k are the best chunks the person may read,
never the best chunks overall with the forbidden ones removed afterwards. The same
groups go into the `rag.groups` transaction setting, which the row-level security
policy on `rag.chunks` checks independently (migration 0002).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from pgvector.sqlalchemy import Vector
from sqlalchemy import Connection, bindparam, text

from ragassist.access import Principal
from ragassist.models import EMBEDDING_DIM, Embedder, Reranker
from ragassist.text import STOPWORDS

RRF_K = 60
_TERM = re.compile(r"[a-z0-9]+")

# Every query joins only the documents the person may read: active, not quarantined,
# and sharing a group with them. The same condition, written out in each query.
_VECTOR_SQL = text(
    """
    SELECT c.id
      FROM rag.chunks c JOIN rag.documents d
        ON d.id = c.document_id AND d.active AND d.status <> 'quarantined'
       AND d.access_groups && CAST(:groups AS varchar[])
     ORDER BY c.embedding <=> :q
     LIMIT :k
    """
).bindparams(bindparam("q", type_=Vector(EMBEDDING_DIM)))

_TEXT_SQL = text(
    """
    SELECT c.id
      FROM rag.chunks c JOIN rag.documents d
        ON d.id = c.document_id AND d.active AND d.status <> 'quarantined'
       AND d.access_groups && CAST(:groups AS varchar[]),
           to_tsquery('english', :terms) query
     WHERE c.tsv @@ query
     ORDER BY ts_rank_cd(c.tsv, query) DESC, c.id
     LIMIT :k
    """
)

_DETAILS_SQL = text(
    """
    SELECT c.id, c.document_id, d.title, d.filename, d.access_groups, c.heading, c.page, c.text
      FROM rag.chunks c JOIN rag.documents d
        ON d.id = c.document_id AND d.active AND d.status <> 'quarantined'
       AND d.access_groups && CAST(:groups AS varchar[])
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
    access_groups: tuple[str, ...] = ()  # who may read the document (shown with citations)

    @property
    def label(self) -> str:
        """Human-readable source, e.g. 'Employee handbook / 3.1 Annual leave (p. 4)'."""
        parts = [self.title]
        heading = self.heading
        if heading.startswith(self.title + " > "):  # a Markdown H1 that repeats the title
            heading = heading[len(self.title) + 3 :]
        if heading and heading != self.title:
            parts.append(heading)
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
    principal: Principal,
    candidates: int,
    rerank: int,
) -> list[Candidate]:
    """Return up to `rerank` chunks the principal may read, best first, reranked.

    Call inside a transaction (`engine.begin()`): the group setting is transaction-local.
    """
    if not principal.groups:
        return []  # no groups, nothing to read (the queries would return nothing anyway)
    groups = list(principal.groups)
    conn.execute(text("SELECT set_config('rag.groups', :g, true)"), {"g": principal.group_setting})
    # Iterative index scans keep returning rows when the access filter removes some.
    conn.execute(text("SET LOCAL hnsw.ef_search = 100"))
    conn.execute(text("SET LOCAL hnsw.iterative_scan = relaxed_order"))
    query_vector = embedder.embed_query(question)
    vector_ids = list(
        conn.execute(_VECTOR_SQL, {"q": query_vector, "k": candidates, "groups": groups}).scalars()
    )
    terms = tsquery_terms(question)
    text_ids = (
        list(conn.execute(_TEXT_SQL, {"terms": terms, "k": candidates, "groups": groups}).scalars())
        if terms
        else []
    )
    fused = fuse(vector_ids, text_ids)[:rerank]
    if not fused:
        return []
    rows = {r.id: r for r in conn.execute(_DETAILS_SQL, {"ids": fused, "groups": groups})}
    found = [rows[cid] for cid in fused if cid in rows]
    scores = reranker.score(
        question, [f"{r.title} — {r.heading}\n{r.text}" if r.heading else r.text for r in found]
    )
    ranked = [
        Candidate(
            r.id,
            r.document_id,
            r.title,
            r.filename,
            r.heading,
            r.page,
            r.text,
            s,
            tuple(r.access_groups),
        )
        for r, s in zip(found, scores, strict=True)
    ]
    return sorted(ranked, key=lambda c: -c.score)
