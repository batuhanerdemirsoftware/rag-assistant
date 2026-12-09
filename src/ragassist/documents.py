"""Document administration: upload, access groups, activate/deactivate, re-index, release.

Used by the web UI, the admin API and the CLI, always as the `rag_web` role.

Every change is idempotent: the same file uploaded twice is stored once (by SHA-256),
and asking to re-index a document that is already queued changes nothing.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

import yaml
from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from ragassist.db.tables import AdminEvent, Document
from ragassist.ingest.validate import check_upload


@dataclass(frozen=True)
class AddResult:
    """Outcome of an upload: the document id and whether it was new."""

    document_id: int
    created: bool


def _event(session: Session, actor: str, action: str, doc_id: int | None, **detail: Any) -> None:
    session.add(AdminEvent(actor=actor, action=action, document_id=doc_id, detail=detail))


def default_title(filename: str) -> str:
    """'employee-handbook.pdf' -> 'Employee handbook'."""
    stem = PurePosixPath(filename).stem.replace("-", " ").replace("_", " ").strip()
    return (stem[:1].upper() + stem[1:])[:200] or "Untitled document"


def add_document(
    session: Session,
    filename: str,
    data: bytes,
    *,
    actor: str,
    max_bytes: int,
    title: str | None = None,
    active: bool = True,
    access_groups: Sequence[str] = (),
) -> AddResult:
    """Validate and store an upload; the worker indexes it. Raises `UploadRejectedError`.

    `access_groups` are the groups that may retrieve it; with none, nobody can until an
    admin sets them. An unknown group name is rejected by the database.
    """
    upload = check_upload(filename, data, max_bytes)
    digest = hashlib.sha256(upload.data).hexdigest()
    clean_title = " ".join((title or "").split())[:200] or default_title(upload.filename)
    new_id = session.execute(
        insert(Document)
        .values(
            title=clean_title,
            filename=upload.filename,
            media_type=upload.media_type,
            sha256=digest,
            size_bytes=len(upload.data),
            content=upload.data,
            active=active,
            access_groups=sorted(set(access_groups)),
        )
        .on_conflict_do_nothing(index_elements=["sha256"])
        .returning(Document.id)
    ).scalar_one_or_none()
    if new_id is not None:
        _event(
            session, actor, "upload", new_id, filename=upload.filename, sha256=digest,
            access_groups=sorted(set(access_groups)),
        )  # fmt: skip
        return AddResult(new_id, True)
    existing = session.execute(select(Document.id).where(Document.sha256 == digest)).scalar_one()
    return AddResult(existing, False)


def set_active(session: Session, document_id: int, active: bool, *, actor: str) -> bool:
    """Include or exclude a document from answers. Returns False if it does not exist."""
    changed = session.execute(
        update(Document)
        .where(Document.id == document_id, Document.active.is_not(active))
        .values(active=active, updated_at=func.now())
        .returning(Document.id)
    ).scalar_one_or_none()
    if changed is not None:
        _event(session, actor, "activate" if active else "deactivate", document_id)
        return True
    return session.get(Document, document_id) is not None


def set_access(session: Session, document_id: int, groups: Sequence[str], *, actor: str) -> bool:
    """Replace the groups that may retrieve a document. Takes effect on the next question.

    Returns False if the document does not exist; an unknown group raises IntegrityError.
    """
    wanted = sorted(set(groups))
    changed = session.execute(
        update(Document)
        .where(Document.id == document_id)
        .values(access_groups=wanted, updated_at=func.now())
        .returning(Document.id)
    ).scalar_one_or_none()
    if changed is None:
        return False
    _event(session, actor, "set_access", document_id, access_groups=wanted)
    return True


def release(session: Session, document_id: int, *, actor: str) -> bool:
    """Index a quarantined document anyway, after an admin has read its findings.

    The findings stay on the document (and in the audit log); the override survives
    re-indexing of the same file. Returns False unless the document was quarantined.
    """
    released = session.execute(
        update(Document)
        .where(Document.id == document_id, Document.status == "quarantined")
        .values(
            status="pending",
            scan_override=True,
            reviewed_by=actor,
            reviewed_at=func.now(),
            attempts=0,
            available_at=func.now(),
            updated_at=func.now(),
        )
        .returning(Document.id)
    ).scalar_one_or_none()
    if released is None:
        return False
    _event(session, actor, "release", document_id)
    return True


def request_reindex(session: Session, document_id: int, *, actor: str) -> bool:
    """Queue a document for indexing again (for example after a failure).

    A pending document that is waiting out a back-off becomes due at once. The current
    chunks stay searchable until the worker swaps in the new ones.
    Returns False if the document does not exist.
    """
    queued = session.execute(
        update(Document)
        .where(
            Document.id == document_id,
            or_(
                Document.status.in_(("ready", "failed", "quarantined")),
                and_(Document.status == "pending", Document.available_at > func.now()),
            ),
        )
        .values(status="pending", attempts=0, error=None, available_at=func.now())
        .returning(Document.id)
    ).scalar_one_or_none()
    if queued is not None:
        _event(session, actor, "reindex", document_id)
        return True
    return session.get(Document, document_id) is not None


def list_documents(session: Session) -> list[Document]:
    """All documents, newest first."""
    return list(session.scalars(select(Document).order_by(Document.id.desc())))


def seed(session: Session, directory: Path, *, max_bytes: int) -> list[AddResult]:
    """Load the documents listed in `<directory>/manifest.yaml` (idempotent).

    A document that already exists keeps its current active flag: an admin's later
    change is never undone by re-running the seed.
    """
    manifest = yaml.safe_load((directory / "manifest.yaml").read_text(encoding="utf-8"))
    results = []
    for entry in manifest["documents"]:
        path = directory / str(entry["file"])
        results.append(
            add_document(
                session,
                path.name,
                path.read_bytes(),
                actor="seed",
                max_bytes=max_bytes,
                title=str(entry.get("title") or ""),
                active=bool(entry.get("active", True)),
                access_groups=[str(g) for g in entry.get("groups", ["all-staff"])],
            )
        )
    return results
