from __future__ import annotations

import itertools

from ragassist.ingest.chunker import MAX_CHARS, TARGET_CHARS, Chunk, chunk_sections
from ragassist.ingest.loaders import Section


def test_short_sections_become_one_chunk_each_and_never_mix() -> None:
    chunks = chunk_sections([Section("A", "One. Two.", 1), Section("B", "Three.", 2)])
    assert chunks == [Chunk(0, "A", 1, "One. Two."), Chunk(1, "B", 2, "Three.")]


def test_long_section_is_packed_with_one_sentence_overlap() -> None:
    text = " ".join(f"Sentence number {i} has some words in it." for i in range(40))
    chunks = chunk_sections([Section("S", text)])
    assert len(chunks) > 2
    assert all(len(c.text) <= TARGET_CHARS + 60 for c in chunks)
    for first, second in itertools.pairwise(chunks):
        last_sentence = first.text.rsplit(". ", 1)[-1]
        assert second.text.startswith(last_sentence.split(".")[0])
    assert [c.ordinal for c in chunks] == list(range(len(chunks)))


def test_overlong_sentence_is_split_at_words() -> None:
    chunks = chunk_sections([Section("S", "word " * 600)])
    assert len(chunks) >= 4
    assert all(len(c.text) <= MAX_CHARS for c in chunks)


def test_embedding_text_has_title_and_heading() -> None:
    assert Chunk(0, "3.1 Leave", 4, "Text.").embedding_text("Handbook") == (
        "Handbook — 3.1 Leave\nText."
    )
    assert Chunk(0, "", None, "Text.").embedding_text("FAQ") == "FAQ\nText."
