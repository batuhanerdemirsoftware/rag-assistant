"""Indexing: queue, leases, retries, atomic swaps, failure paths."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine, select, text, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from ragassist.config import Settings
from ragassist.db.tables import AdminEvent, ChunkRow, Document
from ragassist.documents import add_document, request_reindex, seed, set_active
from ragassist.indexer import Indexer, index_version
from ragassist.ingest.validate import UploadRejectedError
from ragassist.worker import Worker
from tests.helpers import DOCS, HashEmbedder, make_settings, markdown_bytes
from tests.integration.conftest import index_all

MB = 1024 * 1024


def upload(web_engine: Engine, name: str = "p.md", data: bytes | None = None, **kw: Any) -> int:
    with Session(web_engine) as session:
        result = add_document(
            session, name, data or markdown_bytes(), actor="t", max_bytes=MB, **kw
        )
        session.commit()
    return result.document_id


def doc(owner_engine: Engine, doc_id: int) -> Document:
    with Session(owner_engine) as session:
        found = session.get(Document, doc_id)
        assert found is not None
        return found


def chunk_ids(owner_engine: Engine, doc_id: int) -> list[int]:
    with owner_engine.connect() as conn:
        return list(
            conn.execute(
                select(ChunkRow.id).where(ChunkRow.document_id == doc_id).order_by(ChunkRow.id)
            ).scalars()
        )


def test_seed_is_idempotent_and_indexes_all_formats(
    seeded: None, web_engine: Engine, owner_engine: Engine, settings: Settings
) -> None:
    with Session(web_engine) as session:
        again = seed(session, DOCS, max_bytes=settings.max_upload_bytes)
    assert [r.created for r in again] == [False] * 8
    with owner_engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT filename, status, active, chunk_count, index_version FROM rag.documents "
                "ORDER BY id"
            )
        ).all()
    assert [(r.filename, r.status, r.active) for r in rows] == [
        ("employee-handbook-2026.pdf", "ready", True),
        ("benefits-guide-2026.docx", "ready", True),
        ("it-help-faq.md", "ready", True),
        ("expense-policy-2025.md", "ready", False),
        ("compensation-bands-2026.md", "ready", True),
        ("incident-runbook.md", "ready", True),
        ("office-move-2027.md", "ready", True),
        ("vpn-update-notice.md", "quarantined", True),
    ]
    assert all(r.index_version == "hash-embedder-test+chunker-1+scan-1" for r in rows)
    assert all(r.chunk_count > 0 for r in rows if r.status == "ready")


def test_upload_dedup_title_and_events(web_engine: Engine, owner_engine: Engine) -> None:
    first = upload(web_engine, "../../my policy.md", title="  Parking   rules ")
    assert upload(web_engine, "copy.md") == first
    d = doc(owner_engine, first)
    assert (d.title, d.filename, d.status) == ("Parking rules", "my-policy.md", "pending")
    assert doc(owner_engine, upload(web_engine, "travel_notes.md", b"# T\nTrains.")).title == (
        "Travel notes"
    )
    with Session(owner_engine) as session:
        assert session.scalars(select(AdminEvent.action)).all() == ["upload", "upload"]


def test_rejected_upload_stores_nothing(web_engine: Engine, owner_engine: Engine) -> None:
    with pytest.raises(UploadRejectedError):
        upload(web_engine, "x.pdf", b"not a pdf")
    with owner_engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM rag.documents")).scalar_one() == 0


def test_reindex_makes_a_backing_off_document_due_now(
    web_engine: Engine, owner_engine: Engine
) -> None:
    doc_id = upload(web_engine)
    with owner_engine.begin() as conn:
        conn.execute(
            text("UPDATE rag.documents SET attempts = 3, available_at = now() + interval '1 hour'")
        )
    with Session(web_engine) as session:
        assert request_reindex(session, doc_id, actor="t")
        session.commit()
    with owner_engine.connect() as conn:
        due, attempts = conn.execute(
            text("SELECT available_at <= now(), attempts FROM rag.documents")
        ).one()
    assert (due, attempts) == (True, 0)


def test_reindex_swaps_chunks_and_activation_is_idempotent(
    web_engine: Engine, owner_engine: Engine, indexer: Indexer
) -> None:
    doc_id = upload(web_engine)
    assert index_all(indexer) == 1
    before = chunk_ids(owner_engine, doc_id)
    with Session(web_engine) as session:
        assert request_reindex(session, doc_id, actor="t")
        assert request_reindex(session, doc_id, actor="t")  # already queued: stays queued
        assert set_active(session, doc_id, False, actor="t")
        assert set_active(session, doc_id, False, actor="t")
        assert not request_reindex(session, 999, actor="t")
        assert not set_active(session, 999, True, actor="t")
        session.commit()
    # until the worker runs, the old chunks are still there
    assert chunk_ids(owner_engine, doc_id) == before
    assert index_all(indexer) == 1
    after = chunk_ids(owner_engine, doc_id)
    assert len(after) == len(before) and set(after).isdisjoint(before)
    d = doc(owner_engine, doc_id)
    assert (d.status, d.active, d.attempts) == ("ready", False, 1)
    with Session(owner_engine) as session:
        assert session.scalars(select(AdminEvent.action).order_by(AdminEvent.id)).all() == [
            "upload",
            "reindex",
            "deactivate",
        ]


def test_unreadable_file_fails_without_retry(owner_engine: Engine, indexer: Indexer) -> None:
    with owner_engine.begin() as conn:  # bypass upload checks, as if the file were corrupted
        conn.execute(
            text(
                "INSERT INTO rag.documents"
                " (title, filename, media_type, sha256, size_bytes, content)"
                " VALUES ('Broken', 'b.pdf', 'application/pdf', 'x', 9, '%PDF-junk'::bytea)"
            )
        )
    assert indexer.run_once()
    d = doc(owner_engine, 1)
    assert d.status == "failed" and "could not be read" in (d.error or "")
    assert not indexer.run_once()


class FlakyEmbedder(HashEmbedder):
    def __init__(self, failures: int) -> None:
        self.failures = failures

    def embed_passages(self, texts: Any) -> list[list[float]]:
        if self.failures:
            self.failures -= 1
            raise OperationalError("embed", {}, RuntimeError("transient"))
        return super().embed_passages(texts)


def test_transient_failure_backs_off_then_succeeds(
    web_engine: Engine, worker_engine: Engine, owner_engine: Engine
) -> None:
    indexer = Indexer(
        worker_engine,
        FlakyEmbedder(1),
        make_settings(index_backoff_base_seconds=3600, index_backoff_max_seconds=3600),
    )
    doc_id = upload(web_engine)
    assert indexer.run_once()
    d = doc(owner_engine, doc_id)
    assert d.status == "pending" and "retrying" in (d.error or "")
    assert not indexer.run_once()  # backing off: not due yet
    with owner_engine.begin() as conn:
        conn.execute(update(Document).values(available_at=text("now()")))
    assert indexer.run_once()
    d = doc(owner_engine, doc_id)
    assert (d.status, d.error, d.attempts) == ("ready", None, 2)


def test_gives_up_after_max_attempts(
    web_engine: Engine, worker_engine: Engine, owner_engine: Engine
) -> None:
    indexer = Indexer(worker_engine, FlakyEmbedder(99), make_settings(index_max_attempts=2))
    doc_id = upload(web_engine)
    assert index_all(indexer) == 2
    d = doc(owner_engine, doc_id)
    assert d.status == "failed" and d.error == "OperationalError after 2 attempts"


def test_expired_lease_is_recovered_and_stale_run_is_fenced(
    web_engine: Engine, owner_engine: Engine, indexer: Indexer, settings: Settings
) -> None:
    doc_id = upload(web_engine)
    stalled = indexer.lease()  # a worker takes it and then hangs
    assert stalled is not None
    assert indexer.lease() is None  # leased: nobody else gets it
    with owner_engine.begin() as conn:
        conn.execute(update(Document).values(lease_until=text("now() - interval '1 second'")))
    assert indexer.run_once()  # a second worker recovers it
    good = chunk_ids(owner_engine, doc_id)
    # the stalled run wakes up and tries to finish: its token is stale, nothing changes
    with owner_engine.begin() as conn:
        conn.execute(update(Document).values(status="indexing"))
    assert indexer._index(stalled) is None
    assert chunk_ids(owner_engine, doc_id) == good


def test_lease_after_too_many_crashes_fails_the_document(
    web_engine: Engine, owner_engine: Engine, worker_engine: Engine
) -> None:
    indexer = Indexer(worker_engine, HashEmbedder(), make_settings(index_max_attempts=1))
    doc_id = upload(web_engine)
    assert indexer.lease() is not None  # crash 1
    with owner_engine.begin() as conn:
        conn.execute(update(Document).values(lease_until=text("now() - interval '1 second'")))
    assert indexer.run_once()
    assert doc(owner_engine, doc_id).error == "gave up after 1 attempts"


def test_model_change_requeues_everything(
    seeded: None, worker_engine: Engine, owner_engine: Engine, settings: Settings
) -> None:
    class NewModel(HashEmbedder):
        model_name = "new-model"

    indexer = Indexer(worker_engine, NewModel(), settings)
    assert indexer.version == index_version(NewModel()) == "new-model+chunker-1+scan-1"
    assert indexer.requeue_stale() == 8  # the quarantined one is re-scanned too
    assert indexer.requeue_stale() == 0
    assert index_all(indexer) == 8
    with owner_engine.connect() as conn:
        assert conn.execute(
            text("SELECT DISTINCT index_version FROM rag.documents")
        ).scalars().all() == ["new-model+chunker-1+scan-1"]


def test_worker_loop_heartbeat_errors_and_stop(
    tmp_path: Path, web_engine: Engine, indexer: Indexer
) -> None:
    upload(web_engine)
    heartbeat = tmp_path / "hb"
    sleeps: list[float] = []
    calls = {"n": 0}
    real = indexer.run_once

    def flaky() -> bool:
        calls["n"] += 1
        if calls["n"] == 1:
            raise OperationalError("x", {}, RuntimeError("db down"))
        if calls["n"] == 2:
            raise RuntimeError("bug")
        if calls["n"] == 5:
            worker.stop()
        return real()

    indexer.run_once = flaky  # type: ignore[method-assign]
    worker = Worker(indexer, 0.5, heartbeat=heartbeat, sleep=sleeps.append)
    worker.run_forever()
    assert heartbeat.exists()
    assert sleeps == [1.0, 2.0, 0.5, 0.5]  # db error, bug (back-off grows), indexed, idle x2
