"""PostgreSQL itself refuses what each role has no business doing."""

from __future__ import annotations

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.exc import ProgrammingError

pytestmark = pytest.mark.usefixtures("seeded")


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT content FROM rag.documents",
        "INSERT INTO rag.chunks (document_id, ordinal, heading, text, embedding) "
        "SELECT 1, 999, 'x', 'poisoned', embedding FROM rag.chunks LIMIT 1",
        "UPDATE rag.chunks SET text = 'poisoned'",
        "DELETE FROM rag.chunks",
        "DELETE FROM rag.documents",
        "UPDATE rag.documents SET sha256 = 'x'",
        "UPDATE rag.documents SET index_version = 'x'",
        "UPDATE rag.questions SET answer = 'x'",
        "DELETE FROM rag.admin_events",
        "CREATE TABLE rag.evil (id int)",
        "CREATE TABLE public.evil (id int)",
        "INSERT INTO rag.users (username, display_name, password_hash) VALUES ('x', 'x', 'x')",
        "UPDATE rag.users SET is_admin = true",
        "INSERT INTO rag.user_groups (user_id, group_name) VALUES (1, 'leadership')",
        "DELETE FROM rag.user_groups",
        "INSERT INTO rag.groups (name, label) VALUES ('mine', 'Mine')",
        "UPDATE rag.documents SET findings = '[]'",
    ],
)
def test_web_role_is_refused(web_engine: Engine, sql: str) -> None:
    with pytest.raises(ProgrammingError, match="permission denied"), web_engine.begin() as conn:
        conn.execute(text(sql))


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO rag.documents (title, filename, media_type, sha256, size_bytes, content) "
        "VALUES ('t', 'f', 'm', 's', 1, 'x')",
        "UPDATE rag.documents SET active = false",
        "UPDATE rag.documents SET content = 'x'",
        "SELECT * FROM rag.questions",
        "SELECT * FROM rag.escalations",
        "SELECT * FROM rag.admin_events",
        "DELETE FROM rag.documents",
    ],
)
def test_worker_role_is_refused(worker_engine: Engine, sql: str) -> None:
    with pytest.raises(ProgrammingError, match="permission denied"), worker_engine.begin() as conn:
        conn.execute(text(sql))


def test_roles_have_statement_timeouts(web_engine: Engine, worker_engine: Engine) -> None:
    with web_engine.connect() as conn:
        assert conn.execute(text("SHOW statement_timeout")).scalar_one() == "15s"
    with worker_engine.connect() as conn:
        assert conn.execute(text("SHOW statement_timeout")).scalar_one() == "2min"
