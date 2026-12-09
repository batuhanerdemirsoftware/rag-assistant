"""Shared test helpers: settings, deterministic stand-ins for the models, sample files."""

from __future__ import annotations

import hashlib
import io
import math
import zipfile
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

from docx import Document as DocxDocument
from fpdf import FPDF
from pydantic import SecretStr

from ragassist.access import Principal
from ragassist.config import Settings
from ragassist.llm.base import Completion, Prompt
from ragassist.llm.mock import MockProvider
from ragassist.models import EMBEDDING_DIM
from ragassist.text import content_words

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "data" / "docs"
PASSWORDS = {"admin": "test-password", "demo": "demo-password"}

# The demo people (data/users.yaml), as the answer pipeline sees them.
STAFF = Principal("leo", "Leo Brandt", ("all-staff",))
PEOPLE = Principal("noor", "Noor Haddad", ("all-staff", "people-team"))
ENGINEER = Principal("sam", "Sam Okafor", ("all-staff", "engineering"))
LEADER = Principal("mara", "Mara Lindqvist", ("all-staff", "leadership"))
NOBODY = Principal("ghost", "No groups", ())


def make_settings(**overrides: Any) -> Settings:
    base: dict[str, Any] = {
        "llm_backoff_base_seconds": 0.0,
        "llm_backoff_max_seconds": 0.0,
        "index_backoff_base_seconds": 0.0,
        "index_backoff_max_seconds": 0.0,
        "admin_password": SecretStr("test-password"),
        "session_secret": SecretStr("test-session-secret"),
        "admin_api_token": SecretStr("test-api-token"),
        "demo_password": SecretStr("demo-password"),
        "eval_report_path": str(ROOT / "eval" / "report.json"),
        "min_rerank_score": 0.0,
        "log_format": "console",
    }
    base.update(overrides)
    return Settings(**base)


class HashEmbedder:
    """Bag-of-words vectors: deterministic, fast, and similar texts get similar vectors."""

    model_name = "hash-embedder-test"

    def _vector(self, text: str) -> list[float]:
        vec = [0.0] * EMBEDDING_DIM
        for word in content_words(text):
            digest = hashlib.sha256(word.encode()).digest()
            vec[int.from_bytes(digest[:4], "big") % EMBEDDING_DIM] += 1.0
        norm = math.sqrt(sum(x * x for x in vec)) or 1.0
        return [x / norm for x in vec]

    def embed_passages(self, texts: Sequence[str]) -> list[list[float]]:
        return [self._vector(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._vector(text)


class OverlapReranker:
    """Score = 10 x share of the query's content words in the passage, minus 5.

    So a passage with all question words scores 5, one with none scores -5; with the
    default threshold of 0, at least half of the words must match.
    """

    def score(self, query: str, passages: Sequence[str]) -> list[float]:
        wanted = content_words(query) or {""}
        return [10 * len(wanted & content_words(p)) / len(wanted) - 5 for p in passages]


class ScriptedProvider:
    """Returns/raises the given items in order, then falls back to the mock model."""

    name = "scripted"

    def __init__(self, script: Iterable[str | Exception] = ()) -> None:
        self.script = list(script)
        self.prompts: list[Prompt] = []
        self.fallback = MockProvider()

    def complete(self, prompt: Prompt, max_output_tokens: int) -> Completion:
        self.prompts.append(prompt)
        if self.script:
            item = self.script.pop(0)
            if isinstance(item, Exception):
                raise item
            return Completion(item, 100, 50, "scripted-1")
        return self.fallback.complete(prompt, max_output_tokens)


def markdown_bytes(body: str = "# Policies\n\n## Parking\n\nVisitors park in bay 7.\n") -> bytes:
    return body.encode()


def pdf_bytes(pages: Sequence[Sequence[str]], footer: str | None = None) -> bytes:
    """A small PDF: each page is a list of lines; an optional footer on every page."""

    class Pdf(FPDF):
        def footer(self) -> None:
            if footer:
                self.set_y(-15)
                self.set_font("Helvetica", size=8)
                self.cell(0, 10, f"{footer} page {self.page_no()}")

    pdf = Pdf()
    pdf.set_font("Helvetica", size=11)
    for lines in pages:
        pdf.add_page()
        for line in lines:
            pdf.multi_cell(0, 6, line, new_x="LMARGIN", new_y="NEXT")
    return bytes(pdf.output())


def docx_bytes(build: Any = None) -> bytes:
    doc = DocxDocument()
    if build is None:
        doc.add_heading("Guide", level=0)
        doc.add_heading("Parking", level=1)
        doc.add_paragraph("Visitors park in bay 7.")
        doc.add_heading("Details", level=2)
        doc.add_paragraph("The barrier opens with the badge.")
        table = doc.add_table(rows=1, cols=2)
        table.rows[0].cells[0].text = "Bay"
        table.rows[0].cells[1].text = "7"
    else:
        build(doc)
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


def zip_bytes(entries: dict[str, bytes]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    return out.getvalue()
