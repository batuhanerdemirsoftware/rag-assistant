"""SQLAlchemy models. Privileges live in the migrations; roles in docker/db/init-roles.sh."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Computed,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, TSVECTOR
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from ragassist.models import EMBEDDING_DIM

SCHEMA = "rag"
DOCUMENT_STATUSES = (
    "pending",  # waiting for the indexing worker (new upload or re-index request)
    "indexing",  # leased by a worker
    "ready",  # chunks are searchable (if the document is active)
    "failed",  # unreadable file, or retries exhausted; `error` says why
    "quarantined",  # the ingestion scan found instructions or hidden text; needs a review
)
OUTCOMES = ("answered", "refused")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


class Base(DeclarativeBase):
    """Declarative base bound to the `rag` schema."""


class Document(Base):
    """An uploaded file. The original bytes are kept so it can be re-indexed later."""

    __tablename__ = "documents"
    __table_args__ = (
        CheckConstraint(_in("status", DOCUMENT_STATUSES), name="documents_status"),
        {"schema": SCHEMA},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(String(200))
    filename: Mapped[str] = mapped_column(String(200))
    media_type: Mapped[str] = mapped_column(String(100))
    sha256: Mapped[str] = mapped_column(String(64), unique=True)
    size_bytes: Mapped[int] = mapped_column(Integer)
    content: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)
    active: Mapped[bool] = mapped_column(Boolean, server_default="true")
    status: Mapped[str] = mapped_column(String(20), server_default="pending")
    chunk_count: Mapped[int] = mapped_column(Integer, server_default="0")
    index_version: Mapped[str | None] = mapped_column(String(100))
    error: Mapped[str | None] = mapped_column(Text)
    attempts: Mapped[int] = mapped_column(Integer, server_default="0")
    lease_token: Mapped[int] = mapped_column(Integer, server_default="0")
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    available_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    indexed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Who may retrieve it (empty: nobody), and what the ingestion scan found.
    access_groups: Mapped[list[str]] = mapped_column(ARRAY(String(50)), server_default="{}")
    findings: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, server_default="[]")
    scan_override: Mapped[bool] = mapped_column(Boolean, server_default="false")
    reviewed_by: Mapped[str | None] = mapped_column(String(100))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Group(Base):
    """A set of people who may read the same documents (e.g. `people-team`)."""

    __tablename__ = "groups"
    __table_args__ = {"schema": SCHEMA}  # noqa: RUF012 - SQLAlchemy convention

    name: Mapped[str] = mapped_column(String(50), primary_key=True)
    label: Mapped[str] = mapped_column(String(100))


class User(Base):
    """Someone who can sign in. Managed by the schema owner (`rag users`), read by web."""

    __tablename__ = "users"
    __table_args__ = {"schema": SCHEMA}  # noqa: RUF012 - SQLAlchemy convention

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(100), unique=True)
    display_name: Mapped[str] = mapped_column(String(100))
    password_hash: Mapped[str] = mapped_column(Text)
    is_admin: Mapped[bool] = mapped_column(Boolean, server_default="false")
    active: Mapped[bool] = mapped_column(Boolean, server_default="true")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class UserGroup(Base):
    """Membership of a user in a group."""

    __tablename__ = "user_groups"
    __table_args__ = {"schema": SCHEMA}  # noqa: RUF012 - SQLAlchemy convention

    user_id: Mapped[int] = mapped_column(
        ForeignKey(f"{SCHEMA}.users.id", ondelete="CASCADE"), primary_key=True
    )
    group_name: Mapped[str] = mapped_column(
        ForeignKey(f"{SCHEMA}.groups.name", ondelete="CASCADE"), primary_key=True
    )


class ChunkRow(Base):
    """A retrievable, citable piece of a document."""

    __tablename__ = "chunks"
    __table_args__ = (
        UniqueConstraint("document_id", "ordinal", name="chunks_document_ordinal"),
        Index(
            "chunks_embedding_hnsw",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
        Index("chunks_tsv_gin", "tsv", postgresql_using="gin"),
        {"schema": SCHEMA},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    document_id: Mapped[int] = mapped_column(
        ForeignKey(f"{SCHEMA}.documents.id", ondelete="CASCADE"), index=True
    )
    ordinal: Mapped[int] = mapped_column(Integer)
    heading: Mapped[str] = mapped_column(Text)
    page: Mapped[int | None] = mapped_column(Integer)
    text: Mapped[str] = mapped_column(Text)
    embedding: Mapped[Any] = mapped_column(Vector(EMBEDDING_DIM))
    tsv: Mapped[Any] = mapped_column(
        TSVECTOR,
        Computed("to_tsvector('english', heading || ' ' || text)", persisted=True),
    )


class Question(Base):
    """Every question asked in the chat, with the outcome and what was cited."""

    __tablename__ = "questions"
    __table_args__ = (
        CheckConstraint(_in("outcome", OUTCOMES), name="questions_outcome"),
        {"schema": SCHEMA},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    asked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    question: Mapped[str] = mapped_column(Text)
    outcome: Mapped[str] = mapped_column(String(20))
    reason: Mapped[str | None] = mapped_column(String(50))
    answer: Mapped[str | None] = mapped_column(Text)
    citations: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, server_default="[]")
    top_score: Mapped[float | None] = mapped_column(Float)
    provider: Mapped[str] = mapped_column(String(50))
    input_tokens: Mapped[int] = mapped_column(Integer, server_default="0")
    output_tokens: Mapped[int] = mapped_column(Integer, server_default="0")
    latency_ms: Mapped[int] = mapped_column(Integer)
    asked_by: Mapped[str | None] = mapped_column(String(100))


class Escalation(Base):
    """A question handed to a person, at most one per question."""

    __tablename__ = "escalations"
    __table_args__ = (
        CheckConstraint("status IN ('open', 'resolved')", name="escalations_status"),
        {"schema": SCHEMA},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    question_id: Mapped[int] = mapped_column(
        ForeignKey(f"{SCHEMA}.questions.id", ondelete="CASCADE"), unique=True
    )
    note: Mapped[str | None] = mapped_column(String(1000))
    status: Mapped[str] = mapped_column(String(20), server_default="open")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolved_by: Mapped[str | None] = mapped_column(String(100))


class LlmUsage(Base):
    """Tokens spent per UTC day (the daily budget is checked against this)."""

    __tablename__ = "llm_usage"
    __table_args__ = {"schema": SCHEMA}  # noqa: RUF012 - SQLAlchemy convention

    day: Mapped[date] = mapped_column(Date, primary_key=True)
    tokens: Mapped[int] = mapped_column(BigInteger, server_default="0")


class AdminEvent(Base):
    """Who changed which document, and how (uploads, activation, re-index requests)."""

    __tablename__ = "admin_events"
    __table_args__ = {"schema": SCHEMA}  # noqa: RUF012 - SQLAlchemy convention

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    actor: Mapped[str] = mapped_column(String(100))
    action: Mapped[str] = mapped_column(String(50))
    document_id: Mapped[int | None] = mapped_column(BigInteger)
    detail: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default="{}")
