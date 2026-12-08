"""Turn PDF, DOCX and Markdown files into sections: heading, page and clean text.

Sections keep the structure a citation needs ("3.1 Annual leave", page 4). Each loader
only reads text; embedded scripts, macros, images and links are ignored.
"""

from __future__ import annotations

import io
import re
from collections import Counter
from dataclasses import dataclass

from docx import Document as load_docx  # noqa: N813 - it is a factory function
from docx.table import Table
from docx.text.paragraph import Paragraph
from pypdf import PdfReader

from ragassist.ingest.validate import CheckedUpload, UploadRejectedError
from ragassist.text import clean

# "3", "3.1" or "3.1.2" followed by a capitalised title, on a line of its own.
_NUMBERED_HEADING = re.compile(r"^(\d+(?:\.\d+){0,2})\.?\s+([A-Z][^.!?]{1,78})$")
_MD_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*$")
_MD_NOISE = re.compile(r"(\*\*|__|`|^>\s?|^\s*[-*+]\s+(?=\S))", re.M)


@dataclass(frozen=True)
class Section:
    """A piece of a document under one heading (and on one page, for PDFs)."""

    heading: str
    text: str
    page: int | None = None


def load_sections(upload: CheckedUpload, max_pages: int, max_chars: int) -> list[Section]:
    """Parse the upload into non-empty sections, or raise `UploadRejectedError`."""
    if upload.kind == "pdf":
        sections = _pdf_sections(upload.data, max_pages)
    elif upload.kind == "docx":
        sections = _docx_sections(upload.data)
    else:
        sections = markdown_sections(upload.data.decode("utf-8"))
    sections = [s for s in sections if s.text]
    if not sections:
        raise UploadRejectedError("no text could be extracted (scanned PDFs need OCR first)")
    if sum(len(s.text) for s in sections) > max_chars:
        raise UploadRejectedError("the document has more text than the configured limit")
    return sections


def markdown_sections(source: str) -> list[Section]:
    """Split Markdown at headings; the heading path is kept as 'Parent > Child'."""
    path: list[tuple[int, str]] = []
    sections: list[Section] = []
    lines: list[str] = []
    in_code = False

    def flush() -> None:
        body = clean(_MD_NOISE.sub("", "\n".join(lines)))
        if body:
            sections.append(Section(" > ".join(t for _, t in path), body))
        lines.clear()

    for line in clean(source).split("\n"):
        if line.startswith("```"):
            in_code = not in_code
            continue
        match = None if in_code else _MD_HEADING.match(line)
        if match:
            flush()
            level = len(match.group(1))
            path = [(lvl, t) for lvl, t in path if lvl < level]
            path.append((level, _MD_NOISE.sub("", match.group(2)).strip()))
        else:
            lines.append(line)
    flush()
    return sections


def _docx_sections(data: bytes) -> list[Section]:
    """Paragraphs under Word heading styles; tables become 'cell | cell' lines."""
    try:
        document = load_docx(io.BytesIO(data))
    except Exception as exc:  # python-docx raises many types for broken files
        raise UploadRejectedError("the DOCX file could not be read") from exc
    path: list[tuple[int, str]] = []
    sections: list[Section] = []
    lines: list[str] = []

    def flush() -> None:
        body = clean("\n".join(lines))
        if body:
            sections.append(Section(" > ".join(t for _, t in path), body))
        lines.clear()

    body = document.element.body
    for child in body.iterchildren():
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "p":
            paragraph = Paragraph(child, document._body)
            style = (paragraph.style.name if paragraph.style is not None else "") or ""
            text = paragraph.text.strip()
            if style.startswith("Heading") and text:
                flush()
                level = int(style.split()[-1]) if style.split()[-1].isdigit() else 1
                path = [(lvl, t) for lvl, t in path if lvl < level]
                path.append((level, text))
            elif style == "Title":
                continue
            else:
                lines.append(text)
        elif tag == "tbl":
            table = Table(child, document._body)
            for row in table.rows:
                cells = [c.text.strip() for c in row.cells]
                lines.append(" | ".join(dict.fromkeys(c for c in cells if c)))
    flush()
    return sections


def _pdf_sections(data: bytes, max_pages: int) -> list[Section]:
    """Text per page; numbered lines ('3.1 Annual leave') start sections.

    Lines that repeat on most pages (running headers and footers) are dropped.
    """
    try:
        reader = PdfReader(io.BytesIO(data))
        encrypted = reader.is_encrypted
        page_count = 0 if encrypted else len(reader.pages)
    except Exception as exc:  # pypdf raises many types for broken files
        raise UploadRejectedError("the PDF file could not be read") from exc
    if encrypted:
        raise UploadRejectedError("encrypted PDFs are not accepted")
    if page_count > max_pages:
        raise UploadRejectedError(f"the PDF has more than {max_pages} pages")
    try:
        pages = [clean(page.extract_text() or "") for page in reader.pages]
    except Exception as exc:
        raise UploadRejectedError("the PDF text could not be extracted") from exc

    page_lines = [[ln for ln in p.split("\n") if ln] for p in pages]
    repeated = _running_lines(page_lines)
    heading = ""
    sections: list[Section] = []
    for number, lines in enumerate(page_lines, start=1):
        buffer: list[str] = []
        for line in lines:
            if _strip_page_number(line) in repeated:
                continue
            match = _NUMBERED_HEADING.match(line)
            if match:
                if buffer:
                    sections.append(Section(heading, clean(" ".join(buffer)), number))
                    buffer = []
                heading = f"{match.group(1)} {match.group(2).strip()}"
            else:
                buffer.append(line)
        if buffer:
            sections.append(Section(heading, clean(" ".join(buffer)), number))
    return sections


def _strip_page_number(line: str) -> str:
    return re.sub(r"\d+", "#", line)


def _running_lines(pages: list[list[str]]) -> set[str]:
    """Lines (digits ignored) that appear on more than half of the pages, if there are 3+."""
    if len(pages) < 3:
        return set()
    counts = Counter(s for lines in pages for s in {_strip_page_number(ln) for ln in lines})
    return {line for line, n in counts.items() if n > len(pages) / 2}
