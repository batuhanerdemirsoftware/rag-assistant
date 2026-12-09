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
from tests.helpers import (
    PASSWORDS,
    HashEmbedder,
    OverlapReranker,
    ScriptedProvider,
    docx_bytes,
    make_settings,
)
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
    match = re.search(r'(?:name="csrf" value|data-csrf)="([^"]+)"', client.get(path).text)
    assert match
    return match.group(1)


def login(client: TestClient, password: str = "test-password", username: str = "admin") -> Any:
    return client.post(
        "/login", data={"csrf": csrf(client), "username": username, "password": password}
    )


def as_user(username: str, **overrides: Any) -> TestClient:
    client = build(**overrides)
    password = PASSWORDS["admin" if username == "admin" else "demo"]
    assert login(client, password, username).status_code == 303
    client.headers["x-csrf-token"] = csrf(client, "/")
    return client


@pytest.fixture
def admin(client: TestClient) -> TestClient:
    assert login(client).status_code == 303
    client.headers["x-csrf-token"] = csrf(client, "/")
    return client


@pytest.fixture
def leo(migrated: None) -> TestClient:
    return as_user("leo")


def ask(client: TestClient, question: str = LEAVE) -> Any:
    return client.post("/api/ask", json={"question": question})


def test_health(client: TestClient, seeded: None) -> None:
    assert client.get("/health").json() == {
        "status": "ok",
        "database": "ok",
        "models": "loaded",
        "active_documents": 6,
    }


def test_health_and_api_report_a_database_outage(migrated: None) -> None:
    down = build(database_url="postgresql+psycopg://nobody:x@127.0.0.1:1/none")
    response = down.get("/health")
    assert response.status_code == 503 and response.json()["database"] == "down"
    response = down.get("/login")
    response = down.post(
        "/login", data={"csrf": csrf(down), "username": "leo", "password": "demo-password"}
    )
    assert response.status_code == 503
    assert response.json() == {"detail": "the database is unavailable, try again"}


def test_app_refuses_to_start_without_session_secret(migrated: None) -> None:
    with pytest.raises(RuntimeError, match="SESSION_SECRET"):
        build(session_secret="")


def test_chat_page_and_security_headers(leo: TestClient, seeded: None) -> None:
    client = leo
    response = client.get("/")
    assert response.status_code == 200
    assert '<script src="/static/chat.js"></script>' in response.text
    csp = response.headers["content-security-policy"]
    assert "script-src 'self'" in csp and "unsafe-inline" not in csp
    assert response.headers["x-frame-options"] == "DENY"
    assert "Reading as <b>Leo Brandt</b>. 3 documents open to your groups" in response.text
    assert client.get("/static/chat.js").status_code == 200
    assert client.get("/docs").status_code == 404


def test_ask_answers_with_citations_and_escalation_token(leo: TestClient, seeded: None) -> None:
    body = ask(leo).json()
    assert body["outcome"] == "answered"
    assert body["citations"][0]["source"].startswith("Employee Handbook 2026 › 3.1")
    assert body["citations"][0]["groups"] == ["all-staff"]
    assert body["question_id"] == 1 and len(body["escalation_token"]) == 64


def test_refusal_can_be_escalated_once(leo: TestClient, seeded: None, owner_engine: Engine) -> None:
    client = leo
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
    noor = as_user("noor")  # the token is bound to the person who asked
    assert noor.post("/api/escalations", json=escalate).status_code == 403
    with Session(owner_engine) as session:
        assert session.scalars(select(Escalation.note)).all() == ["Please call me"]


def test_ask_input_checks(leo: TestClient, seeded: None) -> None:
    client = leo
    assert ask(client, " ").status_code == 422
    assert ask(client, "x" * 600).json() == {"detail": "the question is longer than 500 characters"}
    assert client.post("/api/ask", json={"question": "q", "x": 1}).status_code == 422
    as_form = client.post(
        "/api/ask", content='{"question": "q"}', headers={"content-type": "text/plain"}
    )
    assert as_form.status_code == 415


def test_ask_rate_limit(migrated: None, seeded: None) -> None:
    client = as_user("leo", ask_per_minute=2)
    assert [ask(client).status_code for _ in range(3)] == [200, 200, 429]


def test_body_limits(client: TestClient) -> None:
    client.headers["x-csrf-token"] = "x"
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


def test_pages_need_login_and_admin_pages_need_an_admin(
    client: TestClient, leo: TestClient
) -> None:
    for path in ("/", "/admin", "/admin/questions", "/admin/escalations", "/admin/eval"):
        response = client.get(path)
        assert (response.status_code, response.headers["location"]) == (303, "/login")
    for path in ("/admin", "/admin/questions", "/admin/escalations", "/admin/eval"):
        assert leo.get(path).status_code == 403
    token = csrf(leo, "/")
    assert leo.post("/admin/documents/1/release", data={"csrf": token}).status_code == 403
    assert "Documents</a>" not in leo.get("/").text


def test_chat_api_needs_a_session_and_csrf_header(leo: TestClient, seeded: None) -> None:
    anonymous = build()
    assert ask(anonymous).status_code == 401
    del leo.headers["x-csrf-token"]
    assert ask(leo).status_code == 403
    leo.headers["x-csrf-token"] = "forged"
    assert ask(leo).status_code == 403


def test_deactivated_user_loses_access_at_once(leo: TestClient, owner_engine: Engine) -> None:
    assert leo.get("/").status_code == 200
    with owner_engine.begin() as conn:
        conn.execute(text("UPDATE rag.users SET active = false WHERE username = 'leo'"))
    try:
        assert leo.get("/").status_code == 303
        assert ask(leo).status_code == 401
        assert "Wrong username or password" in login(build(), "demo-password", "leo").text
    finally:
        with owner_engine.begin() as conn:
            conn.execute(text("UPDATE rag.users SET active = true WHERE username = 'leo'"))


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
    assert '<span class="who-name">Knowledge base admin</span>' in admin.get("/admin").text
    assert admin.post("/logout", data={"csrf": csrf(admin, "/admin")}).status_code == 303
    assert admin.get("/admin").status_code == 303


def test_unknown_user_and_wrong_password_look_the_same(client: TestClient) -> None:
    assert "Wrong username or password" in login(client, "demo-password", "nobody").text
    assert "Wrong username or password" in login(client, "wrong", "leo").text


def test_admin_upload_and_document_actions(admin: TestClient, owner_engine: Engine) -> None:
    token = csrf(admin, "/admin")
    files = {"file": ("guide.docx", docx_bytes(), "application/octet-stream")}
    form = {"csrf": token, "title": "Guide", "groups": ["all-staff", "engineering"]}
    response = admin.post("/admin/documents", data=form, files=files)
    assert response.status_code == 303
    assert "Uploaded as document 1" in admin.get("/admin").text
    admin.post("/admin/documents", data={"csrf": token}, files=files)
    assert "already stored as document 1" in admin.get("/admin").text
    bad = {"file": ("evil.exe", b"MZ", "application/octet-stream")}
    admin.post("/admin/documents", data={"csrf": token}, files=bad)
    assert "Upload rejected: only .pdf" in admin.get("/admin").text
    other = {"file": ("other.md", b"# Other\n\nText.", "text/markdown")}
    admin.post("/admin/documents", data={"csrf": token, "groups": ["no-such-group"]}, files=other)
    assert "Upload rejected: unknown group" in admin.get("/admin").text
    access = {"csrf": token, "groups": ["people-team"]}
    assert admin.post("/admin/documents/1/access", data=access).status_code == 303
    assert "readable by: people-team" in admin.get("/admin").text
    bad_group = {"csrf": token, "groups": ["nope"]}
    assert admin.post("/admin/documents/1/access", data=bad_group).status_code == 422
    assert admin.post("/admin/documents/9/access", data=access).status_code == 404
    assert admin.post("/admin/documents/1/release", data={"csrf": token}).status_code == 409
    assert admin.post("/admin/documents/1/deactivate", data={"csrf": token}).status_code == 303
    assert admin.post("/admin/documents/1/reindex", data={"csrf": token}).status_code == 303
    assert admin.post("/admin/documents/1/explode", data={"csrf": token}).status_code == 404
    assert admin.post("/admin/documents/9/activate", data={"csrf": token}).status_code == 404
    assert admin.post("/admin/documents/1/activate", data={"csrf": "x"}).status_code == 403
    with Session(owner_engine) as session:
        doc = session.scalars(select(Document)).one()
        assert doc.active is False and doc.access_groups == ["people-team"]
        assert [(e.actor, e.action) for e in session.scalars(select(AdminEvent))] == [
            ("admin", "upload"),
            ("admin", "set_access"),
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
    assert "Explain quantum chromodynamics" in page and "low retrieval score" in page
    token = csrf(admin, "/admin/escalations")
    assert admin.post("/admin/escalations/1/resolve", data={"csrf": token}).status_code == 303
    with owner_engine.connect() as conn:
        row = conn.execute(text("SELECT status, resolved_by FROM rag.escalations")).one()
    assert tuple(row) == ("resolved", "admin")


def test_eval_page(admin: TestClient, tmp_path: Any, migrated: None) -> None:
    page = admin.get("/admin/eval").text
    assert "Refused when it should" in page and "Planted instructions, before and after" in page
    empty = build(eval_report_path=str(tmp_path / "missing.json"))
    assert login(empty).status_code == 303
    page = empty.get("/admin/eval").text
    assert "No answer report yet" in page and "Planted instructions" not in page


def test_admin_api(client: TestClient, owner_engine: Engine) -> None:
    assert client.get("/api/documents").status_code == 401
    assert client.get("/api/documents", headers={"Authorization": "Bearer nope"}).status_code == 401
    raw = {"Authorization": API["Authorization"].removeprefix("Bearer ")}
    assert client.get("/api/documents", headers=raw).status_code == 401  # scheme required
    lower = {"Authorization": API["Authorization"].replace("Bearer", "bearer")}
    assert client.get("/api/documents", headers=lower).status_code == 200
    files = {"file": ("faq.md", b"# FAQ\n\n## Parking\n\nBay 7.", "text/markdown")}
    created = client.post(
        "/api/documents", headers=API, files=files, data={"title": "FAQ", "groups": "all-staff"}
    )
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
    assert [(d["title"], d["status"], d["active"], d["access_groups"]) for d in listed] == [
        ("FAQ", "pending", True, ["all-staff"])
    ]
    unknown = client.post(
        "/api/documents",
        headers=API,
        files={"file": ("b.md", b"# B\n\nText.", "text/markdown")},
        data={"groups": "nope"},
    )
    assert (unknown.status_code, unknown.json()["detail"]) == (422, "unknown group")
    put = client.put("/api/documents/1/access", headers=API, json={"groups": ["engineering"]})
    assert put.json()["access_groups"] == ["engineering"]
    assert client.put("/api/documents/1/access", json={"groups": []}).status_code == 401
    missing = client.put("/api/documents/8/access", headers=API, json={"groups": []})
    assert missing.status_code == 404
    changed = client.post("/api/documents/1/deactivate", headers=API).json()
    assert changed["active"] is False
    assert client.post("/api/documents/7/reindex", headers=API).status_code == 404
    unauthorised = client.post("/api/documents", files=files)
    assert unauthorised.status_code == 401
