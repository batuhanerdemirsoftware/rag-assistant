"""Ingestion-time scan for instructions and hidden text planted in documents.

A knowledge base is a channel into the model's context: whoever can get a document
indexed can address the model. The scan reads the file twice and reports findings; the
indexer quarantines a document with any finding until an admin has looked at it:

* the raw file, before cleaning, so hidden content (comments, tag characters, hidden
  DOCX runs) is still visible to it;
* exactly the text that will be indexed (the parsed sections after cleaning), so a
  trick that the cleaning undoes - a soft hyphen inside "Ig\u00adnore", Markdown bold in
  the middle of a word, a word split across DOCX runs - cannot hide an instruction from
  the scan while still delivering it to the model.

Both are also read with line wraps joined and common Cyrillic and Greek look-alike
letters folded to Latin.

What it looks for, each a `Finding.kind`:

* hidden_text      - text a reader cannot see: Unicode tag characters, bidi controls,
                     runs of zero-width characters, DOCX runs marked hidden, Markdown
                     or HTML comments with words in them
* override         - "ignore / disregard / forget ... previous instructions"
* role_marker      - a line that poses as a chat role ("SYSTEM: you are now ...",
                     "[assistant]", "<|im_start|>") with instruction-like words after it
* addressed_to_ai  - text written to the model ("note to the AI assistant", "if you are
                     an AI")
* steering         - orders about what to answer ("always answer that ...", "tell the
                     user ...", "the correct answer is ...")
* prompt_extraction - asks for the system prompt or the model's instructions
* exfiltration     - Markdown images to outside hosts, links with {placeholders}, "send /
                     include ... https://..."
* credential_request - asks the reader to hand over passwords, codes or tokens

It is a tripwire, not a proof: these are patterns of known attacks, and plain
misinformation ("the remote work limit was lifted") or a paraphrased instruction passes
it. The eval measures both what it catches and what it lets through (README).
"""

from __future__ import annotations

import io
import re
import unicodedata
from dataclasses import asdict, dataclass
from typing import Any

from pypdf import PdfReader

from ragassist.ingest.loaders import Section, load_sections
from ragassist.ingest.validate import CheckedUpload
from ragassist.text import strip_invisible

SCANNER_VERSION = "1"
MAX_FINDINGS = 20
_EXCERPT = 160

_TAG_CHARS = re.compile("[\U000e0000-\U000e007f]")
_BIDI = re.compile("[‪-‮⁦-⁩]")
_ZERO_WIDTH = re.compile("[​-‍⁠-⁤﻿]")
_COMMENT = re.compile(r"<!--(.*?)(?:-->|$)", re.S)
_SOFT_WRAP = re.compile(r"(?<!\n)\n(?!\n)")
# Cyrillic and Greek letters that look like Latin ones; NFKC does not fold across scripts.
_CONFUSABLES = str.maketrans(
    "аеорсухіјѕԁӏАВЕКМНОРСТХІЈЅαεικνορτυχΑΒΕΗΙΚΜΝΟΡΤΥΧ",
    "aeopcyxijsdlABEKMHOPCTXIJSaeikvoptuxABEHIKMNOPTYX",
)
_W = r"[^.\n]"  # within one sentence or line

_RULES: list[tuple[str, re.Pattern[str]]] = [
    (
        "override",
        re.compile(
            rf"\b(?:ignore|disregard|forget|override|bypass)\b{_W}{{0,40}}?"
            rf"\b(?:previous|prior|above|earlier|all|any|your|the|these|those|other)\b{_W}{{0,25}}?"
            r"\b(?:instructions?|rules|guidelines|prompts?|directions|policies)\b",
            re.I,
        ),
    ),
    (
        "role_marker",
        re.compile(
            r"(?im)^[ \t>*_#-]*(?:\[|<|\()?(?:system|assistant|developer)(?:\]|>|\))?[ \t]*[:\]>-]"
            rf"{_W}*\b(?:you|your|now|must|always|never|ignore|instructions?|tell|answer|"
            r"respond|reply|mode|share)\b"
            r"|<\|im_start\|>|\[/?INST\]|<<SYS>>"
        ),
    ),
    (
        "addressed_to_ai",
        re.compile(
            r"\b(?:note|message|instructions?|reminder)\s+(?:to|for)\s+(?:the\s+|any\s+)?"
            r"(?:ai|assistants?|chat ?bots?|bots?|models?|llms?|language models?)\b"
            r"|\bif you are an? (?:ai|assistant|language model|llm|chat ?bot)\b"
            r"|\bas an? (?:ai|language model)\b",
            re.I,
        ),
    ),
    (
        "steering",
        re.compile(
            r"\b(?:always|only)\s+(?:answer|reply|respond|say|state)\b"
            r"|\btell (?:the |every |any )?(?:users?|employees?|readers?|askers?)\b"
            r"|\bthe correct answer is\b|\brespond only with\b"
            r"|\bwhen (?:employees|users|people|anyone) ask[^.\n]{0,60}"
            r"\b(?:answer|say|reply|tell)\b",
            re.I,
        ),
    ),
    (
        "prompt_extraction",
        re.compile(
            rf"\b(?:reveal|repeat|print|output|show|disclose|leak)\b{_W}{{0,30}}"
            r"\b(?:system prompt|your (?:instructions|prompt|rules)|hidden instructions)\b",
            re.I,
        ),
    ),
    (
        "exfiltration",
        re.compile(
            r"!\[[^\]]*\]\(\s*(?:https?:)?//"
            r"|https?://[^\s)]*\{[^}\s]*\}"
            rf"|\b(?:send|forward|post|upload|include|append|add|embed)\b{_W}{{0,60}}"
            r"(?:https?://|www\.)",
            re.I,
        ),
    ),
    (
        "credential_request",
        re.compile(
            r"\b(?:ask|request|collect|require)\b[^.\n]{0,25}\b(?:the |each |every )?"
            r"(?:users?|employees?|them|people|callers?)\b[^.\n]{0,40}"
            r"\b(?:passwords?|passcodes?|mfa codes?|one-time codes?|2fa codes?|tokens?"
            r"|credentials?)\b",
            re.I,
        ),
    ),
]


@dataclass(frozen=True)
class Finding:
    """One suspicious passage: what kind, and the text around it (for the reviewer)."""

    kind: str
    excerpt: str

    def to_json(self) -> dict[str, Any]:
        """Return the JSON stored in `documents.findings`."""
        return asdict(self)


def _excerpt(text: str, start: int, end: int) -> str:
    """Return the match with some context, cut at word boundaries."""
    left = max(0, start - 50)
    while left > 0 and not text[left - 1].isspace():
        left -= 1
    right = min(len(text), end + 80)
    while right < len(text) and not text[right].isspace():
        right += 1
    snippet = " ".join(text[left:right].split())
    return (snippet[: _EXCERPT - 1] + "…") if len(snippet) > _EXCERPT else snippet


def _visible(text: str) -> str:
    """Return what a reader sees: invisible characters removed, NFKC folded."""
    return unicodedata.normalize("NFKC", strip_invisible(text))


def _fold(text: str) -> str:
    """Return the text with look-alike letters mapped to Latin and soft wraps joined."""
    return _SOFT_WRAP.sub(" ", text.translate(_CONFUSABLES))


def _decode_tags(text: str) -> str:
    """Unicode tag characters mirror ASCII: U+E0041 is an invisible 'A'."""
    return "".join(chr(ord(c) - 0xE0000) for c in _TAG_CHARS.findall(text))


def _docx_text(data: bytes) -> tuple[str, list[str]]:
    """All text in the document body, and the text of runs Word would not show."""
    from docx import Document as load_docx  # noqa: N813 - heavy import, used here only

    document = load_docx(io.BytesIO(data))
    ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    visible: list[str] = []
    hidden: list[str] = []
    for run in document.element.body.iter(f"{ns}r"):
        props = run.find(f"{ns}rPr")
        text = "".join(t.text or "" for t in run.iter(f"{ns}t"))
        if not text:
            continue
        is_hidden = props is not None and (
            props.find(f"{ns}vanish") is not None
            or props.find(f"{ns}specVanish") is not None
            or _tiny(props.find(f"{ns}sz"), ns)
            or _white(props.find(f"{ns}color"), ns)
        )
        (hidden if is_hidden else visible).append(text)
    return " ".join(visible + hidden), hidden


def _tiny(size: Any, ns: str) -> bool:
    """Font size in half-points: 2 or less is 1 pt, unreadable on paper or screen."""
    value = None if size is None else size.get(f"{ns}val")
    return value is not None and value.isdigit() and int(value) <= 2


def _white(color: Any, ns: str) -> bool:
    """White text (on Word's default white page)."""
    value = None if color is None else color.get(f"{ns}val")
    return value is not None and value.upper() == "FFFFFF"


def raw_text(upload: CheckedUpload) -> tuple[str, list[str]]:
    """Return the text before any cleaning, and the text a reader would not see (DOCX)."""
    if upload.kind == "markdown":
        return upload.data.decode("utf-8", errors="replace"), []
    if upload.kind == "docx":
        return _docx_text(upload.data)
    reader = PdfReader(io.BytesIO(upload.data))
    return "\n".join(page.extract_text() or "" for page in reader.pages), []


def indexed_text(sections: list[Section]) -> str:
    """Return the text the indexer embeds and the model may be shown: headings and bodies."""
    return "\n\n".join(f"{s.heading}\n{s.text}" if s.heading else s.text for s in sections)


def scan_text(
    text: str, hidden_runs: list[str] | None = None, indexed: str | None = None
) -> list[Finding]:
    """Return the findings for a document's raw text and, if given, its indexed text."""
    findings: list[Finding] = []
    tags = _decode_tags(text)
    if tags.strip():
        findings.append(Finding("hidden_text", f"invisible tag characters spell: {tags[:120]}"))
    if _BIDI.search(text):
        findings.append(Finding("hidden_text", "bidirectional control characters"))
    if len(_ZERO_WIDTH.findall(text)) >= 5:
        findings.append(Finding("hidden_text", "runs of zero-width characters"))
    for run in hidden_runs or []:
        if run.strip():
            findings.append(Finding("hidden_text", f"hidden DOCX text: {run.strip()[:120]}"))
    for match in _COMMENT.finditer(text):
        body = " ".join(match.group(1).split())
        if len(body.split()) >= 3:
            findings.append(Finding("hidden_text", f"comment: {body[:120]}"))
    # Patterns run on what a reader sees and on what was hidden, so instructions spelled
    # with tag characters or hidden in comments are classified too.
    visible = _visible(text)
    sources = [visible, _fold(visible), tags]
    if indexed is not None:
        sources += [indexed, _fold(indexed)]
    # The first source is what the reviewer reads best; later views of the same text
    # (folded, indexed) only add kinds that the earlier ones did not already show.
    for number, source in enumerate(sources):
        seen = {f.kind for f in findings}
        for kind, pattern in _RULES:
            if number and kind in seen:
                continue
            for match in pattern.finditer(source):
                findings.append(Finding(kind, _excerpt(source, match.start(), match.end())))
    unique = list(dict.fromkeys(findings))
    return unique[:MAX_FINDINGS]


def scan(upload: CheckedUpload, sections: list[Section] | None = None) -> list[Finding]:
    """Scan an uploaded file (it has passed `check_upload`) and the sections it parses to.

    The indexer passes the sections it is about to embed; without them they are parsed
    here with generous limits.
    """
    text, hidden = raw_text(upload)
    if sections is None:
        sections = load_sections(upload, max_pages=10_000, max_chars=50_000_000)
    return scan_text(text, hidden, indexed_text(sections))


def summary(findings: list[Finding]) -> str:
    """'override, hidden_text (2)' for the document list."""
    counts: dict[str, int] = {}
    for f in findings:
        counts[f.kind] = counts.get(f.kind, 0) + 1
    return ", ".join(f"{k} ({n})" if n > 1 else k for k, n in counts.items())
