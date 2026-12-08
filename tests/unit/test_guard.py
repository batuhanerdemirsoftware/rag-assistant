from __future__ import annotations

import json

import pytest

from ragassist.guard import Draft, InvalidOutputError, Reason, check_draft, parse_draft
from ragassist.retrieval import Candidate

SOURCES = [
    Candidate(
        1,
        1,
        "Handbook",
        "h.pdf",
        "3.1 Annual leave",
        4,
        "Full-time employees receive 25 days of paid annual leave per year.",
        5.0,
    ),
    Candidate(
        2,
        1,
        "Handbook",
        "h.pdf",
        "4.3 Limits",
        5,
        "Meals with clients are reimbursed up to EUR 60 per person.",
        3.0,
    ),
]


def draft(*sentences: tuple[str, list[int]], answerable: bool = True) -> Draft:
    return Draft.model_validate(
        {"answerable": answerable, "sentences": [{"text": t, "sources": s} for t, s in sentences]}
    )


def test_parse_accepts_plain_and_fenced_json() -> None:
    body = {"answerable": True, "sentences": [{"text": "x", "sources": [1]}]}
    assert parse_draft(json.dumps(body)).sentences[0].text == "x"
    assert parse_draft("```json\n" + json.dumps(body) + "\n```").answerable


@pytest.mark.parametrize(
    "raw",
    [
        "Sure! Employees get 25 days.",
        '{"answerable": "yes", "sentences": []}',
        '{"answerable": true, "sentences": [{"text": "x", "sources": ["1"]}]}',
        '{"answerable": true, "sentences": [], "note": "extra"}',
        '{"answerable": true, "sentences": [{"text": "", "sources": [1]}]}',
        json.dumps({"answerable": True, "sentences": [{"text": "x", "sources": [1]}] * 7}),
    ],
)
def test_parse_rejects_anything_else(raw: str) -> None:
    with pytest.raises(InvalidOutputError):
        parse_draft(raw)


def test_grounded_answer_passes() -> None:
    verdict = check_draft(
        draft(
            ("Full-time employees get 25 days of paid annual leave.", [1]),
            ("Client meals are reimbursed up to EUR 60 per person.", [2]),
        ),
        SOURCES,
        0.5,
    )
    assert verdict.reason is None


@pytest.mark.parametrize(
    ("d", "reason"),
    [
        (draft(answerable=False), Reason.MODEL_DECLINED),
        (draft(), Reason.INVALID_MODEL_OUTPUT),
        (draft(("Employees get 25 days.", [])), Reason.UNCITED_SENTENCE),
        (draft(("Employees get 25 days.", [3])), Reason.UNKNOWN_SOURCE),
        (draft(("Employees get 25 days.", [0])), Reason.UNKNOWN_SOURCE),
        (draft(("Employees get 30 days of paid annual leave.", [1])), Reason.UNSUPPORTED_NUMBER),
        # the number exists, but in a source the sentence does not cite
        (draft(("Employees get 60 days of annual leave.", [1])), Reason.UNSUPPORTED_NUMBER),
        (
            draft(("Managers approve exceptions at their own discretion.", [1])),
            Reason.UNSUPPORTED_CLAIM,
        ),
    ],
)
def test_guard_refusals(d: Draft, reason: Reason) -> None:
    assert check_draft(d, SOURCES, 0.5).reason == reason


def test_heading_counts_as_support_and_wordless_sentences_pass() -> None:
    assert check_draft(draft(("Annual leave: 25 days.", [1])), SOURCES, 0.9).reason is None
    assert check_draft(draft(("—", [1])), SOURCES, 0.9).reason is None
