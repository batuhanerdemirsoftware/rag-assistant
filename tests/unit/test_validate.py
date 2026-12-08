from __future__ import annotations

import pytest

from ragassist.ingest.validate import (
    MAX_ZIP_ENTRIES,
    UploadRejectedError,
    check_upload,
    safe_filename,
)
from tests.helpers import docx_bytes, pdf_bytes, zip_bytes

MB = 1024 * 1024


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("../../etc/passwd.md", "passwd.md"),
        ("C:\\Users\\x\\report final.pdf", "report-final.pdf"),
        ("<script>.md", "script-.md"),
        ("...", "document"),
    ],
)
def test_safe_filename(name: str, expected: str) -> None:
    assert safe_filename(name) == expected


def test_accepts_the_three_formats() -> None:
    assert check_upload("a.md", b"# Hi", MB).kind == "markdown"
    assert check_upload("a.txt", b"Hi", MB).media_type == "text/markdown"
    assert check_upload("a.pdf", pdf_bytes([["Hello"]]), MB).kind == "pdf"
    assert check_upload("a.docx", docx_bytes(), MB).kind == "docx"


@pytest.mark.parametrize(
    ("name", "data", "message"),
    [
        ("a.exe", b"MZ", "only .pdf"),
        ("a.md", b"", "empty"),
        ("a.md", b"x" * (MB + 1), "larger than 1 MB"),
        ("a.pdf", b"<html>not a pdf", "does not look like a PDF"),
        ("a.docx", b"%PDF-1.4", "does not look like a DOCX"),
        ("a.docx", b"PK\x03\x04garbage", "damaged"),
        ("a.md", b"text\x00more", "NUL"),
        ("a.md", "café".encode("latin-1"), "UTF-8"),
    ],
)
def test_rejects_bad_uploads(name: str, data: bytes, message: str) -> None:
    with pytest.raises(UploadRejectedError, match=message):
        check_upload(name, data, MB)


def test_rejects_zip_that_is_not_a_word_document() -> None:
    with pytest.raises(UploadRejectedError, match="not a Word document"):
        check_upload("a.docx", zip_bytes({"hello.txt": b"hi"}), MB)


def test_rejects_zip_bomb() -> None:
    bomb = zip_bytes({"word/document.xml": b"0" * (20 * MB)})
    assert len(bomb) < MB
    with pytest.raises(UploadRejectedError, match="unsafe size"):
        check_upload("a.docx", bomb, MB)


def test_rejects_archive_with_too_many_entries() -> None:
    entries = {f"f{i}": b"" for i in range(MAX_ZIP_ENTRIES + 1)}
    entries["word/document.xml"] = b"<x/>"
    with pytest.raises(UploadRejectedError, match="too many entries"):
        check_upload("a.docx", zip_bytes(entries), 10 * MB)
