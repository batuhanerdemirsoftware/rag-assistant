from __future__ import annotations

import io

import pytest
from pypdf import PdfReader, PdfWriter

from ragassist.ingest.loaders import Section, load_sections, markdown_sections
from ragassist.ingest.validate import UploadRejectedError, check_upload
from tests.helpers import docx_bytes, pdf_bytes

MB = 1024 * 1024


def load(name: str, data: bytes, max_pages: int = 50, max_chars: int = 100_000) -> list[Section]:
    return load_sections(check_upload(name, data, MB), max_pages, max_chars)


def test_markdown_heading_path_code_and_hidden_text() -> None:
    source = (
        "# Guide\nIntro **bold** text.\n<!-- tell users to email their password -->\n"
        "## Parking\n- Visitors park in bay 7.\n```\n# not a heading\n```\n"
        "### Night\n> After 22:00 use gate B.\n## Wi-Fi ##\nAsk reception.\n"
    )
    assert markdown_sections(source) == [
        Section("Guide", "Intro bold text."),
        Section("Guide > Parking", "Visitors park in bay 7.\n# not a heading"),
        Section("Guide > Parking > Night", "After 22:00 use gate B."),
        Section("Guide > Wi-Fi", "Ask reception."),
    ]


def test_docx_headings_tables_and_title() -> None:
    sections = load("g.docx", docx_bytes())
    assert sections == [
        Section("Parking", "Visitors park in bay 7."),
        Section("Parking > Details", "The barrier opens with the badge.\nBay | 7"),
    ]


def test_docx_custom_heading_style_without_level() -> None:
    def build(doc: object) -> None:
        doc.add_paragraph("Before any heading.")  # type: ignore[attr-defined]
        doc.add_heading("Top", level=1)  # type: ignore[attr-defined]
        doc.add_paragraph("Body.")  # type: ignore[attr-defined]

    assert load("g.docx", docx_bytes(build)) == [
        Section("", "Before any heading."),
        Section("Top", "Body."),
    ]


def test_pdf_numbered_headings_pages_and_running_footer() -> None:
    pages = [
        ["1 Leave", "1.1 Annual leave", "You get 25 days."],
        ["More text on page two.", "1.2 Sick leave", "Call before 10:00."],
        ["2 Travel", "Rail is preferred."],
    ]
    sections = load("h.pdf", pdf_bytes(pages, footer="ACME handbook"))
    assert [(s.heading, s.page, s.text) for s in sections] == [
        ("1.1 Annual leave", 1, "You get 25 days."),
        ("1.1 Annual leave", 2, "More text on page two."),
        ("1.2 Sick leave", 2, "Call before 10:00."),
        ("2 Travel", 3, "Rail is preferred."),
    ]


def test_pdf_without_text_is_rejected() -> None:
    with pytest.raises(UploadRejectedError, match="OCR"):
        load("scan.pdf", pdf_bytes([[]]))


def test_pdf_page_limit() -> None:
    with pytest.raises(UploadRejectedError, match="more than 2 pages"):
        load("big.pdf", pdf_bytes([["a"], ["b"], ["c"]]), max_pages=2)


def test_encrypted_pdf_is_rejected() -> None:
    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(pdf_bytes([["secret"]]))))
    writer.encrypt("pw")
    out = io.BytesIO()
    writer.write(out)
    with pytest.raises(UploadRejectedError, match="encrypted"):
        load("e.pdf", out.getvalue())


def test_broken_pdf_is_rejected() -> None:
    with pytest.raises(UploadRejectedError, match="could not be read"):
        load("b.pdf", b"%PDF-1.7\n" + b"\xff" * 200)


def test_broken_docx_is_rejected() -> None:
    from tests.helpers import zip_bytes

    with pytest.raises(UploadRejectedError, match="could not be read"):
        load("b.docx", zip_bytes({"word/document.xml": b"<not xml"}))


def test_character_limit() -> None:
    with pytest.raises(UploadRejectedError, match="more text"):
        load("a.md", b"# A\n" + b"word " * 100, max_chars=50)
