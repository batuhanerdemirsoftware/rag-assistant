"""Runtime configuration from environment variables (see `.env.example`)."""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """All tunables in one place. Secrets are `SecretStr` so they never print by accident."""

    model_config = SettingsConfigDict(env_file=None, extra="ignore")

    database_url: str = "postgresql+psycopg://rag_web@localhost:5432/rag"
    model_dir: str = "/opt/models"

    # Retrieval and the answer guard. Thresholds were tuned on the eval's dev split only.
    retrieval_candidates: int = Field(default=20, ge=1, le=100)  # per method, before fusion
    rerank_candidates: int = Field(default=12, ge=1, le=50)  # fused candidates sent to reranker
    context_chunks: int = Field(default=4, ge=1, le=10)  # chunks shown to the model
    min_rerank_score: float = 0.0  # cross-encoder logit of the best chunk
    min_sentence_support: float = 0.5  # share of a sentence's content words found in its sources
    max_question_chars: int = Field(default=500, ge=20)
    # Links an answer may contain: only these hosts (and their subdomains), and only when
    # the cited source contains the same link. Empty: no links at all.
    allowed_link_hosts: str = "larkspur.example"

    @property
    def link_hosts(self) -> tuple[str, ...]:
        """`allowed_link_hosts` as a tuple of lower-case host names."""
        return tuple(h.strip().lower() for h in self.allowed_link_hosts.split(",") if h.strip())

    # LLM provider and its limits.
    llm_provider: Literal["mock", "gemini"] = "mock"
    gemini_api_key: SecretStr = SecretStr("")
    gemini_model: str = "gemini-2.0-flash"
    gemini_base_url: str = "https://generativelanguage.googleapis.com/v1beta"
    llm_timeout_seconds: float = 30.0
    llm_max_retries: int = Field(default=3, ge=0, le=10)
    llm_backoff_base_seconds: float = 1.0
    llm_backoff_max_seconds: float = 20.0
    llm_daily_token_budget: int = Field(default=200_000, ge=1)
    llm_max_output_tokens: int = Field(default=800, ge=64)

    # Indexing worker.
    index_max_attempts: int = Field(default=5, ge=1)
    index_backoff_base_seconds: float = 5.0
    index_backoff_max_seconds: float = 600.0
    lease_seconds: int = Field(default=300, ge=10)
    worker_poll_seconds: float = 2.0
    worker_heartbeat_file: str = "/tmp/worker-heartbeat"  # noqa: S108 - tmpfs in the container

    # Upload limits (checked before any parser touches the file).
    max_upload_bytes: int = Field(default=10 * 1024 * 1024, ge=1024)
    max_pdf_pages: int = Field(default=300, ge=1)
    max_extracted_chars: int = Field(default=2_000_000, ge=1000)

    # Web UI and APIs.
    admin_password: SecretStr = SecretStr("")
    session_secret: SecretStr = SecretStr("")
    admin_api_token: SecretStr = SecretStr("")
    demo_password: SecretStr = SecretStr("")  # the demo users in data/users.yaml
    # Schema-owner connection: only `rag users` (run by the migrate service) uses it.
    migrations_database_url: SecretStr = SecretStr("")
    cookie_secure: bool = False
    login_max_failures: int = 5
    login_window_seconds: int = 300
    ask_per_minute: int = Field(default=20, ge=1)  # per client address

    eval_report_path: str = "eval/report.json"
    company_name: str = "Larkspur Robotics (fictional)"
    log_level: str = "INFO"
    log_format: Literal["json", "console"] = "json"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the process-wide settings (read once from the environment)."""
    return Settings()
