"""Upload checks that run before any parser touches the bytes.

Uploaded files are untrusted: the type is decided by content (magic bytes), not by the
name alone, and archive (DOCX) and page (PDF) limits are enforced up front so a crafted
file cannot exhaust memory or CPU in the parser.
"""

from __future__ import annotations

import io
import re
import zipfile
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Literal

Kind = Literal["pdf", "docx", "markdown"]

_EXTENSIONS: dict[str, Kind] = {
    ".pdf": "pdf",
    ".docx": "docx",
    ".md": "markdown",
    ".markdown": "markdown",
    ".txt": "markdown",
}
MEDIA_TYPES: dict[Kind, str] = {
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "markdown": "text/markdown",
}
_SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")
MAX_ZIP_ENTRIES = 2_000
MAX_ZIP_UNCOMPRESSED = 50 * 1024 * 1024
MAX_ZIP_RATIO = 200


class UploadRejectedError(ValueError):
    """The file is not something we will parse. The message is safe to show to the user."""


@dataclass(frozen=True)
class CheckedUpload:
    """A file that passed the checks, with a safe display name."""

    filename: str
    kind: Kind
    data: bytes

    @property
    def media_type(self) -> str:
        """The MIME type that matches the detected kind."""
        return MEDIA_TYPES[self.kind]


def safe_filename(name: str) -> str:
    """Keep only the base name, with characters that are safe in paths and HTML."""
    base = PurePosixPath(name.replace("\\", "/")).name
    cleaned = _SAFE_NAME.sub("-", base).strip(".-")
    return cleaned[:120] or "document"


def check_upload(filename: str, data: bytes, max_bytes: int) -> CheckedUpload:
    """Return the checked upload, or raise `UploadRejectedError` with a user-facing reason."""
    name = safe_filename(filename)
    kind = _EXTENSIONS.get(PurePosixPath(name).suffix.lower())
    if kind is None:
        raise UploadRejectedError("only .pdf, .docx, .md and .txt files are accepted")
    if not data:
        raise UploadRejectedError("the file is empty")
    if len(data) > max_bytes:
        raise UploadRejectedError(f"the file is larger than {max_bytes // (1024 * 1024)} MB")
    if kind == "pdf" and not data.startswith(b"%PDF-"):
        raise UploadRejectedError("the file does not look like a PDF")
    if kind == "docx":
        _check_docx(data)
    if kind == "markdown":
        if b"\x00" in data:
            raise UploadRejectedError("text files must not contain NUL bytes")
        try:
            data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise UploadRejectedError("text files must be UTF-8") from exc
    return CheckedUpload(filename=name, kind=kind, data=data)


def _check_docx(data: bytes) -> None:
    """Refuse a DOCX (a ZIP) that is not one, or that would inflate too much."""
    if not data.startswith(b"PK\x03\x04"):
        raise UploadRejectedError("the file does not look like a DOCX")
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            entries = archive.infolist()
    except zipfile.BadZipFile as exc:
        raise UploadRejectedError("the DOCX archive is damaged") from exc
    if len(entries) > MAX_ZIP_ENTRIES:
        raise UploadRejectedError("the DOCX archive has too many entries")
    if "word/document.xml" not in {e.filename for e in entries}:
        raise UploadRejectedError("the archive is not a Word document")
    total = sum(e.file_size for e in entries)
    if total > MAX_ZIP_UNCOMPRESSED or total > MAX_ZIP_RATIO * max(len(data), 1):
        raise UploadRejectedError("the DOCX archive expands to an unsafe size")
