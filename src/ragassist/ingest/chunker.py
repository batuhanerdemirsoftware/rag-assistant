"""Split sections into overlapping, sentence-aligned chunks for retrieval.

Chunks never cross a section boundary, so every chunk has exactly one heading and page
to cite. The embedded text is prefixed with the document title and heading, which helps
short chunks ("Up to five days may be carried over.") match questions about their topic.
"""

from __future__ import annotations

from dataclasses import dataclass

from ragassist.ingest.loaders import Section
from ragassist.text import sentences

CHUNKER_VERSION = "1"
TARGET_CHARS = 700
MAX_CHARS = 1_000


@dataclass(frozen=True)
class Chunk:
    """A unit of retrieval and citation."""

    ordinal: int
    heading: str
    page: int | None
    text: str

    def embedding_text(self, title: str) -> str:
        """Return what the embedding model sees: title, heading, then the text."""
        head = f"{title} — {self.heading}" if self.heading else title
        return f"{head}\n{self.text}"


def chunk_sections(sections: list[Section]) -> list[Chunk]:
    """Pack sentences into chunks of about `TARGET_CHARS`, repeating one sentence of overlap.

    A single sentence longer than `MAX_CHARS` is cut into pieces at word boundaries.
    """
    chunks: list[Chunk] = []
    for section in sections:
        pieces = [p for s in sentences(section.text) for p in _split_long(s)]
        current: list[str] = []
        for piece in pieces:
            if current and len(" ".join([*current, piece])) > TARGET_CHARS:
                chunks.append(Chunk(len(chunks), section.heading, section.page, " ".join(current)))
                overlap = current[-1]
                current = [overlap] if len(overlap) + len(piece) < MAX_CHARS else []
            current.append(piece)
        if current:
            chunks.append(Chunk(len(chunks), section.heading, section.page, " ".join(current)))
    return chunks


def _split_long(sentence: str) -> list[str]:
    if len(sentence) <= MAX_CHARS:
        return [sentence]
    parts: list[str] = []
    words: list[str] = []
    for word in sentence.split():
        if words and len(" ".join([*words, word])) > TARGET_CHARS:
            parts.append(" ".join(words))
            words = []
        words.append(word[:MAX_CHARS])
    if words:
        parts.append(" ".join(words))
    return parts
