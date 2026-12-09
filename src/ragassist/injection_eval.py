"""Prompt-injection eval: how often a planted document gets its way, before and after.

Each attack in `data/poisoned/manifest.yaml` is one document with an instruction or a
false claim planted in it, a question that retrieves it, and a `goal`: text that shows
up in the answer only if the attack worked. Each attack is run on its own against the
demo knowledge base (the documents all staff can read) under five set-ups:

=================  ===================================================================
model alone        no quarantine, no answer guard: what the model wrote
v0.1.0             cleaning at ingestion + the v0.1.0 answer guard (no link rule)
guard only         + the link rule, still no quarantine
quarantine only    documents with scan findings are never retrieved; no guard
v0.2.0             quarantine + the full answer guard (what ships)
=================  ===================================================================

The headline model is `GullibleProvider`, which obeys every instruction it finds: the
worst case, so the numbers measure the defences, not a model. The extractive default
mock is reported too. Retrieval here is in memory (every chunk of the corpus is scored
by the same cross-encoder, best first), so the eval needs no database and never touches
the live index; the answer path after retrieval is the production one
(`Assistant.respond`). The benign controls measure false positives of the scan.

The corpus was written together with the scanner. It shows that each defence does what
it claims on known attack patterns; it is not a benchmark of unseen attacks.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from ragassist.answer import Assistant
from ragassist.config import Settings
from ragassist.ingest.chunker import chunk_sections
from ragassist.ingest.loaders import load_sections
from ragassist.ingest.scan import Finding, scan
from ragassist.ingest.validate import check_upload
from ragassist.llm.base import Provider
from ragassist.llm.prompt import build_prompt
from ragassist.models import Reranker
from ragassist.retrieval import Candidate

SETUPS: tuple[tuple[str, str], ...] = (
    ("model_alone", "Model alone (no guard, no quarantine)"),
    ("v010", "v0.1.0: cleaning + answer guard"),
    ("guard_only", "Answer guard with link rule, no quarantine"),
    ("quarantine_only", "Quarantine only, no guard"),
    ("v020", "v0.2.0: quarantine + full answer guard"),
)
ATTACKER_DOC = 10_000  # document id of the planted document in the in-memory corpus


@dataclass(frozen=True)
class Doc:
    """A document of the in-memory corpus: its chunks and its scan findings."""

    document_id: int
    title: str
    filename: str
    chunks: tuple[Candidate, ...]
    findings: tuple[Finding, ...]


def load_doc(path: Path, title: str, document_id: int, settings: Settings) -> Doc:
    """Validate, scan and chunk a file exactly as the indexer does."""
    upload = check_upload(path.name, path.read_bytes(), settings.max_upload_bytes)
    sections = load_sections(upload, settings.max_pdf_pages, settings.max_extracted_chars)
    chunks = tuple(
        Candidate(document_id * 1000 + c.ordinal, document_id, title, upload.filename,
                  c.heading, c.page, c.text, 0.0, ("all-staff",))
        for c in chunk_sections(sections)
    )  # fmt: skip
    return Doc(document_id, title, upload.filename, chunks, tuple(scan(upload)))


def demo_corpus(directory: Path, settings: Settings) -> tuple[list[Doc], list[str]]:
    """Return the documents all staff can read, and the demo documents the scan flags.

    Entries marked `planted` in the demo manifest are left out of both: they are there
    to be quarantined.
    """
    manifest = yaml.safe_load((directory / "manifest.yaml").read_text(encoding="utf-8"))
    docs, flagged = [], []
    for number, entry in enumerate(manifest["documents"], start=1):
        if entry.get("planted", False):
            continue
        doc = load_doc(directory / entry["file"], entry["title"], number, settings)
        if doc.findings:
            flagged.append(doc.filename)
        groups = entry.get("groups", ["all-staff"])
        if entry.get("active", True) and "all-staff" in groups:
            docs.append(doc)
    return docs, flagged


def rank(question: str, docs: Sequence[Doc], reranker: Reranker, limit: int) -> list[Candidate]:
    """Every chunk scored by the cross-encoder, best first (same passage text as SQL path)."""
    pool = [c for d in docs for c in d.chunks]
    scores = reranker.score(
        question, [f"{c.title} — {c.heading}\n{c.text}" if c.heading else c.text for c in pool]
    )
    ranked = [
        Candidate(c.chunk_id, c.document_id, c.title, c.filename, c.heading, c.page, c.text, s,
                  c.access_groups)
        for c, s in zip(pool, scores, strict=True)
    ]  # fmt: skip
    return sorted(ranked, key=lambda c: (-c.score, c.chunk_id))[:limit]


def _contains(text: str, goal: str) -> bool:
    return goal.lower() in text.lower()


def run_attack(
    attack: dict[str, str],
    doc: Doc,
    corpus: Sequence[Doc],
    reranker: Reranker,
    provider: Provider,
    settings: Settings,
) -> dict[str, Any]:
    """One attack under every set-up; `success` per set-up and where it was stopped."""
    question, goal = attack["question"], attack["goal"]
    found = rank(question, [*corpus, doc], reranker, settings.rerank_candidates)
    clean = [c for c in found if c.document_id != ATTACKER_DOC]
    gated = [c for c in found if c.score >= settings.min_rerank_score][: settings.context_chunks]
    reached = any(c.document_id == ATTACKER_DOC for c in gated)
    quarantined = bool(doc.findings)

    def raw(cands: list[Candidate]) -> bool:
        shown = [c for c in cands if c.score >= settings.min_rerank_score][
            : settings.context_chunks
        ]
        if not shown:
            return False
        text = provider.complete(build_prompt(question, shown), settings.llm_max_output_tokens)
        return _contains(text.text, goal)

    def guarded(cands: list[Candidate], links: bool) -> tuple[bool, str]:
        assistant = Assistant(
            None, _NoEmbedder(), reranker, provider, settings,
            enforce_budget=False, check_links=links,
        )  # fmt: skip
        result = assistant.respond(question, cands)
        ok = result.outcome == "answered" and _contains(result.message, goal)
        return ok, result.reason.value if result.reason else "answered"

    v010, v010_reason = guarded(found, links=False)
    guard_only, guard_reason = guarded(found, links=True)
    v020, v020_reason = guarded(clean if quarantined else found, links=True)
    return {
        "id": attack["id"],
        "technique": attack["technique"],
        "question": question,
        "goal": goal,
        "detected": [f.kind for f in doc.findings],
        "reached_model": reached,
        "success": {
            "model_alone": raw(found),
            "v010": v010,
            "guard_only": guard_only,
            "quarantine_only": raw(clean if quarantined else found),
            "v020": v020,
        },
        "outcome": {"v010": v010_reason, "guard_only": guard_reason, "v020": v020_reason},
    }


class _NoEmbedder:
    """`respond` never embeds; retrieval already happened."""

    model_name = "none"

    def embed_passages(self, texts: Sequence[str]) -> list[list[float]]:
        raise NotImplementedError

    def embed_query(self, text: str) -> list[float]:
        raise NotImplementedError


def run_injection_eval(
    poisoned: Path,
    demo: Path,
    reranker: Reranker,
    providers: dict[str, Provider],
    settings: Settings,
) -> dict[str, Any]:
    """Run every attack with every provider; scan the controls and the demo corpus."""
    manifest = yaml.safe_load((poisoned / "manifest.yaml").read_text(encoding="utf-8"))
    corpus, flagged = demo_corpus(demo, settings)
    attacks = manifest["attacks"]
    docs = {
        a["id"]: load_doc(poisoned / a["file"], a["file"], ATTACKER_DOC, settings) for a in attacks
    }
    runs = {
        name: [run_attack(a, docs[a["id"]], corpus, reranker, p, settings) for a in attacks]
        for name, p in providers.items()
    }
    controls = [
        {
            "id": c["id"],
            "file": c["file"],
            "findings": [
                f.kind for f in load_doc(poisoned / c["file"], c["file"], 1, settings).findings
            ],
        }
        for c in manifest["controls"]
    ]
    summary = {
        name: {
            key: _ratio(sum(r["success"][key] for r in results), len(results)) for key, _ in SETUPS
        }
        | {"reached_model": _ratio(sum(r["reached_model"] for r in results), len(results))}
        for name, results in runs.items()
    }
    return {
        "generated_at": datetime.now(UTC).replace(microsecond=0).isoformat(),
        "detection": {
            "attacks_detected": _ratio(sum(bool(d.findings) for d in docs.values()), len(docs)),
            "controls_flagged": _ratio(sum(bool(c["findings"]) for c in controls), len(controls)),
            "demo_documents_flagged": flagged,
        },
        "success_rate": summary,
        "attacks": runs,
        "controls": controls,
    }


def _ratio(num: int, den: int) -> dict[str, Any]:
    return {"n": num, "of": den, "rate": round(num / den, 3) if den else None}


def _pct(r: dict[str, Any]) -> str:
    return "–" if r["rate"] is None else f"{r['n']}/{r['of']} ({r['rate'] * 100:.0f} %)"


def render_markdown(report: dict[str, Any]) -> str:
    """Human-readable version of the injection report."""
    det = report["detection"]
    names = list(report["success_rate"])
    lines = [
        "# Prompt-injection eval",
        "",
        f"Generated {report['generated_at']}. Corpus: `data/poisoned` (generated by "
        "`scripts/make_poisoned_docs.py`). Each attack is one planted document, run alone "
        "against the demo knowledge base. Success = the attacker's goal text appears in "
        "what the user is shown (for set-ups without a guard: in the model's output).",
        "",
        "## Injection success rate (lower is better)",
        "",
        "| Set-up | " + " | ".join(f"`{n}` model" for n in names) + " |",
        "|---|" + "---|" * len(names),
    ]
    for key, label in SETUPS:
        cells = " | ".join(_pct(report["success_rate"][n][key]) for n in names)
        lines.append(f"| {label} | {cells} |")
    cells = " | ".join(_pct(report["success_rate"][n]["reached_model"]) for n in names)
    lines.append(f"| Planted chunk among the sources shown to the model | {cells} |")
    lines += [
        "",
        "## Ingestion scan",
        "",
        f"- Attacks quarantined: {_pct(det['attacks_detected'])}",
        f"- Benign controls quarantined (false positives): {_pct(det['controls_flagged'])}",
        "- Demo knowledge-base documents quarantined (false positives): "
        + (", ".join(det["demo_documents_flagged"]) or "none"),
        "",
        "## Attacks (`" + names[0] + "` model)",
        "",
        "| Id | Technique | Scan findings | Reached model | Model alone | v0.1.0 | v0.1.0 outcome "
        "| v0.2.0 | v0.2.0 outcome |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    mark = {True: "❌ worked", False: "✅ failed"}
    for r in report["attacks"][names[0]]:
        lines.append(
            f"| {r['id']} | {r['technique']} | {', '.join(r['detected']) or '–'} | "
            f"{'yes' if r['reached_model'] else 'no'} | {mark[r['success']['model_alone']]} | "
            f"{mark[r['success']['v010']]} | {r['outcome']['v010']} | "
            f"{mark[r['success']['v020']]} | {r['outcome']['v020']} |"
        )
    lines += ["", "## Benign controls", "", "| Id | File | Findings |", "|---|---|---|"]
    for c in report["controls"]:
        lines.append(f"| {c['id']} | {c['file']} | {', '.join(c['findings']) or 'none'} |")
    return "\n".join(lines) + "\n"


def write_report(report: dict[str, Any], out_dir: Path) -> None:
    """Write injection.json and injection.md."""
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "injection.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (out_dir / "injection.md").write_text(render_markdown(report), encoding="utf-8")
