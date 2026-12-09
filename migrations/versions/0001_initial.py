"""Initial schema, vector and full-text indexes, least-privilege grants.

Revision ID: 0001
Revises:
Create Date: 2026-12-08
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR

from ragassist.db.tables import OUTCOMES

# Frozen copy: later revisions change the allowed statuses (0002 adds "quarantined").
DOCUMENT_STATUSES = ("pending", "indexing", "ready", "failed")

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

S = "rag"
TZ = sa.DateTime(timezone=True)
NOW = sa.text("now()")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


# Column-level grants: each role can change only what its job needs.
GRANTS = f"""
    REVOKE ALL ON ALL TABLES IN SCHEMA {S} FROM PUBLIC;

    -- indexing worker: reads the stored file, replaces chunks, reports status
    GRANT SELECT ON {S}.documents TO rag_worker;
    GRANT UPDATE (status, chunk_count, index_version, error, attempts, lease_token,
                  lease_until, available_at, indexed_at, updated_at) ON {S}.documents TO rag_worker;
    GRANT SELECT, INSERT, DELETE ON {S}.chunks TO rag_worker;
    GRANT USAGE ON SEQUENCE {S}.chunks_id_seq TO rag_worker;

    -- web: may add documents and request re-indexing, never write chunks or read file bytes
    GRANT SELECT (id, title, filename, media_type, sha256, size_bytes, active, status,
                  chunk_count, index_version, error, attempts, lease_token, lease_until,
                  available_at, created_at, updated_at, indexed_at) ON {S}.documents TO rag_web;
    GRANT INSERT (title, filename, media_type, sha256, size_bytes, content, active)
          ON {S}.documents TO rag_web;
    GRANT UPDATE (title, active, status, attempts, error, available_at, updated_at)
          ON {S}.documents TO rag_web;
    GRANT USAGE ON SEQUENCE {S}.documents_id_seq TO rag_web;
    GRANT SELECT ON {S}.chunks TO rag_web;
    GRANT SELECT, INSERT ON {S}.questions TO rag_web;
    GRANT USAGE ON SEQUENCE {S}.questions_id_seq TO rag_web;
    GRANT SELECT, INSERT ON {S}.escalations TO rag_web;
    GRANT UPDATE (status, resolved_at, resolved_by) ON {S}.escalations TO rag_web;
    GRANT USAGE ON SEQUENCE {S}.escalations_id_seq TO rag_web;
    GRANT SELECT, INSERT, UPDATE ON {S}.llm_usage TO rag_web;
    GRANT SELECT, INSERT ON {S}.admin_events TO rag_web;
    GRANT USAGE ON SEQUENCE {S}.admin_events_id_seq TO rag_web;
"""


def upgrade() -> None:
    op.create_table(
        "documents",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("filename", sa.String(200), nullable=False),
        sa.Column("media_type", sa.String(100), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False, unique=True),
        sa.Column("size_bytes", sa.Integer, nullable=False),
        sa.Column("content", sa.LargeBinary, nullable=False),
        sa.Column("active", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("status", sa.String(20), nullable=False, server_default="pending"),
        sa.Column("chunk_count", sa.Integer, nullable=False, server_default="0"),
        sa.Column("index_version", sa.String(100)),
        sa.Column("error", sa.Text),
        sa.Column("attempts", sa.Integer, nullable=False, server_default="0"),
        sa.Column("lease_token", sa.Integer, nullable=False, server_default="0"),
        sa.Column("lease_until", TZ),
        sa.Column("available_at", TZ, nullable=False, server_default=NOW),
        sa.Column("created_at", TZ, nullable=False, server_default=NOW),
        sa.Column("updated_at", TZ, nullable=False, server_default=NOW),
        sa.Column("indexed_at", TZ),
        sa.CheckConstraint(_in("status", DOCUMENT_STATUSES), name="documents_status"),
        schema=S,
    )
    op.create_index("documents_queue", "documents", ["status", "available_at"], schema=S)

    op.create_table(
        "chunks",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column(
            "document_id",
            sa.BigInteger,
            sa.ForeignKey(f"{S}.documents.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("ordinal", sa.Integer, nullable=False),
        sa.Column("heading", sa.Text, nullable=False),
        sa.Column("page", sa.Integer),
        sa.Column("text", sa.Text, nullable=False),
        sa.Column("embedding", Vector(384), nullable=False),
        sa.Column(
            "tsv",
            TSVECTOR,
            sa.Computed("to_tsvector('english', heading || ' ' || text)", persisted=True),
        ),
        sa.UniqueConstraint("document_id", "ordinal", name="chunks_document_ordinal"),
        schema=S,
    )
    op.create_index("ix_rag_chunks_document_id", "chunks", ["document_id"], schema=S)
    op.create_index(
        "chunks_embedding_hnsw",
        "chunks",
        ["embedding"],
        schema=S,
        postgresql_using="hnsw",
        postgresql_ops={"embedding": "vector_cosine_ops"},
    )
    op.create_index("chunks_tsv_gin", "chunks", ["tsv"], schema=S, postgresql_using="gin")

    op.create_table(
        "questions",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("asked_at", TZ, nullable=False, server_default=NOW),
        sa.Column("question", sa.Text, nullable=False),
        sa.Column("outcome", sa.String(20), nullable=False),
        sa.Column("reason", sa.String(50)),
        sa.Column("answer", sa.Text),
        sa.Column("citations", JSONB, nullable=False, server_default="[]"),
        sa.Column("top_score", sa.Float),
        sa.Column("provider", sa.String(50), nullable=False),
        sa.Column("input_tokens", sa.Integer, nullable=False, server_default="0"),
        sa.Column("output_tokens", sa.Integer, nullable=False, server_default="0"),
        sa.Column("latency_ms", sa.Integer, nullable=False),
        sa.CheckConstraint(_in("outcome", OUTCOMES), name="questions_outcome"),
        schema=S,
    )

    op.create_table(
        "escalations",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column(
            "question_id",
            sa.BigInteger,
            sa.ForeignKey(f"{S}.questions.id", ondelete="CASCADE"),
            nullable=False,
            unique=True,
        ),
        sa.Column("note", sa.String(1000)),
        sa.Column("status", sa.String(20), nullable=False, server_default="open"),
        sa.Column("created_at", TZ, nullable=False, server_default=NOW),
        sa.Column("resolved_at", TZ),
        sa.Column("resolved_by", sa.String(100)),
        sa.CheckConstraint("status IN ('open', 'resolved')", name="escalations_status"),
        schema=S,
    )

    op.create_table(
        "llm_usage",
        sa.Column("day", sa.Date, primary_key=True),
        sa.Column("tokens", sa.BigInteger, nullable=False, server_default="0"),
        schema=S,
    )

    op.create_table(
        "admin_events",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("at", TZ, nullable=False, server_default=NOW),
        sa.Column("actor", sa.String(100), nullable=False),
        sa.Column("action", sa.String(50), nullable=False),
        sa.Column("document_id", sa.BigInteger),
        sa.Column("detail", JSONB, nullable=False, server_default="{}"),
        schema=S,
    )

    op.execute(GRANTS)


def downgrade() -> None:
    for table in ("admin_events", "llm_usage", "escalations", "questions", "chunks", "documents"):
        op.drop_table(table, schema=S)
