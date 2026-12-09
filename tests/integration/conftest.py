"""Integration fixtures: a real PostgreSQL + pgvector with the same roles as production.

Set TEST_OWNER_URL / TEST_WORKER_URL / TEST_WEB_URL (the compose `tests` service and CI do).
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session

from ragassist.access import sync_users
from ragassist.answer import Assistant
from ragassist.config import Settings
from ragassist.db.session import make_engine
from ragassist.documents import seed
from ragassist.indexer import Indexer
from tests.helpers import (
    DOCS,
    PASSWORDS,
    HashEmbedder,
    OverlapReranker,
    ScriptedProvider,
    make_settings,
)

ROOT = Path(__file__).resolve().parents[2]
URLS = {k: os.environ.get(f"TEST_{k.upper()}_URL") for k in ("owner", "worker", "web")}

pytestmark = pytest.mark.integration


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    if all(URLS.values()):
        return
    skip = pytest.mark.skip(reason="TEST_OWNER_URL/TEST_WORKER_URL/TEST_WEB_URL not set")
    for item in items:
        if "integration" in str(item.path):
            item.add_marker(skip)


def alembic_config() -> Config:
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    return cfg


@pytest.fixture(scope="session")
def migrated() -> Iterator[None]:
    os.environ["MIGRATIONS_DATABASE_URL"] = URLS["owner"] or ""
    cfg = alembic_config()
    os.environ["RAG_ALLOW_LOSSY_DOWNGRADE"] = "1"  # a database left by an earlier run
    command.downgrade(cfg, "base")
    del os.environ["RAG_ALLOW_LOSSY_DOWNGRADE"]
    command.upgrade(cfg, "head")
    yield


@pytest.fixture(scope="session")
def owner_engine(migrated: None) -> Engine:
    engine = make_engine(URLS["owner"] or "")
    with Session(engine) as session:  # the demo groups and people, once per run
        sync_users(session, ROOT / "data" / "users.yaml", PASSWORDS)
        session.commit()
    return engine


@pytest.fixture(scope="session")
def worker_engine(migrated: None) -> Engine:
    return make_engine(URLS["worker"] or "")


@pytest.fixture(scope="session")
def web_engine(migrated: None) -> Engine:
    return make_engine(URLS["web"] or "")


@pytest.fixture(autouse=True)
def clean_db(owner_engine: Engine) -> None:
    with owner_engine.begin() as conn:
        conn.execute(
            text(
                "TRUNCATE rag.escalations, rag.questions, rag.chunks, rag.documents, "
                "rag.llm_usage, rag.admin_events RESTART IDENTITY CASCADE"
            )
        )


@pytest.fixture
def settings() -> Settings:
    return make_settings(database_url=URLS["web"] or "")


@pytest.fixture
def embedder() -> HashEmbedder:
    return HashEmbedder()


@pytest.fixture
def indexer(worker_engine: Engine, embedder: HashEmbedder, settings: Settings) -> Indexer:
    return Indexer(worker_engine, embedder, settings)


@pytest.fixture
def provider() -> ScriptedProvider:
    return ScriptedProvider()


@pytest.fixture
def assistant(
    web_engine: Engine, embedder: HashEmbedder, provider: ScriptedProvider, settings: Settings
) -> Assistant:
    return Assistant(
        web_engine, embedder, OverlapReranker(), provider, settings, sleep=lambda _: None
    )


def index_all(indexer: Indexer) -> int:
    count = 0
    while indexer.run_once():
        count += 1
    return count


@pytest.fixture
def seeded(web_engine: Engine, indexer: Indexer, settings: Settings) -> None:
    """The demo knowledge base, uploaded as the web role and indexed as the worker."""
    with Session(web_engine) as session:
        seed(session, DOCS, max_bytes=settings.max_upload_bytes)
        session.commit()
    assert index_all(indexer) == 8  # 7 indexed, the planted notice quarantined
