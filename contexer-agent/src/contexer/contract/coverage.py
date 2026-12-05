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

The other question code answers here is whether a check observes anything of what its description
claims (``hollow_checks``). A check that does not is not offered as a check.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence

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


# What a description must name for a check that expects only ``no_errors`` to be a check of that description.
_SAYS_NO_ERRORS = re.compile(
    r"\b(?:errors?|exceptions?|crash(?:es|ed|ing)?|throws?|thrown|loads?|loaded|loading|renders?|rendered|rendering)\b", re.IGNORECASE
)
ONLY_NO_ERRORS = "it expects only no_errors, which shows that the page raised no error and nothing of what its description says"
SAME_SMOKE_CHECK = (
    "it is the same page load expecting no_errors as an earlier check, under a different description: one page load "
    "is one smoke check, whatever it is called"
)
SAME_PAGE_LOAD = (
    "it is the same page load with the same expectations as every other check, under a different description: one "
    "observation cannot prove several different claims"
)


def only_no_errors(check: Check) -> bool:
    """True when ``check`` expects nothing but ``no_errors``: all it can show is that the app raised no error."""
    return all(expectation.kind == "no_errors" for expectation in check.expect)


def observes_nothing(checks: Iterable[Check | None]) -> bool:
    """True when none of ``checks`` expects more than the absence of errors. True for no checks at all."""
    return all(check is None or only_no_errors(check) for check in checks)


def hollow_checks(described: Sequence[tuple[str, Check | None]]) -> dict[int, str]:
    """The hollow checks of one contract: the position of each in ``described``, and why it is hollow.

    ``described`` is every criterion of the contract as (description, check). A check is hollow when
    nothing in it observes what its description claims, in the senses code can decide with no model:

    1. Every expectation it has is ``no_errors`` (or it has none), whatever its steps are, and its
       description does not say that this is what it checks. ``no_errors`` shows that the page loaded
       and raised no exception and logged no error. A description says so when it names an error, an
       exception, a crash, something thrown, or the page loading or rendering: "The app loads without
       console errors" over such a check is an honest smoke check and is kept. "Credentials are
       rotated" over the same check is hollow.
    2. It is an honest smoke check by rule 1, it only loads a page (no step acts on an element), and
       an earlier check of the contract is the same check under a different description. One page
       load is one smoke check: the first is kept, and calling the others "... without errors" does
       not make them checks. Smoke checks that load different pages are all kept.
    3. Leaving the smoke checks aside, the contract has two or more checks, every one of them is the
       same page load (the same check, with no step that acts on an element), and their descriptions
       differ. One observation cannot prove several different claims, and code cannot say which of
       them it proves, so it counts for none.

    "The same check" is the same steps, expectations, signed in or out, and starting data. Descriptions
    that differ only in case or spacing are one description said twice, not two claims.

    Not hollow: a criterion with no check (one a person judges; it claims no proof), and checks that
    share steps which act on the page. Two behaviours of one flow ("Adding a task shows it", "Clicking
    Add works") are often drafted with the same fill, click and expectation, and that flow observes both.

    Seen in a real run: a goal about git history, rotated credentials and secret scanning came back as
    three checks that each opened "/" and expected ``no_errors``. On a running app, a turn that changed
    nothing would have ended "3 of 3 checks proven".
    """
    found: dict[int, str] = {}
    smoke: list[int] = []
    others: list[int] = []
    for position, (description, check) in enumerate(described):
        if check is None:
            continue
        if not only_no_errors(check):
            others.append(position)
        elif not _SAYS_NO_ERRORS.search(description):
            found[position] = ONLY_NO_ERRORS
        elif _only_loads(check) and any(_same_load_other_words(described[earlier], described[position]) for earlier in smoke):
            found[position] = SAME_SMOKE_CHECK
        else:
            smoke.append(position)
    if len(others) >= 2:
        first = described[others[0]]
        same = all(described[position][1] == first[1] for position in others)
        if same and first[1] is not None and _only_loads(first[1]) and any(_same_load_other_words(first, described[position]) for position in others):
            found.update(dict.fromkeys(others, SAME_PAGE_LOAD))
    return found


def _only_loads(check: Check) -> bool:
    """True when no step of ``check`` acts on an element of the page: it opens a page, waits, or does nothing."""
    return all(step.target is None for step in check.steps)


def _same_load_other_words(a: tuple[str, Check | None], b: tuple[str, Check | None]) -> bool:
    """True when ``a`` and ``b`` are the same check under descriptions that differ in more than case or spacing."""
    return a[1] == b[1] and normalised(a[0]).lower() != normalised(b[0]).lower()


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
