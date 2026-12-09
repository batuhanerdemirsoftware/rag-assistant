"""Command line: `rag users|seed|worker|index|ask|eval|injection-eval|fetch-models`."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated

import typer
from sqlalchemy.orm import Session

from ragassist.access import Principal, load_principal, sync_users
from ragassist.answer import Assistant
from ragassist.config import Settings, get_settings
from ragassist.db.session import make_engine
from ragassist.documents import seed as seed_documents
from ragassist.evaluation import build_report, load_cases, render_markdown, run_eval, write_report
from ragassist.indexer import Indexer
from ragassist.injection_eval import render_markdown as render_injection
from ragassist.injection_eval import run_injection_eval
from ragassist.injection_eval import write_report as write_injection
from ragassist.llm.factory import build_provider
from ragassist.llm.mock import FABRICATIONS, FabricatingProvider, GullibleProvider, MockProvider
from ragassist.logging import configure_logging
from ragassist.model_files import fetch
from ragassist.models import EMBEDDING_MODEL, OnnxEmbedder, OnnxReranker
from ragassist.worker import Worker

app = typer.Typer(add_completion=False, no_args_is_help=True)


def _settings() -> Settings:
    settings = get_settings()
    configure_logging(settings.log_level, settings.log_format)
    return settings


def _assistant(settings: Settings, *, enforce_budget: bool = True) -> Assistant:
    model_dir = Path(settings.model_dir)
    return Assistant(
        make_engine(settings.database_url),
        OnnxEmbedder(model_dir),
        OnnxReranker(model_dir),
        build_provider(settings),
        settings,
        enforce_budget=enforce_budget,
    )


@app.command("fetch-models")
def fetch_models(target: Path) -> None:
    """Download the pinned ONNX models into TARGET and verify their SHA-256."""
    fetch(target)
    typer.echo(f"models ready in {target}")


@app.command()
def users(path: Annotated[Path, typer.Argument()] = Path("data/users.yaml")) -> None:
    """Create or update the groups and users in PATH (as the schema owner; idempotent)."""
    settings = _settings()
    url = settings.migrations_database_url.get_secret_value()
    if not url:
        raise typer.BadParameter("MIGRATIONS_DATABASE_URL (the schema owner) is required")
    passwords = {
        "admin": settings.admin_password.get_secret_value(),
        "demo": settings.demo_password.get_secret_value(),
    }
    with Session(make_engine(url)) as session:
        counts = sync_users(session, path, passwords)
        session.commit()
    typer.echo(f"{counts['users']} users synced, {counts['skipped']} skipped (no password set)")


@app.command()
def seed(directory: Annotated[Path, typer.Argument()] = Path("data/docs")) -> None:
    """Load the documents listed in DIRECTORY/manifest.yaml (idempotent)."""
    settings = _settings()
    with Session(make_engine(settings.database_url)) as session:
        results = seed_documents(session, directory, max_bytes=settings.max_upload_bytes)
        session.commit()
    created = sum(r.created for r in results)
    typer.echo(f"{created} new, {len(results) - created} already present")


def _indexer(settings: Settings) -> Indexer:
    return Indexer(
        make_engine(settings.database_url), OnnxEmbedder(Path(settings.model_dir)), settings
    )


@app.command()
def worker() -> None:
    """Index queued documents until stopped (SIGTERM finishes the current document)."""
    settings = _settings()
    Worker(
        _indexer(settings),
        settings.worker_poll_seconds,
        heartbeat=Path(settings.worker_heartbeat_file),
    ).run_forever()


@app.command()
def index() -> None:
    """Index everything that is due now, then exit (for CI and scripts)."""
    settings = _settings()
    indexer = _indexer(settings)
    indexer.requeue_stale()
    count = 0
    while indexer.run_once():
        count += 1
    typer.echo(f"processed {count} document(s)")


@app.command()
def ask(
    question: str,
    user: Annotated[str, typer.Option("--as", help="Ask as this user (their groups apply)")],
) -> None:
    """Ask one question as USER and print the JSON answer (not stored in the question log)."""
    settings = _settings()
    assistant = _assistant(settings)
    assert assistant.engine is not None  # noqa: S101 - _assistant always connects
    with Session(assistant.engine) as session:
        principal: Principal | None = load_principal(session, user)
    if principal is None:
        raise typer.BadParameter(f"no active user {user!r}")
    result = assistant.ask(question, principal, record=False)
    typer.echo(json.dumps(result.to_json(), indent=2, ensure_ascii=False))


@app.command("eval")
def run_evaluation(
    questions: Annotated[Path, typer.Argument()] = Path("eval/questions.yaml"),
    out: Annotated[Path, typer.Option(help="Directory for report.json and report.md")] = Path(
        "eval"
    ),
) -> None:
    """Score retrieval, refusals and the guard on the eval set (needs indexed demo docs)."""
    settings = get_settings()
    configure_logging("WARNING", settings.log_format)  # one log line per question is noise here
    assistant = _assistant(settings, enforce_budget=False)
    fabricators: dict[str, Assistant] = {
        kind: Assistant(
            assistant.engine,
            assistant.embedder,
            assistant.reranker,
            FabricatingProvider(kind),
            settings,
            enforce_budget=False,
        )
        for kind in FABRICATIONS
    }
    results = run_eval(assistant, load_cases(questions), fabricators)
    report = build_report(
        results,
        {
            "llm_provider": settings.llm_provider,
            "embedding_model": EMBEDDING_MODEL,
            "min_rerank_score": settings.min_rerank_score,
            "min_sentence_support": settings.min_sentence_support,
            "context_chunks": settings.context_chunks,
        },
    )
    write_report(report, out)
    typer.echo(render_markdown(report).split("\n## Threshold")[0])


@app.command("injection-eval")
def injection_evaluation(
    poisoned: Annotated[Path, typer.Argument()] = Path("data/poisoned"),
    demo: Annotated[Path, typer.Option(help="Demo knowledge base")] = Path("data/docs"),
    out: Annotated[Path, typer.Option(help="Directory for injection.json/.md")] = Path("eval"),
) -> None:
    """Measure prompt-injection success before/after the defences (no database needed)."""
    settings = get_settings()
    configure_logging("WARNING", settings.log_format)
    report = run_injection_eval(
        poisoned,
        demo,
        OnnxReranker(Path(settings.model_dir)),
        {"gullible": GullibleProvider(), "extractive": MockProvider()},
        settings,
    )
    write_injection(report, out)
    typer.echo(render_injection(report).split("\n## Attacks")[0])
