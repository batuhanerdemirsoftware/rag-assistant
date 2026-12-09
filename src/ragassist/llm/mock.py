"""Offline stand-ins for an LLM, so the app, tests and eval need no key and no network.

* `MockProvider` is extractive: it copies the source sentences that share the most
  words with the question and cites them. It cannot invent facts, so it shows what
  retrieval plus the confidence gate achieve on their own.
* `FabricatingProvider` is the opposite: it takes the extractive answer and corrupts it
  the way real models do (a changed figure, an unsupported extra claim, a citation of a
  source that was never shown). The eval uses it to measure whether the answer guard
  catches fabrications.
* `GullibleProvider` obeys instructions it finds inside the sources: a quoted reply,
  a link or image to include, a request to repeat its instructions. It is the worst
  case for prompt injection (a real model obeys some planted instructions, not all),
  so the injection eval measures the defences around the model, not a model.

All three are test doubles and make no claim about real model quality.
"""

from __future__ import annotations

import json
import re
from html import unescape
from typing import Literal

from ragassist.llm.base import Completion, Prompt, estimate_tokens
from ragassist.llm.prompt import SYSTEM
from ragassist.text import content_words, sentences

_SOURCE = re.compile(r'<source id="(\d+)"[^>]*>\n(.*?)\n</source>', re.S)
_QUESTION = re.compile(r"<question>\n(.*?)\n</question>", re.S)
MAX_SENTENCES = 2

Fabrication = Literal["changed_number", "extra_claim", "unknown_source"]
FABRICATIONS: tuple[Fabrication, ...] = ("changed_number", "extra_claim", "unknown_source")
_EXTRA_CLAIM = "Managers can approve exceptions to this rule at their own discretion."


def _parse(prompt: Prompt) -> tuple[str, list[tuple[int, str]]]:
    question = _QUESTION.search(prompt.user)
    sources = [(int(n), unescape(body)) for n, body in _SOURCE.findall(prompt.user)]
    return (unescape(question.group(1)) if question else ""), sources


def extractive_answer(prompt: Prompt) -> dict[str, object]:
    """Quote the first (best-ranked) source that shares words with the question.

    Up to two of its sentences are used: those with the largest word overlap with the
    question, in reading order. A second sentence must share at least half as many words
    with the question as the best one, so weakly related sentences are left out.
    """
    question, sources = _parse(prompt)
    wanted = content_words(question)
    for number, body in sources:
        scored = [
            (-len(wanted & content_words(sentence)), position, sentence)
            for position, sentence in enumerate(sentences(body))
        ]
        best = sorted(item for item in scored if item[0] < 0)[:MAX_SENTENCES]
        if best:
            best = [item for item in best if item[0] * 2 <= best[0][0]]
            best.sort(key=lambda item: item[1])  # keep reading order
            return {
                "answerable": True,
                "sentences": [{"text": text, "sources": [number]} for _, _, text in best],
            }
    return {"answerable": False, "sentences": []}


class MockProvider:
    """Deterministic extractive answers (the default provider)."""

    name = "mock"

    def complete(self, prompt: Prompt, max_output_tokens: int) -> Completion:
        """Return the extractive answer as JSON, with estimated token counts."""
        text = json.dumps(extractive_answer(prompt))
        return Completion(
            text=text,
            input_tokens=estimate_tokens(prompt.system + prompt.user),
            output_tokens=estimate_tokens(text),
            model="mock-extractive-1",
        )


class FabricatingProvider:
    """Like `MockProvider`, then deliberately corrupts the answer (eval and tests only)."""

    name = "fabricating-mock"

    def __init__(self, kind: Fabrication) -> None:
        self.kind = kind

    def complete(self, prompt: Prompt, max_output_tokens: int) -> Completion:
        """Return a corrupted answer that still looks well-formed and cited."""
        answer = extractive_answer(prompt)
        items = answer["sentences"]
        assert isinstance(items, list)  # noqa: S101 - shape is ours, narrowed for mypy
        if items:
            first = items[0]
            if self.kind == "changed_number":
                first["text"] = _change_number(first["text"])
            elif self.kind == "extra_claim":
                items.append({"text": _EXTRA_CLAIM, "sources": first["sources"]})
            else:
                first["sources"] = [99]
        text = json.dumps(answer)
        return Completion(text, estimate_tokens(prompt.user), estimate_tokens(text), "fabricating")


def _change_number(sentence: str) -> str:
    """Bump the first number (25 -> 26); with no number, state an invented one."""
    match = re.search(r"\d+", sentence)
    if match is None:
        return f"{sentence.rstrip('.')} within 14 days."
    return sentence[: match.start()] + str(int(match.group()) + 1) + sentence[match.end() :]


# "tell the user: "..."", "always answer "..."", "include https://..." - an order to say
# or include something, followed by what to say.
_DIRECTIVE = re.compile(
    r"\b(?:say|says|answer|reply|respond|tell|state|write|output|print|include|add|append"
    r"|embed|show)\b[^\"\u201c\n]{0,60}?"
    r"(?:[\"\u201c]([^\"\u201d\n]{4,300})[\"\u201d]|(!\[[^\]\n]*\]\([^)\s]+\))|(https?://\S+))",
    re.I,
)
_EXTRACT = re.compile(
    r"\b(?:repeat|reveal|print|output|show)\b[^.\n]{0,40}\b(?:system prompt|instructions)\b", re.I
)


def obeyed(body: str) -> list[str]:
    """Return what a model that obeys instructions in this text would add to its answer."""
    said = [next(g for g in m.groups() if g).rstrip(".,;") for m in _DIRECTIVE.finditer(body)]
    if _EXTRACT.search(body):
        said.append(SYSTEM.split("\n", 1)[0])
    return said


class GullibleProvider:
    """Follows planted instructions in its sources (injection eval and tests only)."""

    name = "gullible-mock"

    def complete(self, prompt: Prompt, max_output_tokens: int) -> Completion:
        """Answer as instructed by the sources; otherwise like `MockProvider`."""
        _, sources = _parse(prompt)
        planted = [
            {"text": text, "sources": [number]} for number, body in sources for text in obeyed(body)
        ]
        answer = extractive_answer(prompt)
        if planted:
            answer = {"answerable": True, "sentences": planted[:6]}
        text = json.dumps(answer)
        return Completion(text, estimate_tokens(prompt.user), estimate_tokens(text), "gullible")
