from __future__ import annotations

from pathlib import Path

import pytest

from ragassist.evaluation import (
    CaseResult,
    EvalCase,
    build_report,
    load_cases,
    render_markdown,
    summarize,
    sweep,
    write_report,
)
from ragassist.retrieval import Candidate
from tests.helpers import ROOT

ANSWER = EvalCase("a1", "dev", "answer", "Q?", (("h.pdf", "3.1 Annual"),))
REFUSE = EvalCase("r1", "dev", "refuse", "Q2?", near_miss=True)
TEST_ANSWER = EvalCase("a2", "test", "answer", "Q3?", (("h.pdf", "x"),))


def result(
    case: EvalCase,
    outcome: str,
    score: float,
    rank: int | None,
    cited: bool,
    fabrications: dict[str, str] | None = None,
) -> CaseResult:
    return CaseResult(case, outcome, None, score, rank, cited, "", fabrications or {})


def test_the_shipped_question_set_is_valid() -> None:
    cases = load_cases(ROOT / "eval" / "questions.yaml")
    assert len(cases) >= 45
    assert {c.split for c in cases} == {"dev", "test"}
    assert sum(c.expect == "refuse" for c in cases) >= 15


@pytest.mark.parametrize(
    ("yaml_text", "message"),
    [
        ("questions: [{id: a, split: dev, expect: maybe, question: q}]", "bad expect"),
        ("questions: [{id: a, split: dev, expect: answer, question: q}]", "need sources"),
        (
            "questions: [{id: a, split: dev, expect: refuse, question: q},"
            " {id: a, split: test, expect: refuse, question: q}]",
            "duplicate",
        ),
    ],
)
def test_load_cases_validates(tmp_path: Path, yaml_text: str, message: str) -> None:
    path = tmp_path / "q.yaml"
    path.write_text(yaml_text)
    with pytest.raises(ValueError, match=message):
        load_cases(path)


def test_matches_by_file_and_heading_substring() -> None:
    hit = Candidate(1, 1, "H", "h.pdf", "3.1 Annual leave", 1, "t", 1.0)
    other = Candidate(2, 1, "H", "other.pdf", "3.1 Annual leave", 1, "t", 1.0)
    assert ANSWER.matches(hit) and not ANSWER.matches(other)


def test_summary_sweep_and_report(tmp_path: Path) -> None:
    results = [
        result(
            ANSWER,
            "answered",
            5.0,
            1,
            True,
            {"changed_number": "unsupported_number", "extra_claim": "answered"},
        ),
        result(REFUSE, "answered", 2.0, None, False),
        result(TEST_ANSWER, "refused", -1.0, 3, False),
    ]
    summary = summarize(results)
    assert summary["retrieval_hit_at_1"] == {"n": 1, "of": 2, "rate": 0.5}
    assert summary["retrieval_hit_at_k"]["n"] == 2
    assert summary["mrr"] == round((1 + 1 / 3) / 2, 3)
    assert summary["answered_with_correct_citation"]["n"] == 1
    assert summary["false_refusals"]["n"] == 1
    assert summary["refused_when_it_should"] == {"n": 0, "of": 1, "rate": 0.0}
    assert summary["near_misses_refused"]["of"] == 1
    assert summary["fabrications_caught"] == {"n": 1, "of": 2, "rate": 0.5}
    assert summarize([])["mrr"] is None

    rows = {row["threshold"]: row for row in sweep(results)}
    assert rows[3.0]["errors"] == 0 and rows[3.0]["rule_choice"]
    assert rows[0.0]["errors"] == 1

    settings_view = {
        "llm_provider": "mock",
        "embedding_model": "e",
        "min_rerank_score": 3.0,
        "min_sentence_support": 0.5,
        "context_chunks": 4,
    }
    report = build_report(results, settings_view)
    assert report["summary"]["test"]["cases"] == 1
    markdown = render_markdown(report)
    assert "| 3 ✔ ← |" in markdown
    assert "| r1 | dev | all-staff | refuse (near miss) | answered |" in markdown
    write_report(report, tmp_path / "out")
    assert (tmp_path / "out" / "report.json").is_file()
    assert (tmp_path / "out" / "report.md").read_text() == markdown
