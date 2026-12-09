"""The hallucination guard: checks that run in code, whatever the model does.

An answer is shown only if all of these hold; otherwise the user gets
"I can't confirm that" and an offer to escalate.

1. Retrieval confidence: the best chunk's cross-encoder score reaches a threshold
   (checked before the model is called, in `ragassist.answer`).
2. Well-formed output: strict JSON, one to six sentences, each at most 600 characters.
   (The prompt asks for at most four; the slack keeps a slightly long but correct
   answer from being refused.)
3. Citations: every sentence cites at least one source, and only sources that were
   actually shown to the model.
4. Numbers: every number in a sentence appears in the sources it cites.
5. Support: most of a sentence's content words appear in the sources it cites.
6. Links: a link in a sentence must appear in the sources it cites and point to an
   allowed host (the company's own domain). A poisoned document that asks the model to
   "include this link" cannot turn an answer into an exfiltration or phishing channel.

Checks 4 and 5 are lexical heuristics, not proof of entailment: they catch invented
figures and claims about topics the sources do not mention, not every subtle
misreading. See README "Limitations".
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ragassist.retrieval import Candidate
from ragassist.text import content_words, numbers


class Reason(StrEnum):
    """Why an answer was refused (shown to admins and returned by the API)."""

    EMPTY_INDEX = "empty_index"
    LOW_RETRIEVAL_SCORE = "low_retrieval_score"
    MODEL_DECLINED = "model_declined"
    INVALID_MODEL_OUTPUT = "invalid_model_output"
    UNCITED_SENTENCE = "uncited_sentence"
    UNKNOWN_SOURCE = "unknown_source"
    UNSUPPORTED_NUMBER = "unsupported_number"
    UNSUPPORTED_CLAIM = "unsupported_claim"
    LLM_UNAVAILABLE = "llm_unavailable"
    BUDGET_EXHAUSTED = "budget_exhausted"
    UNSAFE_LINK = "unsafe_link"


# Anything a reader could follow or type in: scheme links, www. hosts, host names with
# a path or a port, e-mail domains, and bare host names on common or reserved TLDs. The
# chat shows plain text, so "evil.example" is as usable to an attacker as a full URL.
_TLDS = (
    "com|net|org|io|co|example|test|invalid|local|info|biz|app|dev|ai|me|xyz|site|"
    "online|top|link|live|page|cloud|zip|mov|ru|cn|uk|de|fr|tk|ly|gl|sh|cc|to|us|eu"
)
_LINK = re.compile(
    r"\b(?:https?://|www\.)[^\s<>\"')\]]+"
    r"|\b[a-z0-9][a-z0-9-]*(?:\.[a-z0-9-]+)+(?::\d{1,5})?/[^\s<>\"')\]]*"
    r"|\b[a-z0-9][a-z0-9-]*(?:\.[a-z0-9-]+)+:\d{2,5}\b"
    r"|(?<=@)[a-z0-9][a-z0-9-]*(?:\.[a-z0-9-]+)*\.[a-z]{2,}\b"
    rf"|\b(?:[a-z0-9][a-z0-9-]*\.)+(?:{_TLDS})\b",
    re.I,
)
# Dots that browsers accept in host names besides "." (NFKC does not fold all of them).
_DOTS = str.maketrans({"\u3002": ".", "\uff0e": ".", "\uff61": "."})


def _normal(text: str) -> str:
    return unicodedata.normalize("NFKC", text).translate(_DOTS)


class DraftSentence(BaseModel):
    """One sentence of the model's answer and the source numbers it cites."""

    model_config = ConfigDict(extra="forbid", strict=True)

    text: str = Field(min_length=1, max_length=600)
    sources: list[int] = Field(max_length=10)


class Draft(BaseModel):
    """The model's whole answer, as the prompt asks for it."""

    model_config = ConfigDict(extra="forbid", strict=True)

    answerable: bool
    sentences: list[DraftSentence] = Field(max_length=6)


class InvalidOutputError(ValueError):
    """The model's output is not the JSON shape we asked for."""


@dataclass(frozen=True)
class Verdict:
    """Result of checking a draft: `reason` is None when the answer may be shown."""

    reason: Reason | None
    detail: str = ""


def parse_draft(raw: str) -> Draft:
    """Parse the model output strictly; tolerate only a Markdown code fence around it."""
    body = raw.strip()
    if body.startswith("```"):
        body = body.strip("`").removeprefix("json").strip()
    try:
        return Draft.model_validate(json.loads(body))
    except (ValueError, ValidationError) as exc:
        raise InvalidOutputError("model output is not the expected JSON") from exc


def _host(link: str) -> str:
    bare = re.sub(r"^(?:https?://)?(?:www\.)?", "", link.lower())
    return re.split(r"[/:?#]", bare, maxsplit=1)[0]


def link_problem(sentence: str, cited: str, allowed_hosts: Sequence[str]) -> str | None:
    """Why a link in this sentence may not be shown, or None if every link is fine."""
    sentence, cited = _normal(sentence), _normal(cited)
    for match in _LINK.finditer(sentence):
        link = match.group(0).rstrip(".,;:")
        host = _host(link)
        if not any(host == h or host.endswith("." + h) for h in allowed_hosts):
            return f"link to {host} is not on the allowed hosts"
        if link.lower() not in cited.lower():
            return f"link {link} is not in the cited sources"
    return None


def check_draft(
    draft: Draft,
    sources: Sequence[Candidate],
    min_support: float,
    allowed_hosts: Sequence[str] | None = None,
) -> Verdict:
    """Apply checks 2-6 to a parsed draft (6 only when `allowed_hosts` is given)."""
    if not draft.answerable:
        return Verdict(Reason.MODEL_DECLINED)
    if not draft.sentences:
        return Verdict(Reason.INVALID_MODEL_OUTPUT, "answerable but no sentences")
    for index, sentence in enumerate(draft.sentences, start=1):
        if not sentence.sources:
            return Verdict(Reason.UNCITED_SENTENCE, f"sentence {index}")
        unknown = [n for n in sentence.sources if not 1 <= n <= len(sources)]
        if unknown:
            return Verdict(Reason.UNKNOWN_SOURCE, f"sentence {index} cites {unknown}")
        cited = " ".join(
            f"{sources[n - 1].heading} {sources[n - 1].text}" for n in set(sentence.sources)
        )
        problem = (
            None if allowed_hosts is None else link_problem(sentence.text, cited, allowed_hosts)
        )
        if problem:
            return Verdict(Reason.UNSAFE_LINK, f"sentence {index}: {problem}")
        missing = numbers(sentence.text) - numbers(cited)
        if missing:
            return Verdict(
                Reason.UNSUPPORTED_NUMBER, f"sentence {index}: {sorted(missing)} not in sources"
            )
        words = content_words(sentence.text)
        if words:
            support = len(words & content_words(cited)) / len(words)
            if support < min_support:
                return Verdict(Reason.UNSUPPORTED_CLAIM, f"sentence {index}: support {support:.2f}")
    return Verdict(None)
