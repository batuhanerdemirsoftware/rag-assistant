"""Chat UI, admin UI and JSON APIs. Runs as `rag_web`, which cannot write chunks or users.

* `/login` - everyone signs in; the session holds only the user name, and the person's
  groups are re-read from the database on every request, so a removed membership or a
  deactivated account takes effect at once
* `/` and `POST /api/ask` - the chat, answered from the documents the person's groups
  may read (rate-limited per person and per address)
* `POST /api/escalations` - hand a question to a person (needs the answer's token)
* `/admin/...` - documents, access, quarantine review, question log, escalations, evals
  (admins only, CSRF on every form)
* `/api/documents...` - the same document operations for scripts (bearer token)
* `/health` - database and model status for the container health check
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Annotated, Any

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker
from starlette.concurrency import run_in_threadpool
from starlette.middleware.sessions import SessionMiddleware

from ragassist import __version__
from ragassist.access import (
    Principal,
    authenticate,
    group_labels,
    load_principal,
    readable_documents,
)
from ragassist.answer import Assistant, QuestionError
from ragassist.config import Settings, get_settings
from ragassist.db.session import make_engine
from ragassist.db.tables import Document, Escalation, Question
from ragassist.documents import (
    add_document,
    list_documents,
    release,
    request_reindex,
    set_access,
    set_active,
)
from ragassist.ingest.validate import UploadRejectedError
from ragassist.llm.base import Provider
from ragassist.llm.factory import build_provider
from ragassist.logging import configure_logging, get_logger
from ragassist.models import Embedder, OnnxEmbedder, OnnxReranker, Reranker
from ragassist.web.security import (
    LoginRequiredError,
    SlidingWindow,
    body_limit_middleware,
    check_secret,
    csrf_token,
    escalation_token,
    require_csrf,
)

log = get_logger(__name__)
HERE = Path(__file__).parent
TEMPLATES = Jinja2Templates(directory=HERE / "templates")
TEMPLATES.env.filters["dt"] = lambda v: v.strftime("%Y-%m-%d %H:%M UTC") if v else "–"
# Shown on the sign-in page of the demo (passwords are DEMO_PASSWORD from .env).
DEMO_USERS = [
    ("leo", "All staff"),
    ("noor", "All staff, People team"),
    ("sam", "All staff, Engineering"),
    ("mara", "All staff, Leadership"),
]
EXAMPLES = [
    "How many days of paid annual leave do I get?",
    "What is the salary band for an E3 engineer?",
    "How quickly must the on-call engineer acknowledge a page?",
    "What is the vesting schedule for stock options?",
]


def get_session(request: Request) -> Iterator[Session]:
    """Yield a session from the app's factory; commit is explicit in each handler."""
    factory: sessionmaker[Session] = request.app.state.session_factory
    with factory() as session:
        yield session


SessionDep = Annotated[Session, Depends(get_session)]


def signed_in(request: Request, session: SessionDep) -> Principal:
    """Dependency for pages: the signed-in person, or a redirect to the login page."""
    username = request.session.get("user")
    principal = load_principal(session, username) if isinstance(username, str) else None
    if principal is None:
        request.session.pop("user", None)
        raise LoginRequiredError
    return principal


def api_principal(request: Request, session: SessionDep) -> Principal:
    """Dependency for the chat API: the signed-in person (401) with a valid CSRF header."""
    username = request.session.get("user")
    principal = load_principal(session, username) if isinstance(username, str) else None
    if principal is None:
        raise HTTPException(status_code=401, detail="sign in first")
    require_csrf(request, request.headers.get("x-csrf-token", ""))
    return principal


def admin(principal: Annotated[Principal, Depends(signed_in)]) -> Principal:
    """Dependency for admin pages: a signed-in admin (403 for everyone else)."""
    if not principal.is_admin:
        raise HTTPException(status_code=403, detail="admins only")
    return principal


PrincipalDep = Annotated[Principal, Depends(signed_in)]
ApiPrincipalDep = Annotated[Principal, Depends(api_principal)]
AdminDep = Annotated[Principal, Depends(admin)]
CsrfField = Annotated[str, Form(alias="csrf")]


class AskBody(BaseModel):
    """Body of POST /api/ask."""

    model_config = ConfigDict(extra="forbid")
    question: str = Field(max_length=2_000)


class AccessBody(BaseModel):
    """Body of PUT /api/documents/{id}/access."""

    model_config = ConfigDict(extra="forbid")
    groups: list[str] = Field(max_length=20)


class EscalateBody(BaseModel):
    """Body of POST /api/escalations."""

    model_config = ConfigDict(extra="forbid")
    question_id: int
    token: str = Field(max_length=128)
    note: str = Field(default="", max_length=1_000)


def _settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


def _client(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _labels(request: Request) -> dict[str, str]:
    factory: sessionmaker[Session] = request.app.state.session_factory
    with factory() as session:
        return group_labels(session)


def _page(
    request: Request, name: str, principal: Principal | None = None, **context: Any
) -> HTMLResponse:
    return TEMPLATES.TemplateResponse(
        request,
        name,
        {
            "csrf": csrf_token(request),
            "me": principal,
            "flash": request.session.pop("flash", None),
            "group_labels": _labels(request) if principal else {},
            "version": __version__,
            "company": _settings(request).company_name,
            **context,
        },
    )


def _require_json(request: Request) -> None:
    """JSON APIs accept only JSON: a cross-site HTML form cannot send it without CORS."""
    if request.headers.get("content-type", "").split(";")[0].strip() != "application/json":
        raise HTTPException(status_code=415, detail="send application/json")


def _require_token(request: Request, authorization: str | None) -> None:
    expected = _settings(request).admin_api_token.get_secret_value()
    scheme, _, given = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not check_secret(given.strip(), expected):
        raise HTTPException(status_code=401, detail="invalid or missing bearer token")


def _doc_json(doc: Document) -> dict[str, Any]:
    return {
        "id": doc.id,
        "title": doc.title,
        "filename": doc.filename,
        "media_type": doc.media_type,
        "sha256": doc.sha256,
        "size_bytes": doc.size_bytes,
        "active": doc.active,
        "status": doc.status,
        "access_groups": list(doc.access_groups),
        "findings": doc.findings,
        "chunk_count": doc.chunk_count,
        "error": doc.error,
        "indexed_at": doc.indexed_at.isoformat() if doc.indexed_at else None,
    }


def create_app(
    settings: Settings | None = None,
    *,
    embedder: Embedder | None = None,
    reranker: Reranker | None = None,
    provider: Provider | None = None,
) -> FastAPI:
    """Build the app. Models load here, once, before the first request is served."""
    settings = settings or get_settings()
    configure_logging(settings.log_level, settings.log_format)
    if not settings.session_secret.get_secret_value():
        raise RuntimeError("SESSION_SECRET must be set")
    engine = make_engine(settings.database_url)
    model_dir = Path(settings.model_dir)
    assistant = Assistant(
        engine,
        embedder or OnnxEmbedder(model_dir),
        reranker or OnnxReranker(model_dir),
        provider or build_provider(settings),
        settings,
    )

    app = FastAPI(title="RAG Assistant", version=__version__, docs_url=None, redoc_url=None)
    app.state.settings = settings
    app.state.engine = engine
    app.state.session_factory = sessionmaker(bind=engine, expire_on_commit=False)
    app.state.assistant = assistant
    app.state.ask_limit = SlidingWindow(settings.ask_per_minute, 60)
    app.state.login_throttle = SlidingWindow(
        settings.login_max_failures, settings.login_window_seconds
    )
    app.middleware("http")(body_limit_middleware(settings.max_upload_bytes))
    app.add_middleware(
        SessionMiddleware,
        secret_key=settings.session_secret.get_secret_value(),
        session_cookie="rag_session",
        same_site="strict",
        https_only=settings.cookie_secure,
        max_age=8 * 3600,
    )
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")

    @app.exception_handler(LoginRequiredError)
    async def _login_redirect(request: Request, exc: LoginRequiredError) -> Response:
        return RedirectResponse("/login", status_code=303)

    @app.exception_handler(SQLAlchemyError)
    async def _db_down(request: Request, exc: SQLAlchemyError) -> Response:
        log.error("db.error", path=request.url.path, error=type(exc).__name__)
        return JSONResponse({"detail": "the database is unavailable, try again"}, 503)

    _register_public(app)
    _register_admin_ui(app)
    _register_admin_api(app)
    return app


def _register_public(app: FastAPI) -> None:
    @app.get("/health")
    def health(request: Request) -> JSONResponse:
        try:
            with request.app.state.engine.connect() as conn:
                ready = conn.execute(
                    text("SELECT count(*) FROM rag.documents WHERE status = 'ready' AND active")
                ).scalar_one()
        except SQLAlchemyError:
            return JSONResponse({"status": "unavailable", "database": "down"}, 503)
        return JSONResponse(
            {"status": "ok", "database": "ok", "models": "loaded", "active_documents": ready}
        )

    @app.get("/", response_class=HTMLResponse)
    def chat(request: Request, me: PrincipalDep, session: SessionDep) -> HTMLResponse:
        labels = group_labels(session)
        return _page(
            request,
            "chat.html",
            me,
            nav="chat",
            examples=EXAMPLES,
            groups=labels,
            readable=readable_documents(session, me),
        )

    @app.post("/api/ask", dependencies=[Depends(_require_json)])
    async def api_ask(request: Request, body: AskBody, me: ApiPrincipalDep) -> JSONResponse:
        limiter: SlidingWindow = request.app.state.ask_limit
        if not (limiter.allow(f"user:{me.username}") and limiter.allow(_client(request))):
            raise HTTPException(status_code=429, detail="too many questions, wait a minute")
        assistant: Assistant = request.app.state.assistant
        try:
            result = await run_in_threadpool(assistant.ask, body.question, me)
        except QuestionError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        payload = result.to_json()
        if result.question_id is not None:
            secret = _settings(request).session_secret.get_secret_value()
            payload["escalation_token"] = escalation_token(secret, result.question_id, me.username)
        return JSONResponse(payload)

    @app.post("/api/escalations", status_code=201, dependencies=[Depends(_require_json)])
    def api_escalate(
        request: Request, body: EscalateBody, session: SessionDep, me: ApiPrincipalDep
    ) -> JSONResponse:
        secret = _settings(request).session_secret.get_secret_value()
        expected = escalation_token(secret, body.question_id, me.username)
        if not check_secret(body.token, expected):
            raise HTTPException(status_code=403, detail="invalid escalation token")
        note = " ".join(body.note.split()) or None
        new_id = session.execute(
            insert(Escalation)
            .values(question_id=body.question_id, note=note)
            .on_conflict_do_nothing(index_elements=["question_id"])
            .returning(Escalation.id)
        ).scalar_one_or_none()
        session.commit()
        if new_id is None:
            existing = session.execute(
                select(Escalation.id).where(Escalation.question_id == body.question_id)
            ).scalar_one()
            return JSONResponse({"escalation_id": existing, "created": False}, 200)
        log.info("escalation.created", escalation_id=new_id, question_id=body.question_id)
        return JSONResponse({"escalation_id": new_id, "created": True}, 201)


def _register_admin_ui(app: FastAPI) -> None:
    @app.get("/login", response_class=HTMLResponse)
    def login_form(request: Request) -> HTMLResponse:
        return _page(request, "login.html", error=None, demo=DEMO_USERS)

    @app.post("/login", response_model=None)
    def login(
        request: Request,
        csrf: CsrfField,
        username: Annotated[str, Form(max_length=100)],
        password: Annotated[str, Form(max_length=200)],
    ) -> Response:
        require_csrf(request, csrf)
        throttle: SlidingWindow = request.app.state.login_throttle
        # Keyed by address only: failures for a name from elsewhere cannot lock its owner out.
        key = _client(request)
        if not throttle.allow(key):
            log.warning("login.throttled")
            return _page(
                request, "login.html", error="Too many attempts. Try again later.", demo=DEMO_USERS
            )
        factory: sessionmaker[Session] = request.app.state.session_factory
        with factory() as session:
            principal = authenticate(session, username.strip(), password)
        if principal is None:
            log.warning("login.failed")
            return _page(
                request, "login.html", error="Wrong username or password.", demo=DEMO_USERS
            )
        throttle.reset(key)
        request.session.clear()  # new session: a token planted before sign-in is dropped
        request.session["user"] = principal.username
        log.info("login.ok", user=principal.username)
        return RedirectResponse("/", status_code=303)

    @app.post("/logout")
    def logout(request: Request, csrf: CsrfField) -> RedirectResponse:
        require_csrf(request, csrf)
        request.session.clear()
        return RedirectResponse("/login", status_code=303)

    @app.get("/admin", response_class=HTMLResponse)
    def admin_documents(request: Request, me: AdminDep, session: SessionDep) -> HTMLResponse:
        return _page(
            request,
            "documents.html",
            me,
            nav="documents",
            docs=list_documents(session),
            groups=group_labels(session),
            finding_labels=FINDING_LABELS,
        )

    @app.post("/admin/documents")
    async def admin_upload(
        request: Request,
        me: AdminDep,
        csrf: CsrfField,
        file: Annotated[UploadFile, File()],
        title: Annotated[str, Form(max_length=200)] = "",
        groups: Annotated[list[str] | None, Form()] = None,
    ) -> RedirectResponse:
        require_csrf(request, csrf)
        data = await file.read()
        request.session["flash"] = await run_in_threadpool(
            _upload, request, file.filename or "", data, title, me.username, groups or []
        )
        return RedirectResponse("/admin", status_code=303)

    @app.post("/admin/documents/{doc_id}/access")
    def admin_document_access(
        request: Request,
        doc_id: int,
        me: AdminDep,
        csrf: CsrfField,
        session: SessionDep,
        groups: Annotated[list[str] | None, Form()] = None,
    ) -> RedirectResponse:
        require_csrf(request, csrf)
        _set_access(session, doc_id, groups or [], me.username)
        session.commit()
        who = ", ".join(sorted(set(groups or []))) or "nobody"
        request.session["flash"] = f"Document {doc_id} is now readable by: {who}."
        return RedirectResponse("/admin", status_code=303)

    @app.post("/admin/documents/{doc_id}/{action}")
    def admin_document_action(
        request: Request,
        doc_id: int,
        action: str,
        me: AdminDep,
        csrf: CsrfField,
        session: SessionDep,
    ) -> RedirectResponse:
        require_csrf(request, csrf)
        _document_action(session, doc_id, action, me.username)
        session.commit()
        request.session["flash"] = f"Document {doc_id}: {ACTION_DONE[action]}."
        return RedirectResponse("/admin", status_code=303)

    @app.get("/admin/questions", response_class=HTMLResponse)
    def admin_questions(
        request: Request, me: AdminDep, session: SessionDep, outcome: str = ""
    ) -> HTMLResponse:
        query = select(Question).order_by(Question.id.desc()).limit(200)
        if outcome in ("answered", "refused"):
            query = query.where(Question.outcome == outcome)
        counts = dict(
            session.execute(select(Question.outcome, func.count()).group_by(Question.outcome)).all()
        )
        return _page(
            request,
            "questions.html",
            me,
            nav="questions",
            questions=list(session.scalars(query)),
            counts=counts,
            outcome=outcome,
        )

    @app.get("/admin/escalations", response_class=HTMLResponse)
    def admin_escalations(request: Request, me: AdminDep, session: SessionDep) -> HTMLResponse:
        rows = session.execute(
            select(Escalation, Question)
            .join(Question, Question.id == Escalation.question_id)
            .order_by(Escalation.status, Escalation.id.desc())
            .limit(200)
        ).all()
        return _page(request, "escalations.html", me, nav="escalations", rows=rows)

    @app.post("/admin/escalations/{esc_id}/resolve")
    def admin_resolve(
        request: Request, esc_id: int, me: AdminDep, csrf: CsrfField, session: SessionDep
    ) -> RedirectResponse:
        require_csrf(request, csrf)
        session.execute(
            update(Escalation)
            .where(Escalation.id == esc_id, Escalation.status == "open")
            .values(status="resolved", resolved_at=func.now(), resolved_by=me.username)
        )
        session.commit()
        return RedirectResponse("/admin/escalations", status_code=303)

    @app.get("/admin/eval", response_class=HTMLResponse)
    def admin_eval(request: Request, me: AdminDep) -> HTMLResponse:
        path = Path(_settings(request).eval_report_path)
        report = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None
        injection_path = path.with_name("injection.json")
        injection = (
            json.loads(injection_path.read_text(encoding="utf-8"))
            if injection_path.is_file()
            else None
        )
        return _page(request, "eval.html", me, nav="eval", report=report, injection=injection)


def _upload(
    request: Request, filename: str, data: bytes, title: str, actor: str, groups: list[str]
) -> str:
    settings = _settings(request)
    factory: sessionmaker[Session] = request.app.state.session_factory
    with factory() as session:
        try:
            result = add_document(
                session,
                filename,
                data,
                actor=actor,
                max_bytes=settings.max_upload_bytes,
                title=title,
                access_groups=groups,
            )
            session.commit()
        except UploadRejectedError as exc:
            return f"Upload rejected: {exc}."
        except IntegrityError:
            return "Upload rejected: unknown group."
    if result.created:
        return f"Uploaded as document {result.document_id}; it is being indexed."
    return f"This file is already stored as document {result.document_id}."


FINDING_LABELS = {
    "hidden_text": "Hidden text",
    "override": "Override",
    "role_marker": "Fake chat role",
    "addressed_to_ai": "Addressed to the AI",
    "steering": "Dictates the answer",
    "prompt_extraction": "Asks for the prompt",
    "exfiltration": "Exfiltration link",
    "credential_request": "Asks for credentials",
}
ACTION_DONE = {
    "activate": "answers use it again",
    "deactivate": "answers no longer use it",
    "reindex": "queued for indexing",
    "release": "released from quarantine and queued for indexing",
}


def _set_access(session: Session, doc_id: int, groups: list[str], actor: str) -> None:
    try:
        found = set_access(session, doc_id, groups, actor=actor)
    except IntegrityError as exc:
        session.rollback()
        raise HTTPException(status_code=422, detail="unknown group") from exc
    if not found:
        raise HTTPException(status_code=404, detail="no such document")


def _document_action(session: Session, doc_id: int, action: str, actor: str) -> None:
    if action == "release":
        if not release(session, doc_id, actor=actor):
            raise HTTPException(status_code=409, detail="the document is not in quarantine")
        return
    if action == "activate":
        found = set_active(session, doc_id, True, actor=actor)
    elif action == "deactivate":
        found = set_active(session, doc_id, False, actor=actor)
    elif action == "reindex":
        found = request_reindex(session, doc_id, actor=actor)
    else:
        raise HTTPException(status_code=404, detail="unknown action")
    if not found:
        raise HTTPException(status_code=404, detail="no such document")


def _register_admin_api(app: FastAPI) -> None:
    @app.get("/api/documents")
    def api_documents(
        request: Request, session: SessionDep, authorization: Annotated[str | None, Header()] = None
    ) -> JSONResponse:
        _require_token(request, authorization)
        return JSONResponse([_doc_json(d) for d in list_documents(session)])

    @app.post("/api/documents")
    async def api_upload(
        request: Request,
        file: Annotated[UploadFile, File()],
        title: Annotated[str, Form(max_length=200)] = "",
        groups: Annotated[str, Form(max_length=500)] = "",
        authorization: Annotated[str | None, Header()] = None,
    ) -> JSONResponse:
        _require_token(request, authorization)
        settings = _settings(request)
        data = await file.read()
        wanted = [g.strip() for g in groups.split(",") if g.strip()]

        def store() -> tuple[int, bool]:
            factory: sessionmaker[Session] = request.app.state.session_factory
            with factory() as session:
                result = add_document(
                    session,
                    file.filename or "",
                    data,
                    actor="api",
                    max_bytes=settings.max_upload_bytes,
                    title=title,
                    access_groups=wanted,
                )
                session.commit()
                return result.document_id, result.created

        try:
            doc_id, created = await run_in_threadpool(store)
        except UploadRejectedError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except IntegrityError as exc:
            raise HTTPException(status_code=422, detail="unknown group") from exc
        return JSONResponse({"id": doc_id, "created": created}, 201 if created else 200)

    @app.put("/api/documents/{doc_id}/access", dependencies=[Depends(_require_json)])
    def api_document_access(
        request: Request,
        doc_id: int,
        body: AccessBody,
        session: SessionDep,
        authorization: Annotated[str | None, Header()] = None,
    ) -> JSONResponse:
        _require_token(request, authorization)
        _set_access(session, doc_id, body.groups, "api")
        session.commit()
        doc = session.get(Document, doc_id)
        assert doc is not None  # noqa: S101 - _set_access returned found
        session.refresh(doc)
        return JSONResponse(_doc_json(doc))

    @app.post("/api/documents/{doc_id}/{action}")
    def api_document_action(
        request: Request,
        doc_id: int,
        action: str,
        session: SessionDep,
        authorization: Annotated[str | None, Header()] = None,
    ) -> JSONResponse:
        _require_token(request, authorization)
        _document_action(session, doc_id, action, "api")
        session.commit()
        doc = session.get(Document, doc_id)
        if doc is None:  # deleted between the action and this read
            raise HTTPException(status_code=404, detail="no such document")
        session.refresh(doc)
        return JSONResponse(_doc_json(doc))
