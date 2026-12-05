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


# What a description of a bare page load must be about, for that load to be a check of it: an error, or the
# page coming up. An error is named by a word of its own or inside a name such as TypeError.
_AN_ERROR = (
    r"\b(?:\w*(?:errors?|exceptions?)|crash(?:es|ed|ing)?|throw(?:s|n|ing)?|threw|fail(?:s|ed|ing|ures?)?"
    r"|break(?:s|ing)?|brok(?:e|en)|warnings?|uncaught)\b"
)
# The page coming up is something the page does ("the dashboard loads", "loads without errors"), not something
# done to a thing or from a place ("renders the leaked key", "are loaded from the environment").
_COMES_UP = (
    r"\b(?:load(?:s|ed|ing)?|render(?:s|ed|ing)?|open(?:s|ed|ing)?|work(?:s|ed|ing)?)\b"
    r"(?!\s+(?:the|a|an|its|their|his|her|my|our|your|this|that|these|those|all|each|every|some|from|by|into|via|through|out|of)\b)"
)
_ABOUT = re.compile(f"{_AN_ERROR}|{_COMES_UP}", re.IGNORECASE)
# Where one claim of a description ends and the next begins.
_CLAIMS = re.compile(r"[.;!?](?:\s+|$)|,|\band\b|\bbut\b", re.IGNORECASE)
# A piece this short beside a claim is a name in a list ("Home, About and Contact pages load"), not a claim.
_FRAGMENT_WORDS = 3
ONLY_NO_ERRORS = (
    "it only opens a page and expects no_errors, which shows that the page loads and raises no error, and nothing "
    "of what its description says"
)
SAME_PAGE_LOAD = (
    "it is the same page load with the same expectations as every other check, under a different description: one "
    "observation cannot prove several different claims"
)


def only_no_errors(check: Check) -> bool:
    """True when ``check`` expects nothing but ``no_errors``: all it can show is that the app raised no error."""
    return all(expectation.kind == "no_errors" for expectation in check.expect)


def smoke_check(check: Check) -> bool:
    """True when ``check`` is a bare page load that expects only ``no_errors``.

    A check whose steps act on the page (fill, click, press, select, upload and the like) is not one, whatever
    it expects: with ``no_errors`` it observes that the flow can be performed and raises no error. A crash the
    Tester found is such a check (``browser/freeze.py``), and it fails before the fix and passes after.
    """
    return only_no_errors(check) and _only_loads(check)


def observes_nothing(checks: Iterable[Check | None]) -> bool:
    """True when no check of ``checks`` does more than load a page and expect no errors. True for no checks at all."""
    return all(check is None or smoke_check(check) for check in checks)


def about_loading_or_errors(description: str) -> bool:
    """True when ``description`` says what a bare page load expecting ``no_errors`` shows, and claims nothing else.

    It is read claim by claim (split at a full stop, a comma, "and", "but"). One claim at least must be about
    an error (error, exception, crash, throw, fail, break, warning, uncaught, or a name such as TypeError) or
    about the page coming up (load, render, open, work, as what the page does: not followed by an object or
    by "from", "by", "into"). Every other claim must be a fragment of at most three words, as the names in
    "Home, About and Contact pages load" are.

    A word list cannot read a sentence, and where it must err it lets an honest check through:

    * caught: "The API key is rotated and the app loads" (a second claim), "Secrets are loaded from the
      environment" and "Git history no longer renders the leaked key" (not the page coming up), "Credentials
      are rotated, without errors." (the first claim is about something else);
    * not caught: one claim about something else that is worded as working or as free of errors ("Secret
      scanning works", "Credentials are rotated without errors"), which reads the same to code as "The
      dashboard works" and "The page is loaded without errors". Such a check is offered as a smoke check under
      that description, for a person to read before approving.
    """
    claims = [claim.strip() for claim in _CLAIMS.split(description) if claim.strip()]
    about = [bool(_ABOUT.search(claim)) for claim in claims]
    return any(about) and all(said or len(claim.split()) <= _FRAGMENT_WORDS for claim, said in zip(claims, about))


def hollow_checks(described: Sequence[tuple[str, Check | None]]) -> dict[int, str]:
    """The hollow checks of one contract: the position of each in ``described``, and why it is hollow.

    ``described`` is every criterion of the contract as (description, check). A check is hollow when
    nothing in it observes what its description claims, in the senses code can decide with no model.
    Only a bare page load can be hollow: a check with no step that acts on an element or presses a key.

    1. It is a bare page load, every expectation it has is ``no_errors`` (or it has none), and its
       description is not about the page loading or about errors (``about_loading_or_errors`` says what
       that means and what it cannot catch). "The app loads without console errors" over such a check
       is an honest smoke check and is kept. "Credentials are rotated" over the same check is hollow.
    2. Leaving the smoke checks aside, the contract has two or more checks, every one of them is the
       same bare page load (the same steps, expectations, signed in or out, and starting data), and
       their descriptions differ in more than case or spacing. One observation cannot prove several
       different claims, and code cannot say which of them it proves, so it counts for none.

    Never hollow, whatever its description says:

    * a check with a step that acts on the page. With ``no_errors`` alone it still observes that the
      flow can be performed and raises no error: a crash found by ``contexer test`` is such a check;
    * checks that share steps which act on the page. Two behaviours of one flow are often drafted with
      the same fill, click and expectation, and that flow observes both;
    * a second honest smoke check of the same page load. It is a repeat (``repeated_smoke_checks``):
      where checks are drafted it is dropped, and it is not a part of the goal that was left out;
    * a criterion with no check (one a person judges): it claims no proof.

    Seen in a real run: a goal about git history, rotated credentials and secret scanning came back as
    three checks that each opened "/" and expected ``no_errors``. On a running app, a turn that changed
    nothing would have ended "3 of 3 checks proven".
    """
    found: dict[int, str] = {}
    others: list[int] = []
    for position, (description, check) in enumerate(described):
        if check is None:
            continue
        if not smoke_check(check):
            others.append(position)
        elif not about_loading_or_errors(description):
            found[position] = ONLY_NO_ERRORS
    if len(others) >= 2:
        first = described[others[0]]
        same = all(described[position][1] == first[1] for position in others)
        if same and first[1] is not None and _only_loads(first[1]) and any(_same_load_other_words(first, described[position]) for position in others):
            found.update(dict.fromkeys(others, SAME_PAGE_LOAD))
    return found


def repeated_smoke_checks(described: Sequence[tuple[str, Check | None]]) -> list[int]:
    """The positions of the honest smoke checks that load the same page as an earlier one, in other words.

    One page load is one smoke check. "The home page loads without uncaught exceptions" and "No console
    errors are logged on the home page" over the same load are one claim said twice, and the first check
    proves it: the second is dropped where checks are drafted, and is never listed as not checked.
    """
    hollow = hollow_checks(described)
    kept: list[int] = []
    repeats: list[int] = []
    for position, (_description, check) in enumerate(described):
        if check is None or position in hollow or not smoke_check(check):
            continue
        if any(_same_load_other_words(described[earlier], described[position]) for earlier in kept):
            repeats.append(position)
        else:
            kept.append(position)
    return repeats


def _only_loads(check: Check) -> bool:
    """True when no step of ``check`` acts on the page: it opens a page, waits, asks the app over HTTP, or does nothing."""
    return all(step.target is None and step.action != "press" for step in check.steps)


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
