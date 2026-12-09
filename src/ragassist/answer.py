"""Answer a question: retrieve, gate on confidence, ask the model, check, log.

Every path ends in a definite result: an answer whose sentences carry citations, or a
refusal ("I can't confirm that") with a machine-readable reason and an escalation offer.
Model outages, invalid output and an exhausted budget are refusals, not server errors.
"""

from __future__ import annotations

import random
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import Engine, insert, text

from ragassist.access import Principal
from ragassist.config import Settings
from ragassist.db.tables import Question
from ragassist.guard import InvalidOutputError, Reason, check_draft, parse_draft
from ragassist.llm.base import Completion, LlmError, Prompt, Provider, TransientLlmError
from ragassist.llm.prompt import build_prompt
from ragassist.logging import get_logger
from ragassist.models import Embedder, Reranker
from ragassist.retrieval import Candidate, retrieve
from ragassist.text import clean

log = get_logger(__name__)
REFUSAL = "I can't confirm that from the documents you can read."

_RESERVE = text(
    """
    INSERT INTO rag.llm_usage AS u (day, tokens)
    SELECT :day, :n WHERE :n <= :budget
    ON CONFLICT (day) DO UPDATE SET tokens = u.tokens + :n
     WHERE u.tokens + :n <= :budget
    RETURNING u.tokens
    """
)
_ADJUST = text("UPDATE rag.llm_usage SET tokens = greatest(0, tokens + :delta) WHERE day = :day")


class QuestionError(ValueError):
    """The question itself is unusable (empty or too long). Safe to show to the user."""


@dataclass(frozen=True)
class Citation:
    """A source shown under an answer, numbered in order of first use."""

    number: int
    chunk_id: int
    document_id: int
    label: str
    text: str
    access_groups: tuple[str, ...] = ()


@dataclass(frozen=True)
class AnswerSentence:
    """One sentence of the answer and the citation numbers it relies on."""

    text: str
    citations: list[int]


@dataclass
class AnswerResult:
    """What the chat shows, and what is stored in `rag.questions`."""

    outcome: str  # "answered" | "refused"
    message: str
    reason: Reason | None = None
    detail: str = ""
    sentences: list[AnswerSentence] = field(default_factory=list)
    citations: list[Citation] = field(default_factory=list)
    top_score: float | None = None
    retrieved: list[Candidate] = field(default_factory=list)
    question_id: int | None = None
    input_tokens: int = 0
    output_tokens: int = 0

    def to_json(self) -> dict[str, Any]:
        """Return the API representation (no internal scores of other chunks)."""
        return {
            "question_id": self.question_id,
            "outcome": self.outcome,
            "message": self.message,
            "reason": self.reason.value if self.reason else None,
            "sentences": [{"text": s.text, "citations": s.citations} for s in self.sentences],
            "citations": [
                {
                    "number": c.number,
                    "chunk_id": c.chunk_id,
                    "document_id": c.document_id,
                    "source": c.label,
                    "text": c.text,
                    "groups": list(c.access_groups),
                }
                for c in self.citations
            ],
            "escalation_offered": self.outcome == "refused",
        }


def complete_with_retries(
    provider: Provider,
    prompt: Prompt,
    settings: Settings,
    sleep: Callable[[float], None] = time.sleep,
) -> Completion:
    """Call the provider, retrying transient errors with exponential back-off and jitter.

    Re-raises the last transient error once `LLM_MAX_RETRIES` retries are used up;
    permanent errors are not retried.
    """
    attempt = 0
    while True:
        attempt += 1
        try:
            return provider.complete(prompt, settings.llm_max_output_tokens)
        except TransientLlmError:
            if attempt > settings.llm_max_retries:
                raise
            delay = min(
                settings.llm_backoff_max_seconds,
                settings.llm_backoff_base_seconds * 2 ** (attempt - 1),
            )
            sleep(delay * random.uniform(0.5, 1.0))  # noqa: S311 - jitter, not crypto


class Assistant:
    """The question-answering pipeline. Thread-safe: it holds no per-request state."""

    def __init__(
        self,
        engine: Engine | None,
        embedder: Embedder,
        reranker: Reranker,
        provider: Provider,
        settings: Settings,
        *,
        enforce_budget: bool = True,
        sleep: Callable[[float], None] = time.sleep,
        check_links: bool = True,  # False only to reproduce the v0.1.0 guard in the eval
    ) -> None:
        if engine is None and enforce_budget:
            raise ValueError("the token budget needs a database")
        self.engine = engine
        self.embedder = embedder
        self.reranker = reranker
        self.provider = provider
        self.settings = settings
        self.enforce_budget = enforce_budget
        self.check_links = check_links
        self.sleep = sleep

    def ask(self, question: str, principal: Principal, *, record: bool = True) -> AnswerResult:
        """Answer one question for one person, from the documents they may read.

        `record=False` skips the question log (used by the eval).
        """
        question = " ".join(clean(question).split())
        if not question:
            raise QuestionError("the question is empty")
        if len(question) > self.settings.max_question_chars:
            raise QuestionError(
                f"the question is longer than {self.settings.max_question_chars} characters"
            )
        started = time.monotonic()
        result = self._answer(question, principal)
        if record:
            result.question_id = self._record(question, result, started, principal)
        log.info(
            "question.done",
            question_id=result.question_id,
            outcome=result.outcome,
            reason=result.reason,
            user=principal.username,
            top_score=None if result.top_score is None else round(result.top_score, 2),
            latency_ms=int((time.monotonic() - started) * 1000),
        )
        return result

    def _answer(self, question: str, principal: Principal) -> AnswerResult:
        s = self.settings
        assert self.engine is not None  # noqa: S101 - `ask` always has a database
        with self.engine.begin() as conn:
            found = retrieve(
                conn,
                question,
                self.embedder,
                self.reranker,
                principal=principal,
                candidates=s.retrieval_candidates,
                rerank=s.rerank_candidates,
            )
        return self.respond(question, found)

    def respond(self, question: str, found: list[Candidate]) -> AnswerResult:
        """Gate, prompt, model, guard: everything after retrieval.

        Public so the injection eval can feed it candidates ranked in process.
        """
        s = self.settings
        if not found:
            return _refuse(Reason.EMPTY_INDEX, found)
        if found[0].score < s.min_rerank_score:
            return _refuse(Reason.LOW_RETRIEVAL_SCORE, found)
        sources = [c for c in found if c.score >= s.min_rerank_score][: s.context_chunks]
        prompt = build_prompt(question, sources)

        reserved = len(prompt.system + prompt.user) // 4 + s.llm_max_output_tokens
        day = datetime.now(UTC).date()  # settle against the day the tokens were reserved on
        if self.enforce_budget and not self._reserve(day, reserved):
            return _refuse(Reason.BUDGET_EXHAUSTED, found)
        try:
            completion = complete_with_retries(self.provider, prompt, s, self.sleep)
        except LlmError as exc:
            if self.enforce_budget:
                self._adjust(day, -reserved)
            log.warning("llm.failed", provider=self.provider.name, error=str(exc))
            return _refuse(Reason.LLM_UNAVAILABLE, found)
        if self.enforce_budget:
            self._adjust(day, completion.input_tokens + completion.output_tokens - reserved)

        try:
            draft = parse_draft(completion.text)
        except InvalidOutputError:
            return _refuse(Reason.INVALID_MODEL_OUTPUT, found, completion=completion)
        hosts = s.link_hosts if self.check_links else None
        verdict = check_draft(draft, sources, s.min_sentence_support, hosts)
        if verdict.reason is not None:
            return _refuse(verdict.reason, found, verdict.detail, completion)

        numbering: dict[int, int] = {}  # source index (1-based) -> citation number
        out: list[AnswerSentence] = []
        for sentence in draft.sentences:
            refs = [numbering.setdefault(n, len(numbering) + 1) for n in sentence.sources]
            out.append(AnswerSentence(sentence.text.strip(), sorted(set(refs))))
        citations = [
            Citation(
                number,
                sources[n - 1].chunk_id,
                sources[n - 1].document_id,
                sources[n - 1].label,
                sources[n - 1].text,
                sources[n - 1].access_groups,
            )
            for n, number in numbering.items()
        ]
        return AnswerResult(
            outcome="answered",
            message=" ".join(s.text for s in out),
            sentences=out,
            citations=citations,
            top_score=found[0].score,
            retrieved=found,
            input_tokens=completion.input_tokens,
            output_tokens=completion.output_tokens,
        )

    def _reserve(self, day: date, tokens: int) -> bool:
        """Reserve worst-case tokens for one call; False if today's budget would be exceeded."""
        assert self.engine is not None  # noqa: S101 - checked in __init__
        with self.engine.begin() as conn:
            row = conn.execute(
                _RESERVE,
                {
                    "day": day,
                    "n": tokens,
                    "budget": self.settings.llm_daily_token_budget,
                },
            ).first()
        return row is not None

    def _adjust(self, day: date, delta: int) -> None:
        if delta and self.engine is not None:
            with self.engine.begin() as conn:
                conn.execute(_ADJUST, {"day": day, "delta": delta})

    def _record(
        self, question: str, result: AnswerResult, started: float, principal: Principal
    ) -> int:
        assert self.engine is not None  # noqa: S101 - `ask` always has a database
        with self.engine.begin() as conn:
            return int(
                conn.execute(
                    insert(Question)
                    .values(
                        question=question,
                        outcome=result.outcome,
                        reason=result.reason.value if result.reason else None,
                        answer=result.message if result.outcome == "answered" else None,
                        citations=[
                            {"number": c.number, "chunk_id": c.chunk_id, "source": c.label}
                            for c in result.citations
                        ],
                        top_score=result.top_score,
                        provider=self.provider.name,
                        input_tokens=result.input_tokens,
                        output_tokens=result.output_tokens,
                        latency_ms=int((time.monotonic() - started) * 1000),
                        asked_by=principal.username,
                    )
                    .returning(Question.id)
                ).scalar_one()
            )


def _refuse(
    reason: Reason,
    found: list[Candidate],
    detail: str = "",
    completion: Completion | None = None,
) -> AnswerResult:
    return AnswerResult(
        outcome="refused",
        message=REFUSAL,
        reason=reason,
        detail=detail,
        top_score=found[0].score if found else None,
        retrieved=found,
        input_tokens=completion.input_tokens if completion else 0,
        output_tokens=completion.output_tokens if completion else 0,
    )
