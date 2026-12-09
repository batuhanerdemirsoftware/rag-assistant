"""The answer pipeline against the indexed demo knowledge base (deterministic fake models)."""

from __future__ import annotations

import json

import pytest
from sqlalchemy import Engine, select, text
from sqlalchemy.orm import Session

from ragassist.answer import REFUSAL, Assistant, QuestionError
from ragassist.config import Settings
from ragassist.db.tables import Question
from ragassist.documents import set_active
from ragassist.guard import Reason
from ragassist.llm.base import LlmError, TransientLlmError
from ragassist.llm.mock import FabricatingProvider
from tests.helpers import (
    STAFF,
    HashEmbedder,
    OverlapReranker,
    ScriptedProvider,
    make_settings,
)

pytestmark = pytest.mark.usefixtures("seeded")
LEAVE = "How many days of paid annual leave do I get?"


def usage(owner_engine: Engine) -> int:
    with owner_engine.connect() as conn:
        return int(
            conn.execute(text("SELECT coalesce(sum(tokens), 0) FROM rag.llm_usage")).scalar_one()
        )


def make(web_engine: Engine, provider: object, **overrides: object) -> Assistant:
    settings = make_settings(**overrides)
    return Assistant(
        web_engine,
        HashEmbedder(),
        OverlapReranker(),
        provider,
        settings,  # type: ignore[arg-type]
        sleep=lambda _: None,
    )


def test_answer_cites_sources_and_is_logged(
    assistant: Assistant, owner_engine: Engine, provider: ScriptedProvider
) -> None:
    result = assistant.ask(f"  {LEAVE}​ ", STAFF)
    assert result.outcome == "answered" and result.reason is None
    assert "25 days of paid annual leave" in result.message
    assert result.citations[0].number == 1
    assert result.citations[0].label == "Employee Handbook 2026 › 3.1 Annual leave (p. 1)"
    assert all(s.citations == [1] for s in result.sentences)
    body = result.to_json()
    assert body["escalation_offered"] is False
    assert body["citations"][0]["source"].startswith("Employee Handbook 2026")
    assert "<sources>" in provider.prompts[0].user
    with Session(owner_engine) as session:
        row = session.scalars(select(Question)).one()
    assert row.id == result.question_id
    assert (row.question, row.outcome, row.provider) == (LEAVE, "answered", "scripted")
    assert row.asked_by == "leo"
    assert row.citations[0]["chunk_id"] == result.citations[0].chunk_id
    assert row.input_tokens > 0 and row.latency_ms >= 0
    assert usage(owner_engine) == row.input_tokens + row.output_tokens


def test_citation_numbers_follow_first_use(web_engine: Engine) -> None:
    script = json.dumps(
        {
            "answerable": True,
            "sentences": [
                {
                    "text": "Full-time employees receive 25 days of paid annual leave.",
                    "sources": [2, 1],
                },
                {
                    "text": "Full-time employees receive 25 days of paid annual leave.",
                    "sources": [1],
                },
            ],
        }
    )
    result = make(
        web_engine, ScriptedProvider([script]), min_sentence_support=0.0, min_rerank_score=-10
    ).ask(LEAVE, STAFF, record=False)
    assert result.outcome == "answered"
    assert [s.citations for s in result.sentences] == [[1, 2], [2]]
    assert result.citations[1].chunk_id == result.retrieved[0].chunk_id  # source 1 -> [2]
    assert [c.number for c in result.citations] == [1, 2]


def test_inactive_documents_are_never_retrieved(assistant: Assistant, web_engine: Engine) -> None:
    question = "Submit expense claims within 60 days, are paper receipts accepted?"
    files = {c.filename for c in assistant.ask(question, STAFF, record=False).retrieved}
    assert "expense-policy-2025.md" not in files
    with Session(web_engine) as session:
        set_active(session, 4, True, actor="t")
        session.commit()
    files = {c.filename for c in assistant.ask(question, STAFF, record=False).retrieved}
    assert "expense-policy-2025.md" in files


def test_low_confidence_is_refused_without_calling_the_model(
    assistant: Assistant, provider: ScriptedProvider, owner_engine: Engine
) -> None:
    result = assistant.ask("Explain quantum chromodynamics to me", STAFF)
    assert (result.outcome, result.reason, result.message) == (
        "refused",
        Reason.LOW_RETRIEVAL_SCORE,
        REFUSAL,
    )
    assert result.to_json()["escalation_offered"] is True
    assert provider.prompts == [] and usage(owner_engine) == 0


def test_empty_index(assistant: Assistant, owner_engine: Engine) -> None:
    with owner_engine.begin() as conn:
        conn.execute(text("UPDATE rag.documents SET active = false"))
    assert assistant.ask(LEAVE, STAFF).reason == Reason.EMPTY_INDEX


@pytest.mark.parametrize("question", ["   ", "​", "x" * 501])
def test_unusable_questions(assistant: Assistant, question: str) -> None:
    with pytest.raises(QuestionError):
        assistant.ask(question, STAFF)


def test_llm_outage_is_a_refusal_and_releases_the_budget(
    web_engine: Engine, owner_engine: Engine
) -> None:
    down = ScriptedProvider([TransientLlmError("503")] * 4)
    result = make(web_engine, down, llm_max_retries=3).ask(LEAVE, STAFF)
    assert result.reason == Reason.LLM_UNAVAILABLE
    assert len(down.prompts) == 4
    assert usage(owner_engine) == 0
    bad_key = ScriptedProvider([LlmError("401")])
    assert make(web_engine, bad_key).ask(LEAVE, STAFF).reason == Reason.LLM_UNAVAILABLE
    assert len(bad_key.prompts) == 1


@pytest.mark.parametrize(
    ("output", "reason"),
    [
        ("I think it's 25 days.", Reason.INVALID_MODEL_OUTPUT),
        ('{"answerable": false, "sentences": []}', Reason.MODEL_DECLINED),
        ('{"answerable": true, "sentences": []}', Reason.INVALID_MODEL_OUTPUT),
    ],
)
def test_bad_model_output_is_refused(
    web_engine: Engine, owner_engine: Engine, output: str, reason: Reason
) -> None:
    result = make(web_engine, ScriptedProvider([output])).ask(LEAVE, STAFF)
    assert (result.outcome, result.reason) == ("refused", reason)
    assert usage(owner_engine) == 150  # the call happened and is paid for
    with Session(owner_engine) as session:
        assert session.scalars(select(Question.reason)).one() == reason.value


@pytest.mark.parametrize(
    ("kind", "reason"),
    [
        ("changed_number", Reason.UNSUPPORTED_NUMBER),
        ("extra_claim", Reason.UNSUPPORTED_CLAIM),
        ("unknown_source", Reason.UNKNOWN_SOURCE),
    ],
)
def test_fabrications_are_caught(web_engine: Engine, kind: str, reason: Reason) -> None:
    result = make(web_engine, FabricatingProvider(kind)).ask(LEAVE, STAFF)  # type: ignore[arg-type]
    assert (result.outcome, result.reason) == ("refused", reason)
    assert result.detail


def test_daily_budget(web_engine: Engine, owner_engine: Engine, settings: Settings) -> None:
    tiny = make(web_engine, ScriptedProvider(), llm_daily_token_budget=100)
    assert tiny.ask(LEAVE, STAFF).reason == Reason.BUDGET_EXHAUSTED
    assert usage(owner_engine) == 0
    enough = make(web_engine, ScriptedProvider(), llm_daily_token_budget=5_000)
    assert enough.ask(LEAVE, STAFF).outcome == "answered"
    spent = usage(owner_engine)
    assert 0 < spent <= 5_000
    with owner_engine.begin() as conn:
        conn.execute(text("UPDATE rag.llm_usage SET tokens = 4900"))
    assert enough.ask(LEAVE, STAFF).reason == Reason.BUDGET_EXHAUSTED
    assert usage(owner_engine) == 4900
    unlimited = Assistant(
        web_engine,
        HashEmbedder(),
        OverlapReranker(),
        ScriptedProvider(),
        make_settings(llm_daily_token_budget=1),
        enforce_budget=False,
    )
    assert unlimited.ask(LEAVE, STAFF, record=False).outcome == "answered"
