"""Chat, admin UI and APIs through HTTP, as the rag_web role."""

from __future__ import annotations

import re
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select, text
from sqlalchemy.orm import Session

from ragassist.config import Settings
from ragassist.db.tables import AdminEvent, Document, Escalation
from ragassist.web.app import create_app
from tests.helpers import HashEmbedder, OverlapReranker, ScriptedProvider, docx_bytes, make_settings
from tests.integration.conftest import URLS

API = {"Authorization": "Bearer test-api-token"}
LEAVE = "How many days of paid annual leave do I get?"


def build(settings: Settings | None = None, **overrides: Any) -> TestClient:
    app = create_app(
        settings or make_settings(**{"database_url": URLS["web"] or "", **overrides}),
        embedder=HashEmbedder(),
        reranker=OverlapReranker(),
        provider=ScriptedProvider(),
    )
    return TestClient(app, follow_redirects=False)


@pytest.fixture
def client(migrated: None) -> TestClient:
    return build()


def csrf(client: TestClient, path: str = "/login") -> str:
    match = re.search(r'name="csrf" value="([^"]+)"', client.get(path).text)
    assert match
    return match.group(1)


def login(client: TestClient, password: str = "test-password") -> Any:
    return client.post(
        "/login", data={"csrf": csrf(client), "username": "admin", "password": password}
    )


@pytest.fixture
def admin(client: TestClient) -> TestClient:
    assert login(client).status_code == 303
    return client


def ask(client: TestClient, question: str = LEAVE) -> Any:
    return client.post("/api/ask", json={"question": question})


def test_health(client: TestClient, seeded: None) -> None:
    assert client.get("/health").json() == {
        "status": "ok",
        "database": "ok",
        "models": "loaded",
        "active_documents": 3,
    }


def test_health_and_api_report_a_database_outage(migrated: None) -> None:
    down = build(database_url="postgresql+psycopg://nobody:x@127.0.0.1:1/none")
    response = down.get("/health")
    assert response.status_code == 503 and response.json()["database"] == "down"
    response = down.post("/api/ask", json={"question": LEAVE})
    assert response.status_code == 503
    assert response.json() == {"detail": "the database is unavailable, try again"}


def test_app_refuses_to_start_without_session_secret(migrated: None) -> None:
    with pytest.raises(RuntimeError, match="SESSION_SECRET"):
        build(session_secret="")


def test_chat_page_and_security_headers(client: TestClient) -> None:
    response = client.get("/")
    assert response.status_code == 200
    assert '<script src="/static/chat.js"></script>' in response.text
    csp = response.headers["content-security-policy"]
    assert "script-src 'self'" in csp and "unsafe-inline" not in csp
    assert response.headers["x-frame-options"] == "DENY"
    assert client.get("/static/chat.js").status_code == 200
    assert client.get("/docs").status_code == 404


def test_ask_answers_with_citations_and_escalation_token(client: TestClient, seeded: None) -> None:
    body = ask(client).json()
    assert body["outcome"] == "answered"
    assert body["citations"][0]["source"].startswith("Employee Handbook 2026 › 3.1")
    assert body["question_id"] == 1 and len(body["escalation_token"]) == 64


def test_refusal_can_be_escalated_once(
    client: TestClient, seeded: None, owner_engine: Engine
) -> None:
    body = ask(client, "Explain quantum chromodynamics to me").json()
    assert body["outcome"] == "refused" and body["escalation_offered"]
    escalate = {
        "question_id": body["question_id"],
        "token": body["escalation_token"],
        "note": "  Please   call me ",
    }
    first = client.post("/api/escalations", json=escalate)
    again = client.post("/api/escalations", json=escalate)
    assert (first.status_code, first.json()) == (201, {"escalation_id": 1, "created": True})
    assert (again.status_code, again.json()) == (200, {"escalation_id": 1, "created": False})
    forged = client.post("/api/escalations", json={**escalate, "question_id": 2})
    assert forged.status_code == 403
    with Session(owner_engine) as session:
        assert session.scalars(select(Escalation.note)).all() == ["Please call me"]


def test_ask_input_checks(client: TestClient, seeded: None) -> None:
    assert ask(client, " ").status_code == 422
    assert ask(client, "x" * 600).json() == {"detail": "the question is longer than 500 characters"}
    assert client.post("/api/ask", json={"question": "q", "x": 1}).status_code == 422
    as_form = client.post(
        "/api/ask", content='{"question": "q"}', headers={"content-type": "text/plain"}
    )
    assert as_form.status_code == 415


def test_ask_rate_limit(migrated: None, seeded: None) -> None:
    client = build(ask_per_minute=2)
    assert [ask(client).status_code for _ in range(3)] == [200, 200, 429]


def test_body_limits(client: TestClient) -> None:
    big = client.post(
        "/api/ask", content=b"x" * (65 * 1024), headers={"content-type": "application/json"}
    )
    assert big.status_code == 413
    unsized = client.post(
        "/api/ask",
        content=iter([b'{"question": "q"}']),
        headers={"content-type": "application/json"},
    )
    assert unsized.status_code == 411
    assert "default-src" in unsized.headers["content-security-policy"]  # headers on early errors


def test_admin_pages_need_login(client: TestClient) -> None:
    for path in ("/admin", "/admin/questions", "/admin/escalations", "/admin/eval"):
        response = client.get(path)
        assert (response.status_code, response.headers["location"]) == (303, "/login")


def test_login_csrf_failures_and_throttle(migrated: None) -> None:
    client = build(login_max_failures=2)
    no_csrf = client.post("/login", data={"csrf": "x", "username": "admin", "password": "p"})
    assert no_csrf.status_code == 403
    assert "Wrong username or password" in login(client, "nope").text
    assert "Wrong username or password" in login(client, "nope").text
    assert "Too many attempts" in login(client).text  # blocked even with the right password
    # The throttle is per address: another user name from the same address is blocked too.
    other = client.post(
        "/login", data={"csrf": csrf(client, "/login"), "username": "x", "password": "y"}
    )
    assert "Too many attempts" in other.text


def test_login_logout(admin: TestClient) -> None:
    assert "Signed in as <b>admin</b>" in admin.get("/admin").text
    assert admin.post("/logout", data={"csrf": csrf(admin, "/admin")}).status_code == 303
    assert admin.get("/admin").status_code == 303


def test_admin_upload_and_document_actions(admin: TestClient, owner_engine: Engine) -> None:
    token = csrf(admin, "/admin")
    files = {"file": ("guide.docx", docx_bytes(), "application/octet-stream")}
    response = admin.post("/admin/documents", data={"csrf": token, "title": "Guide"}, files=files)
    assert response.status_code == 303
    assert "Uploaded as document 1" in admin.get("/admin").text
    admin.post("/admin/documents", data={"csrf": token}, files=files)
    assert "already stored as document 1" in admin.get("/admin").text
    bad = {"file": ("evil.exe", b"MZ", "application/octet-stream")}
    admin.post("/admin/documents", data={"csrf": token}, files=bad)
    assert "Upload rejected: only .pdf" in admin.get("/admin").text
    assert admin.post("/admin/documents/1/deactivate", data={"csrf": token}).status_code == 303
    assert admin.post("/admin/documents/1/reindex", data={"csrf": token}).status_code == 303
    assert admin.post("/admin/documents/1/explode", data={"csrf": token}).status_code == 404
    assert admin.post("/admin/documents/9/activate", data={"csrf": token}).status_code == 404
    assert admin.post("/admin/documents/1/activate", data={"csrf": "x"}).status_code == 403
    with Session(owner_engine) as session:
        assert session.scalars(select(Document.active)).one() is False
        assert [(e.actor, e.action) for e in session.scalars(select(AdminEvent))] == [
            ("admin", "upload"),
            ("admin", "deactivate"),
        ]


def test_question_log_escapes_hostile_input(admin: TestClient, seeded: None) -> None:
    ask(admin, "<script>alert(1)</script> annual leave days?")
    page = admin.get("/admin/questions").text
    assert "<script>alert(1)</script>" not in page
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page
    assert "Answered (1)" in admin.get("/admin/questions?outcome=answered").text


def test_escalation_queue_and_resolve(
    admin: TestClient, seeded: None, owner_engine: Engine
) -> None:
    body = ask(admin, "Explain quantum chromodynamics").json()
    admin.post(
        "/api/escalations",
        json={"question_id": body["question_id"], "token": body["escalation_token"]},
    )
    page = admin.get("/admin/escalations").text
    assert "Explain quantum chromodynamics" in page and "low_retrieval_score" in page
    token = csrf(admin, "/admin/escalations")
    assert admin.post("/admin/escalations/1/resolve", data={"csrf": token}).status_code == 303
    with owner_engine.connect() as conn:
        row = conn.execute(text("SELECT status, resolved_by FROM rag.escalations")).one()
    assert tuple(row) == ("resolved", "admin")


def test_eval_page(admin: TestClient, tmp_path: Any, migrated: None) -> None:
    assert "Refused when it should" in admin.get("/admin/eval").text
    empty = build(eval_report_path=str(tmp_path / "missing.json"))
    assert login(empty).status_code == 303
    assert "No report yet" in empty.get("/admin/eval").text


def test_admin_api(client: TestClient, owner_engine: Engine) -> None:
    assert client.get("/api/documents").status_code == 401
    assert client.get("/api/documents", headers={"Authorization": "Bearer nope"}).status_code == 401
    raw = {"Authorization": API["Authorization"].removeprefix("Bearer ")}
    assert client.get("/api/documents", headers=raw).status_code == 401  # scheme required
    lower = {"Authorization": API["Authorization"].replace("Bearer", "bearer")}
    assert client.get("/api/documents", headers=lower).status_code == 200
    files = {"file": ("faq.md", b"# FAQ\n\n## Parking\n\nBay 7.", "text/markdown")}
    created = client.post("/api/documents", headers=API, files=files, data={"title": "FAQ"})
    assert (created.status_code, created.json()) == (201, {"id": 1, "created": True})
    assert client.post("/api/documents", headers=API, files=files).status_code == 200
    rejected = client.post(
        "/api/documents", headers=API, files={"file": ("x.pdf", b"nope", "application/pdf")}
    )
    assert (rejected.status_code, rejected.json()["detail"]) == (
        422,
        "the file does not look like a PDF",
    )
    listed = client.get("/api/documents", headers=API).json()
    assert [(d["title"], d["status"], d["active"]) for d in listed] == [("FAQ", "pending", True)]
    changed = client.post("/api/documents/1/deactivate", headers=API).json()
    assert changed["active"] is False
    assert client.post("/api/documents/7/reindex", headers=API).status_code == 404
    unauthorised = client.post("/api/documents", files=files)
    assert unauthorised.status_code == 401
