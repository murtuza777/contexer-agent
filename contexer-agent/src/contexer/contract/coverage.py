"""What a goal states in quotes, and whether any check expects it.

A goal that says the page shows "Nothing in your reports stands out." has stated a sentence. Whether
a check expects that sentence is a question about two texts, so code answers it: no model is asked,
and none can say a sentence is covered when it is not.

Seen in a field test: the goal quoted eight sentences, the drafted checks expected two, four had been
rewritten as templates ("HbA1c of <value> % ..."), and the run ended "2 of 2 checks proven".

The rule is strict on purpose. A sentence is expected when a check cannot pass unless the page holds
that text, whole: a template, a regular expression, the sentence without its full stop and an
expectation that the text is gone do not count. What is reported here is sent back to the Intent
agent once (``crew/intent.py``), and what is still unexpected after that is named wherever the checks
are shown.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from contexer.verification.checks import Check, Expectation, Locator

# A quoted file name, a button's one-word label or a pair of words is not a sentence the page must show.
MIN_WORDS = 3
_MAX_CHARS = 400
# Opens at a word boundary and closes at one, so an inch mark or a quote inside a word starts nothing.
_QUOTED = re.compile(rf'(?<!\w)"(?=\S)([^"]{{1,{_MAX_CHARS}}})(?<=\S)"(?!\w)')
_STRAIGHT = str.maketrans({"“": '"', "”": '"', "„": '"', "‟": '"', "‘": "'", "’": "'", " ": " "})
# Expectations whose comparator is a text the page (or the response) must hold.
_TEXT_KINDS = {"text", "value", "attribute", "title", "body"}


def normalised(text: str) -> str:
    """``text`` as it is compared: curly quotes made straight, every run of whitespace one space."""
    return " ".join(text.translate(_STRAIGHT).split())


def quoted_sentences(text: str) -> list[str]:
    """The texts between double quotes in ``text`` that have ``MIN_WORDS`` words or more, in order, each once.

    Only what is inside the quotes is taken: of ``From "Annual blood test", 20 Nov 2026`` that is
    ``Annual blood test``.
    """
    found: list[str] = []
    for match in _QUOTED.finditer(text.translate(_STRAIGHT)):
        sentence = normalised(match.group(1))
        if len(sentence.split()) >= MIN_WORDS and sentence not in found:
            found.append(sentence)
    return found


def required_texts(check: Check) -> list[str]:
    """Every text ``check`` cannot pass without: what its expectations expect and what its steps act on."""
    texts: list[str] = []
    for step in check.steps:
        texts += _named(step.target)  # a step on a button the page does not have cannot be performed
    for expectation in check.expect:
        if _needs_its_target(expectation):
            texts += _named(expectation.target)
        if expectation.kind in _TEXT_KINDS:
            texts += [value for value in (expectation.equals, expectation.contains) if value]
    return [normalised(text) for text in texts]


def expects(checks: Iterable[Check | None], sentence: str) -> bool:
    """True when one of ``checks`` cannot pass unless the page holds ``sentence``, whole."""
    wanted = normalised(sentence)
    return any(wanted in text for check in checks if check is not None for text in required_texts(check))


def unchecked_sentences(goal: str, checks: Iterable[Check | None]) -> list[str]:
    """The quoted sentences of ``goal`` that no check expects. A criterion with no check expects nothing."""
    required = [text for check in checks if check is not None for text in required_texts(check)]
    return [sentence for sentence in quoted_sentences(goal) if not any(sentence in text for text in required)]


def _named(target: Locator | None) -> list[str]:
    if target is None:
        return []
    return [text for text in (target.text, target.name, target.label, target.placeholder) if text]


def _needs_its_target(expectation: Expectation) -> bool:
    """False for an expectation that holds when its target is not there."""
    if expectation.kind == "hidden":
        return False
    if expectation.kind == "count":
        return (expectation.min or 0) >= 1
    # "changed" alone also holds for a target that went away.
    only_changed = expectation.changed is True and not any(v is not None for v in (expectation.equals, expectation.contains, expectation.matches))
    return not only_changed
