"""Indexing: parse an uploaded file, chunk it, embed the chunks and swap them in.

Documents are their own job queue. A worker leases one (`FOR UPDATE SKIP LOCKED`), so
several workers never index the same file, and a crashed worker's lease simply expires.
The lease token is a fencing token: a stalled run that wakes up after its document was
re-leased cannot overwrite the newer run's chunks.

The swap (delete old chunks, insert new ones, mark ready) is one transaction, so a
question never sees a half-indexed document.

Before anything is embedded, the raw file is scanned for planted instructions and
hidden text (`ragassist.ingest.scan`). A document with findings is quarantined: its
chunks are removed and it is never retrieved, until an admin who has read the findings
releases it (`scan_override`) or deletes it.
"""

from __future__ import annotations

import random
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import Engine, delete, func, insert, select, text, update

from ragassist.config import Settings
from ragassist.db.tables import ChunkRow, Document
from ragassist.ingest.chunker import CHUNKER_VERSION, chunk_sections
from ragassist.ingest.loaders import load_sections
from ragassist.ingest.scan import SCANNER_VERSION, Finding, scan, summary
from ragassist.ingest.validate import UploadRejectedError, check_upload
from ragassist.logging import get_logger
from ragassist.models import Embedder

log = get_logger(__name__)


def _finding(raw: dict[str, str]) -> Finding:
    return Finding(raw["kind"], raw["excerpt"])


_LEASE = text(
    """
    UPDATE rag.documents d
       SET status = 'indexing', lease_token = d.lease_token + 1, attempts = d.attempts + 1,
           lease_until = now() + make_interval(secs => :lease_seconds), updated_at = now()
     WHERE d.id = (
           SELECT id FROM rag.documents
            WHERE (status = 'pending' AND available_at <= now())
               OR (status = 'indexing' AND lease_until < now())
            ORDER BY available_at, id
            LIMIT 1
              FOR UPDATE SKIP LOCKED)
    RETURNING d.id, d.lease_token, d.attempts, d.title, d.filename
    """
)


def index_version(embedder: Embedder) -> str:
    """Identify how chunks were made; a change makes the worker re-index everything."""
    return f"{embedder.model_name}+chunker-{CHUNKER_VERSION}+scan-{SCANNER_VERSION}"


@dataclass(frozen=True)
class Lease:
    """A document this worker may index, valid while `token` is still current."""

    document_id: int
    token: int
    attempts: int
    title: str
    filename: str


class Indexer:
    """Runs one indexing step at a time; the worker loop calls `run_once` repeatedly."""

    def __init__(
        self,
        engine: Engine,
        embedder: Embedder,
        settings: Settings,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.engine = engine
        self.embedder = embedder
        self.settings = settings
        self.version = index_version(embedder)
        self.now = now

    def requeue_stale(self) -> int:
        """Queue every indexed document made with another model, chunker or scanner version."""
        with self.engine.begin() as conn:
            ids = conn.execute(
                update(Document)
                .where(
                    Document.status.in_(("ready", "quarantined")),
                    Document.index_version.is_distinct_from(self.version),
                )
                .values(status="pending", attempts=0, available_at=func.now())
                .returning(Document.id)
            ).all()
        if ids:
            log.info("index.requeued_stale", documents=len(ids), version=self.version)
        return len(ids)

    def lease(self) -> Lease | None:
        """Take the next document that is due, or a stalled one whose lease expired."""
        with self.engine.begin() as conn:
            row = conn.execute(_LEASE, {"lease_seconds": self.settings.lease_seconds}).first()
        return None if row is None else Lease(*row)

    def run_once(self) -> bool:
        """Index one document if any is due. Returns True if there was work."""
        lease = self.lease()
        if lease is None:
            return False
        if lease.attempts > self.settings.index_max_attempts:
            self._fail(lease, f"gave up after {lease.attempts - 1} attempts")
            return True
        try:
            count = self._index(lease)
        except UploadRejectedError as exc:  # the file itself is the problem: do not retry
            self._fail(lease, str(exc))
        except Exception as exc:
            self._retry_later(lease, exc)
        else:
            if count is not None:
                log.info("index.done", document_id=lease.document_id, chunks=count)
        return True

    def _index(self, lease: Lease) -> int | None:
        """Parse, chunk, embed and swap in; None if the lease was lost meanwhile."""
        with self.engine.connect() as conn:
            content, override = conn.execute(
                select(Document.content, Document.scan_override).where(
                    Document.id == lease.document_id
                )
            ).one()
        upload = check_upload(lease.filename, content, self.settings.max_upload_bytes)
        sections = load_sections(  # parses (and rejects) the file before the scan reads it
            upload, self.settings.max_pdf_pages, self.settings.max_extracted_chars
        )
        findings = [f.to_json() for f in scan(upload, sections)]
        if findings and not override:
            return self._quarantine(lease, findings)
        chunks = chunk_sections(sections)
        vectors = self.embedder.embed_passages([c.embedding_text(lease.title) for c in chunks])
        with self.engine.begin() as conn:
            still_ours = conn.execute(
                select(Document.id)
                .where(
                    Document.id == lease.document_id,
                    Document.lease_token == lease.token,
                    Document.status == "indexing",
                )
                .with_for_update()
            ).first()
            if still_ours is None:
                log.warning("index.lease_lost", document_id=lease.document_id)
                return None
            conn.execute(delete(ChunkRow).where(ChunkRow.document_id == lease.document_id))
            conn.execute(
                insert(ChunkRow),
                [
                    {
                        "document_id": lease.document_id,
                        "ordinal": c.ordinal,
                        "heading": c.heading,
                        "page": c.page,
                        "text": c.text,
                        "embedding": v,
                    }
                    for c, v in zip(chunks, vectors, strict=True)
                ],
            )
            conn.execute(
                update(Document)
                .where(Document.id == lease.document_id)
                .values(
                    status="ready",
                    findings=findings,
                    chunk_count=len(chunks),
                    index_version=self.version,
                    error=None,
                    lease_until=None,
                    indexed_at=func.now(),
                    updated_at=func.now(),
                )
            )
        return len(chunks)

    def _quarantine(self, lease: Lease, findings: list[dict[str, str]]) -> int | None:
        """Hold the document back: no chunks, status `quarantined`, findings stored."""
        with self.engine.begin() as conn:
            held = conn.execute(
                update(Document)
                .where(
                    Document.id == lease.document_id,
                    Document.lease_token == lease.token,
                    Document.status == "indexing",
                )
                .values(
                    status="quarantined",
                    findings=findings,
                    chunk_count=0,
                    index_version=self.version,
                    error=None,
                    lease_until=None,
                    updated_at=func.now(),
                )
                .returning(Document.id)
            ).first()
            if held is None:
                log.warning("index.lease_lost", document_id=lease.document_id)
                return None
            conn.execute(delete(ChunkRow).where(ChunkRow.document_id == lease.document_id))
        kinds = summary([_finding(f) for f in findings])
        log.warning("index.quarantined", document_id=lease.document_id, findings=kinds)
        return 0

    def _finish(self, lease: Lease, **values: object) -> None:
        """Update the document only if this run still holds the lease."""
        with self.engine.begin() as conn:
            conn.execute(
                update(Document)
                .where(
                    Document.id == lease.document_id,
                    Document.lease_token == lease.token,
                    Document.status == "indexing",
                )
                .values(lease_until=None, updated_at=func.now(), **values)
            )

    def _fail(self, lease: Lease, reason: str) -> None:
        log.warning("index.failed", document_id=lease.document_id, reason=reason)
        self._finish(lease, status="failed", error=reason[:500])

    def _retry_later(self, lease: Lease, exc: Exception) -> None:
        if lease.attempts >= self.settings.index_max_attempts:
            self._fail(lease, f"{type(exc).__name__} after {lease.attempts} attempts")
            return
        delay = min(
            self.settings.index_backoff_max_seconds,
            self.settings.index_backoff_base_seconds * 2 ** (lease.attempts - 1),
        ) * random.uniform(0.5, 1.0)  # noqa: S311 - jitter, not crypto
        log.warning(
            "index.retry",
            document_id=lease.document_id,
            attempt=lease.attempts,
            error=type(exc).__name__,
            delay_seconds=round(delay, 1),
        )
        self._finish(
            lease,
            status="pending",
            error=f"{type(exc).__name__} (attempt {lease.attempts}, retrying)",
            available_at=self.now() + timedelta(seconds=delay),
        )
