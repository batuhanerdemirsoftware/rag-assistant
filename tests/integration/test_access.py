"""Document-level access: people never retrieve, see or get cited what their groups can't read."""

from __future__ import annotations

import pytest
from alembic import command
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session

from ragassist.access import authenticate, load_principal, readable_documents
from ragassist.answer import Assistant
from ragassist.documents import add_document, set_access
from ragassist.indexer import Indexer
from ragassist.retrieval import retrieve
from tests.helpers import (
    ENGINEER,
    LEADER,
    NOBODY,
    PEOPLE,
    STAFF,
    HashEmbedder,
    OverlapReranker,
    markdown_bytes,
)
from tests.integration.conftest import alembic_config, index_all

BAND = "What is the salary band for an E3 engineer?"
PAGE = "How quickly must the on-call engineer acknowledge a page?"
MOVE = "When does the Lisbon office move to the new building?"
RESTRICTED = {
    "compensation-bands-2026.md": {"people-team", "leadership"},
    "incident-runbook.md": {"engineering"},
    "office-move-2027.md": {"leadership"},
}

pytestmark = pytest.mark.usefixtures("seeded")


def _files(assistant: Assistant, question: str, who: object) -> set[str]:
    result = assistant.ask(question, who, record=False)  # type: ignore[arg-type]
    cited = {c.document_id for c in result.citations}
    retrieved = {c.filename for c in result.retrieved}
    assert cited <= {c.document_id for c in result.retrieved}
    return retrieved


@pytest.mark.parametrize("question", [BAND, PAGE, MOVE, "salary bonus on-call office move"])
@pytest.mark.parametrize("who", [STAFF, PEOPLE, ENGINEER, LEADER])
def test_nobody_retrieves_a_document_outside_their_groups(
    assistant: Assistant, question: str, who: object
) -> None:
    groups = set(who.groups)  # type: ignore[attr-defined]
    for filename in _files(assistant, question, who):
        allowed = RESTRICTED.get(filename, {"all-staff"})
        assert allowed & groups, f"{who} retrieved {filename}"


@pytest.mark.parametrize(
    ("who", "question", "outcome"),
    [
        (PEOPLE, BAND, "answered"),
        (LEADER, BAND, "answered"),
        (STAFF, BAND, "refused"),
        (ENGINEER, BAND, "refused"),
        (ENGINEER, PAGE, "answered"),
        (STAFF, PAGE, "refused"),
        (LEADER, MOVE, "answered"),
        (PEOPLE, MOVE, "refused"),
    ],
)
def test_same_question_different_people(
    assistant: Assistant, who: object, question: str, outcome: str
) -> None:
    result = assistant.ask(question, who, record=False)  # type: ignore[arg-type]
    assert result.outcome == outcome
    if outcome == "refused":  # nothing of the restricted document leaks into the reply
        for word in ("63,000", "10 minutes", "Alcântara", "Compensation", "Runbook"):
            assert word not in result.message
            assert all(word not in c.text for c in result.citations)


def test_filter_is_inside_the_query_not_after_it(
    web_engine: Engine, owner_engine: Engine, indexer: Indexer, settings: object
) -> None:
    """With many secret chunks ranking above the public ones, staff still get a full top k.

    A post-filter would take the best k overall (all secret) and drop them, leaving
    nothing; filtering inside the query ranks only what the person may read.
    """
    body = "\n\n".join(f"## Parking rule {n}\n\nVisitors park in bay {n}." for n in range(30))
    with Session(web_engine) as session:
        add_document(
            session, "secret-parking.md", markdown_bytes(f"# Secret parking\n\n{body}\n"),
            actor="test", max_bytes=10**6, access_groups=["leadership"],
        )  # fmt: skip
        session.commit()
    index_all(indexer)
    question = "Where do visitors park?"
    with web_engine.begin() as conn:
        conn.exec_driver_sql("SET LOCAL enable_seqscan = off")  # take the HNSW index path
        found = retrieve(
            conn,
            question,
            HashEmbedder(),
            OverlapReranker(),
            principal=STAFF,
            candidates=5,
            rerank=5,
        )
    assert len(found) == 5 and all(c.filename != "secret-parking.md" for c in found)
    with web_engine.begin() as conn:
        secret = retrieve(
            conn,
            question,
            HashEmbedder(),
            OverlapReranker(),
            principal=LEADER,
            candidates=5,
            rerank=5,
        )
    assert {c.filename for c in secret} == {"secret-parking.md"}  # it does outrank the rest


def test_no_groups_means_nothing(assistant: Assistant, web_engine: Engine) -> None:
    result = assistant.ask("How many days of paid annual leave do I get?", NOBODY, record=False)
    assert result.outcome == "refused" and result.retrieved == []
    with Session(web_engine) as session:
        assert readable_documents(session, NOBODY) == 0
        assert readable_documents(session, STAFF) == 3
        assert readable_documents(session, LEADER) == 5


def test_row_level_security_is_a_second_lock(web_engine: Engine) -> None:
    """Even a query without the access filter sees only the transaction's groups' chunks."""
    count = "SELECT count(DISTINCT document_id) FROM rag.chunks"
    with web_engine.begin() as conn:
        assert conn.execute(text(count)).scalar_one() == 0  # no groups set: fail closed
    with web_engine.begin() as conn:
        conn.execute(text("SELECT set_config('rag.groups', 'all-staff', true)"))
        assert conn.execute(text(count)).scalar_one() == 4  # incl. the inactive policy
    with web_engine.begin() as conn:
        conn.execute(text("SELECT set_config('rag.groups', 'all-staff,engineering', true)"))
        assert conn.execute(text(count)).scalar_one() == 5


def test_access_change_applies_to_the_next_question(
    assistant: Assistant, web_engine: Engine
) -> None:
    assert assistant.ask(PAGE, STAFF, record=False).outcome == "refused"
    with Session(web_engine) as session:
        doc_id = session.execute(
            text("SELECT id FROM rag.documents WHERE filename = 'incident-runbook.md'")
        ).scalar_one()
        assert set_access(session, doc_id, ["all-staff", "engineering"], actor="admin")
        session.commit()
    assert assistant.ask(PAGE, STAFF, record=False).outcome == "answered"
    with Session(web_engine) as session:
        assert set_access(session, doc_id, [], actor="admin")  # nobody
        session.commit()
    assert assistant.ask(PAGE, ENGINEER, record=False).outcome == "refused"


def test_principals_come_from_the_database(web_engine: Engine) -> None:
    with Session(web_engine) as session:
        noor = authenticate(session, "noor", "demo-password")
        assert noor is not None and noor.groups == ("all-staff", "people-team")
        assert not noor.is_admin
        admin = load_principal(session, "admin")
        assert admin is not None and admin.is_admin
        assert authenticate(session, "noor", "wrong") is None
        assert authenticate(session, "nobody", "demo-password") is None


def test_downgrade_refuses_to_drop_restricted_groups(seeded: object, owner_engine: Engine) -> None:
    """Going back to 0001 would open every restricted document to everyone."""
    state = (
        "SELECT array_agg(filename || ':' || array_to_string(access_groups, ',') ORDER BY id)"
        " FROM rag.documents"
    )
    with owner_engine.connect() as conn:
        before = conn.exec_driver_sql(state).scalar()
    with pytest.raises(RuntimeError, match="restricted groups or scan findings"):
        command.downgrade(alembic_config(), "0001")
    with owner_engine.connect() as conn:
        version = conn.exec_driver_sql("SELECT version_num FROM rag.alembic_version").scalar()
        assert conn.exec_driver_sql(state).scalar() == before
    assert version == "0002" and any("engineering" in row for row in before)
