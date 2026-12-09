"""Text helpers shared by ingestion and the answer guard.

Everything here is deterministic and dependency-free, so the guard's decisions can be
explained and unit-tested without a model.
"""

from __future__ import annotations

import re
import unicodedata

# Characters that render as nothing (or reorder text) and can hide instructions from a
# human reviewer while a model still reads them: zero-width, bidi controls, BOM,
# Unicode tag characters and variation selectors.
_INVISIBLE = re.compile("[­​-‏‪-‮⁠-⁤⁦-⁩﻿︀-️\U000e0000-\U000e007f\U000e0100-\U000e01ef]")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_HTML_COMMENT = re.compile(r"<!--.*?(-->|$)", re.S)
_SPACES = re.compile(r"[ \t ]+")
_BLANK_LINES = re.compile(r"\n{3,}")

# Sentence boundary: ., ! or ? followed by whitespace and an upper-case letter, digit or
# quote; common abbreviations are protected first.
_ABBREVIATIONS = ("e.g.", "i.e.", "etc.", "approx.", "no.", "vs.", "incl.")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[\"'(\[]?[A-Z0-9€$£])")

_WORD = re.compile(r"[a-z0-9]+(?:[.,][0-9]+)*")
_NUMBER = re.compile(r"(?<![\w.])\d+(?:[.,]\d+)*")

STOPWORDS = frozenset(
    """
    a about above after again all also am an and any are as at be been before being below
    between both but by can could did do does doing down during each either else for from
    further get gets got had has have having he her here hers him his how i if in into is it
    its itself just let me may might more most must my no nor not now of off on once only or
    other our ours out over own per same shall she should so some such than that the their
    them then there these they this those through to too under until up upon us very was we
    were what when where which while who whom why will with within would you your yours
    yourself
    """.split()  # noqa: SIM905 - a word list reads better as text
)


def strip_invisible(text: str) -> str:
    """Remove the invisible and formatting characters that `clean` removes."""
    return _INVISIBLE.sub("", text)


def clean(text: str) -> str:
    """Normalise extracted text and remove content a reader cannot see.

    NFKC folds look-alike characters, HTML comments and invisible or control characters
    are removed, and runs of spaces collapse. Line breaks are kept (they carry structure).
    """
    text = unicodedata.normalize("NFKC", text)
    text = _HTML_COMMENT.sub(" ", text)
    text = _INVISIBLE.sub("", text)
    text = _CONTROL.sub(" ", text).replace("\r\n", "\n").replace("\r", "\n")
    text = "\n".join(_SPACES.sub(" ", line).strip() for line in text.split("\n"))
    return _BLANK_LINES.sub("\n\n", text).strip()


def sentences(text: str) -> list[str]:
    """Split prose into sentences (good enough for handbook-style text, not for code)."""
    protected = text
    for abbr in _ABBREVIATIONS:
        protected = protected.replace(abbr, abbr.replace(".", "\x00"))
    parts = _SENTENCE_END.split(" ".join(protected.split()))
    return [p.replace("\x00", ".").strip() for p in parts if p.strip()]


_SUFFIXES = (
    ("ss", "ss"),
    ("ies", "y"),
    ("xes", "x"),
    ("ches", "ch"),
    ("shes", "sh"),
    ("ing", ""),
    ("ed", ""),
    ("es", "e"),
    ("s", ""),
)


def _stem(word: str) -> str:
    """Light suffix stripping: 'receipts'/'receipt', 'days'/'day', 'approved'/'approve'.

    Not a full stemmer: it only needs to make the same word in two grammatical forms
    compare equal, consistently on both sides of a comparison.
    """
    if len(word) <= 3 or not word.isalpha():
        return word
    for suffix, replacement in _SUFFIXES:
        if word.endswith(suffix) and len(word) - len(suffix) + len(replacement) >= 3:
            word = word[: -len(suffix)] + replacement
            if suffix in ("ing", "ed") and word[-1] == word[-2] and word[-1] not in "lsz":
                word = word[:-1]  # submitted -> submit, running -> run
            break
    return word[:-1] if word.endswith("e") and len(word) > 4 else word


def content_words(text: str) -> set[str]:
    """Lower-cased, lightly stemmed words that are not stopwords (numbers included)."""
    return {_stem(w) for w in _WORD.findall(text.lower()) if w not in STOPWORDS}


def numbers(text: str) -> set[str]:
    """Numbers in the text, normalised ('1,500' and '1500' are the same number)."""
    found = set()
    for raw in _NUMBER.findall(text):
        value = raw.replace(",", "")
        if "." in value:
            value = value.rstrip("0").rstrip(".")
        found.add(value)
    return found
