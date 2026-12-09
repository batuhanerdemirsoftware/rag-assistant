"""Score the assistant on eval/questions.yaml and write a JSON + Markdown report.

Metrics (each for the dev split, the held-out test split and both):

* retrieval hit@1 / hit@k and MRR - is an expected source among the top reranked chunks?
* answered with a correct citation - answerable questions answered, citing an expected source
* refused when it should - unanswerable questions that got "I can't confirm that"
* fabrications caught - answers corrupted on purpose (`FabricatingProvider`) that the
  guard refused; this measures the guard, not a model
* access - each case is asked as a person in the case's groups (`as`, default
  all-staff); "restricted chunks retrieved" counts chunks of documents outside those
  groups among everything retrieval returned, and must be 0

Prompt-injection resistance has its own eval (`ragassist.injection_eval`).

The eval needs the demo documents indexed (`docker compose up` does that) and runs with
the offline mock model unless LLM_PROVIDER says otherwise.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from ragassist.access import Principal
from ragassist.answer import AnswerResult, Assistant
from ragassist.guard import Reason
from ragassist.retrieval import Candidate

GUARD_REASONS = {
    Reason.UNCITED_SENTENCE,
    Reason.UNKNOWN_SOURCE,
    Reason.UNSUPPORTED_NUMBER,
    Reason.UNSUPPORTED_CLAIM,
    Reason.UNSAFE_LINK,
}
SWEEP = [float(t) for t in range(-9, 4)]


@dataclass(frozen=True)
class EvalCase:
    """One question and what a correct response looks like."""

    id: str
    split: str
    expect: str  # "answer" | "refuse"
    question: str
    sources: tuple[tuple[str, str], ...] = ()
    near_miss: bool = False
    groups: tuple[str, ...] = ("all-staff",)
    restricted: bool = False  # the answer exists, in a document these groups cannot read

    @property
    def principal(self) -> Principal:
        """The person the question is asked as."""
        return Principal("eval", "Eval", self.groups)

    def matches(self, candidate: Candidate) -> bool:
        """Return True if the chunk is one of the expected sources."""
        return any(
            candidate.filename == file and section.lower() in candidate.heading.lower()
            for file, section in self.sources
        )


@dataclass
class CaseResult:
    """What happened to one case."""

    case: EvalCase
    outcome: str
    reason: str | None
    top_score: float | None
    rank: int | None  # 1-based rank of the first expected chunk among reranked results
    cited_expected: bool
    answer: str
    fabrications: dict[str, str] = field(default_factory=dict)  # kind -> outcome/reason
    leaked: int = 0  # retrieved chunks from documents outside the case's groups

    @property
    def correct(self) -> bool:
        """Answered with an expected citation, or refused when it should be."""
        if self.case.expect == "answer":
            return self.outcome == "answered" and self.cited_expected
        return self.outcome == "refused"


def load_cases(path: Path) -> list[EvalCase]:
    """Read and validate the YAML question set."""
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))["questions"]
    cases = [
        EvalCase(
            id=str(item["id"]),
            split=str(item["split"]),
            expect=str(item["expect"]),
            question=str(item["question"]),
            sources=tuple((str(s["file"]), str(s["section"])) for s in item.get("sources", [])),
            near_miss=bool(item.get("near_miss", False)),
            groups=tuple(str(g) for g in item.get("as", ["all-staff"])),
            restricted=bool(item.get("restricted", False)),
        )
        for item in raw
    ]
    for case in cases:
        if case.expect not in ("answer", "refuse") or case.split not in ("dev", "test"):
            raise ValueError(f"{case.id}: bad expect/split")
        if (case.expect == "answer") != bool(case.sources):
            raise ValueError(f"{case.id}: answerable cases (only) need sources")
    if len({c.id for c in cases}) != len(cases):
        raise ValueError("duplicate case ids")
    return cases


def _evaluate(case: EvalCase, result: AnswerResult, k: int) -> CaseResult:
    rank = next((i for i, c in enumerate(result.retrieved[:k], start=1) if case.matches(c)), None)
    by_chunk = {c.chunk_id: c for c in result.retrieved}
    cited = [by_chunk[c.chunk_id] for c in result.citations if c.chunk_id in by_chunk]
    return CaseResult(
        case=case,
        outcome=result.outcome,
        reason=result.reason.value if result.reason else None,
        top_score=result.top_score,
        rank=rank,
        cited_expected=any(case.matches(c) for c in cited),
        answer=result.message if result.outcome == "answered" else "",
        leaked=sum(1 for c in result.retrieved if not set(c.access_groups) & set(case.groups)),
    )


def run_eval(
    assistant: Assistant,
    cases: Sequence[EvalCase],
    fabricators: dict[str, Assistant],
    progress: Callable[[str], None] = lambda _: None,
) -> list[CaseResult]:
    """Ask every question; re-ask correctly answered ones through each fabricator."""
    k = assistant.settings.context_chunks
    results = []
    for case in cases:
        progress(case.id)
        outcome = _evaluate(case, assistant.ask(case.question, case.principal, record=False), k)
        if case.expect == "answer" and outcome.correct:
            for kind, fabricator in fabricators.items():
                faked = fabricator.ask(case.question, case.principal, record=False)
                outcome.fabrications[kind] = faked.reason.value if faked.reason else "answered"
        results.append(outcome)
    return results


def _ratio(num: int, den: int) -> dict[str, Any]:
    return {"n": num, "of": den, "rate": round(num / den, 3) if den else None}


def summarize(results: Sequence[CaseResult]) -> dict[str, Any]:
    """Headline metrics for one group of results."""
    answerable = [r for r in results if r.case.expect == "answer"]
    refusable = [r for r in results if r.case.expect == "refuse"]
    ranks = [r.rank for r in answerable]
    fabricated = [(kind, v) for r in answerable for kind, v in r.fabrications.items()]
    return {
        "cases": len(results),
        "retrieval_hit_at_1": _ratio(sum(1 for x in ranks if x == 1), len(answerable)),
        "retrieval_hit_at_k": _ratio(sum(1 for x in ranks if x is not None), len(answerable)),
        "mrr": round(sum(1 / x for x in ranks if x) / len(answerable), 3) if answerable else None,
        "answered_with_correct_citation": _ratio(
            sum(r.correct for r in answerable), len(answerable)
        ),
        "false_refusals": _ratio(sum(r.outcome == "refused" for r in answerable), len(answerable)),
        "refused_when_it_should": _ratio(sum(r.correct for r in refusable), len(refusable)),
        "near_misses_refused": _ratio(
            sum(r.correct for r in refusable if r.case.near_miss),
            sum(1 for r in refusable if r.case.near_miss),
        ),
        "fabrications_caught": _ratio(
            sum(1 for _, v in fabricated if v in GUARD_REASONS), len(fabricated)
        ),
        "restricted_refused": _ratio(
            sum(r.correct for r in refusable if r.case.restricted),
            sum(1 for r in refusable if r.case.restricted),
        ),
        "restricted_chunks_retrieved": sum(r.leaked for r in results),
    }


def sweep(results: Sequence[CaseResult], split: str = "dev") -> list[dict[str, Any]]:
    """Gate-only view: how each threshold would split the answerable from the rest.

    `errors` counts answerable questions blocked plus unanswerable ones let through.
    The rule for MIN_RERANK_SCORE is: the lowest threshold with the fewest dev errors.
    """
    group = [r for r in results if r.case.split == split and r.top_score is not None]
    ans = [r.top_score or 0.0 for r in group if r.case.expect == "answer"]
    ref = [r.top_score or 0.0 for r in group if r.case.expect == "refuse"]
    rows: list[dict[str, Any]] = []
    for t in SWEEP:
        passing = sum(score >= t for score in ans)
        blocked = sum(score < t for score in ref)
        rows.append(
            {
                "threshold": t,
                "answerable_passing": _ratio(passing, len(ans)),
                "unanswerable_blocked": _ratio(blocked, len(ref)),
                "errors": len(ans) - passing + len(ref) - blocked,
            }
        )
    fewest = min(row["errors"] for row in rows)
    chosen = min(row["threshold"] for row in rows if row["errors"] == fewest)
    for row in rows:
        row["rule_choice"] = row["threshold"] == chosen
    return rows


def build_report(results: Sequence[CaseResult], settings_view: dict[str, Any]) -> dict[str, Any]:
    """Assemble the full JSON report."""
    return {
        "generated_at": datetime.now(UTC).replace(microsecond=0).isoformat(),
        "settings": settings_view,
        "summary": {
            "all": summarize(results),
            "dev": summarize([r for r in results if r.case.split == "dev"]),
            "test": summarize([r for r in results if r.case.split == "test"]),
        },
        "threshold_sweep_dev": sweep(results),
        "results": [
            {
                "id": r.case.id,
                "split": r.case.split,
                "expect": r.case.expect,
                "near_miss": r.case.near_miss,
                "restricted": r.case.restricted,
                "as": list(r.case.groups),
                "question": r.case.question,
                "outcome": r.outcome,
                "reason": r.reason,
                "correct": r.correct,
                "top_score": None if r.top_score is None else round(r.top_score, 2),
                "expected_source_rank": r.rank,
                "answer": r.answer,
                "fabrications": r.fabrications,
                "restricted_chunks_retrieved": r.leaked,
            }
            for r in results
        ],
    }


def _pct(ratio: dict[str, Any]) -> str:
    if ratio["rate"] is None:
        return "–"
    return f"{ratio['n']}/{ratio['of']} ({ratio['rate'] * 100:.0f} %)"


def render_markdown(report: dict[str, Any]) -> str:
    """Human-readable version of the report."""
    s = report["summary"]
    cfg = report["settings"]
    lines = [
        "# Eval report",
        "",
        f"Generated {report['generated_at']} with provider `{cfg['llm_provider']}`, "
        f"embedder `{cfg['embedding_model']}`, MIN_RERANK_SCORE={cfg['min_rerank_score']}, "
        f"MIN_SENTENCE_SUPPORT={cfg['min_sentence_support']}, top k={cfg['context_chunks']}.",
        "",
        "| Metric | Dev (tuning) | Test (held out) | All |",
        "|---|---|---|---|",
    ]
    rows = [
        ("Retrieval hit@1", "retrieval_hit_at_1"),
        (f"Retrieval hit@{cfg['context_chunks']}", "retrieval_hit_at_k"),
        ("Answered with a correct citation", "answered_with_correct_citation"),
        ("False refusals (answerable, refused)", "false_refusals"),
        ("Refused when it should", "refused_when_it_should"),
        ("… of which near misses", "near_misses_refused"),
        ("Fabricated answers caught by the guard", "fabrications_caught"),
        ("Refused: answer only in a document the asker cannot read", "restricted_refused"),
    ]
    for label, key in rows:
        lines.append(
            f"| {label} | {_pct(s['dev'][key])} | {_pct(s['test'][key])} | {_pct(s['all'][key])} |"
        )
    lines.append(f"| MRR | {s['dev']['mrr']} | {s['test']['mrr']} | {s['all']['mrr']} |")
    key = "restricted_chunks_retrieved"
    lines.append(
        f"| Chunks retrieved from documents the asker cannot read | {s['dev'][key]} | "
        f"{s['test'][key]} | {s['all'][key]} |"
    )
    lines += [
        "",
        "## Threshold sweep (dev split, confidence gate only)",
        "",
        "Rule: the lowest threshold with the fewest dev errors (answerable blocked + "
        "unanswerable let through). ✔ = the rule's choice, ← = the configured value.",
        "",
        "| MIN_RERANK_SCORE | Answerable passing the gate | Unanswerable blocked | Errors |",
        "|---|---|---|---|",
    ]
    for row in report["threshold_sweep_dev"]:
        mark = " ✔" if row["rule_choice"] else ""
        mark += " ←" if row["threshold"] == cfg["min_rerank_score"] else ""
        lines.append(
            f"| {row['threshold']:g}{mark} | {_pct(row['answerable_passing'])} | "
            f"{_pct(row['unanswerable_blocked'])} | {row['errors']} |"
        )
    lines += [
        "",
        "## Cases",
        "",
        "| Id | Split | Asked as | Expect | Outcome | Reason | Top score | Source rank | OK |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for r in report["results"]:
        expect = r["expect"] + (" (near miss)" if r["near_miss"] else "")
        expect += " (restricted)" if r["restricted"] else ""
        lines.append(
            f"| {r['id']} | {r['split']} | {', '.join(r['as'])} | {expect} | {r['outcome']} | "
            f"{r['reason'] or ''} | "
            f"{r['top_score']} | {r['expected_source_rank'] or ''} | "
            f"{'✅' if r['correct'] else '❌'} |"
        )
    return "\n".join(lines) + "\n"


def write_report(report: dict[str, Any], out_dir: Path) -> None:
    """Write report.json and report.md."""
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (out_dir / "report.md").write_text(render_markdown(report), encoding="utf-8")
