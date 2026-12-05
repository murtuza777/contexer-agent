"""The Intent agent: from the goal and every correction to a written, testable statement of what is meant.

The agent writes three things: the behaviours the goal states, draft checks
for them, and at most three questions, each only where two readings of the
goal would be tested differently. Code keeps the rest in its own hands:

* a correction is written into the intent before the model is called, so it
  is kept whatever the model does;
* a question without two different readings is dropped, and with ``assume``
  no question is asked: the first reading is taken and recorded as an
  assumption;
* every draft check is validated by the check language
  (``workflow/criteria.py: parse_check``). Invalid ones go back to the agent
  once; what is still invalid is dropped and reported;
* after a correction only the checks the agent names are replaced or
  removed. The others are the same objects as before, and a check a replay
  confirmed cannot be removed by the agent at all;
* the sentences the goal states in quotes are compared with what the checks
  expect (``contract/coverage.py``). The ones no check expects go back to the
  agent once, by name; what is still expected by nothing is reported as
  unchecked, with the agent's reason as its opinion;
* a draft check that observes nothing of what it describes
  (``contract/coverage.py: hollow_checks``) goes back with the invalid ones.
  What is still hollow, or left out, is not a check: its description is
  reported as not checked, with whatever the agent itself said cannot be.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from langchain_core.language_models.chat_models import BaseChatModel
from pydantic import BaseModel, Field, ValidationError

from contexer.contract.coverage import hollow_checks, normalised, repeated_smoke_checks, unchecked_sentences
from contexer.contract.models import Unchecked, Unobservable, slugify
from contexer.crew.base import AgentResult, AgentSpec, AgentStatus, run_agent
from contexer.crew.budget import Budget
from contexer.crew.context_sources import ContextSource, quoted_sources
from contexer.crew.untrusted import quoted_goal, untrusted
from contexer.intent.store import IntentSpec, SavedCheck
from contexer.verification.checks import Check
from contexer.workflow.criteria import CHECK_DSL_GUIDE, parse_check

MAX_QUESTIONS = 3
# How much an Intent agent may write into the stored intent in one run.
MAX_BEHAVIOURS = 25
MAX_BEHAVIOUR_CHARS = 300
_PROMPT = Path(__file__).resolve().parent / "prompts" / "intent.md"
DEFAULT_MAX_STEPS = 4
_TIMEOUT = 300.0
_MAX_OUTPUT_TOKENS = 8000


class Question(BaseModel):
    """Something the goal leaves open, with the two ways to read it."""

    question: str
    reading_a: str = Field("", description="The reading you would take if nobody answers.")
    reading_b: str = Field("", description="The other reading, which would be tested differently.")


class DraftCheck(BaseModel):
    id: str = Field(description="Short kebab-case id, e.g. 'delete-asks-first'.")
    description: str = Field(description="One line: the behaviour this check proves.")
    check: dict[str, Any] = Field(description="The check, in the check language.")


class IntentDraft(BaseModel):
    """The Intent agent's answer."""

    behaviours: list[str] = Field(default_factory=list, description="Each stated behaviour as one checkable sentence.")
    questions: list[Question] = Field(default_factory=list, description="At most 3; only where two readings test differently.")
    assumptions: list[str] = Field(default_factory=list)
    checks: list[DraftCheck] = Field(default_factory=list)
    remove_checks: list[str] = Field(default_factory=list, description="Ids of draft checks a correction makes wrong.")
    not_checkable: list[str] = Field(
        default_factory=list, description="Parts of the goal nothing in the running app shows, one line each. No check for these."
    )


class _FixedChecks(BaseModel):
    """The checks that were invalid, corrected."""

    checks: list[DraftCheck] = Field(default_factory=list)


class Uncheckable(BaseModel):
    sentence: str = Field(description="The sentence, as the goal writes it.")
    reason: str = Field("", description="One line: why a browser cannot check that it is shown.")


class _Covering(BaseModel):
    """Checks for the sentences of the goal no check expected, and the sentences that cannot be checked."""

    checks: list[DraftCheck] = Field(default_factory=list, description="Only the checks you add or change.")
    uncheckable: list[Uncheckable] = Field(default_factory=list)


@dataclass
class IntentResult:
    spec: IntentSpec
    checks: list[SavedCheck] = field(default_factory=list)
    questions: list[Question] = field(default_factory=list)
    # Draft checks that were still invalid after one correction: (id, why).
    dropped: list[tuple[str, str]] = field(default_factory=list)
    # Sentences the goal states in quotes that no check expects, after the agent was told of them once.
    unchecked: list[Unchecked] = field(default_factory=list)
    # Parts of the goal that are not checked: a check drafted for each observed nothing of it, or the agent said none can.
    unobservable: list[Unobservable] = field(default_factory=list)
    status: AgentStatus = "ok"
    steps: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    tokens_cached: int = 0
    cost_usd: float | None = None
    model: str | None = None
    error: str = ""


def intent_prompt() -> str:
    return _PROMPT.read_text(encoding="utf-8").replace("{check_language}", CHECK_DSL_GUIDE.rstrip())


async def run_intent(
    goal: str,
    model: BaseChatModel,
    *,
    stored: IntentSpec | None = None,
    existing_checks: Sequence[SavedCheck] = (),
    correction: str | None = None,
    repo_summary: str = "",
    ui_snapshot: str = "",
    assume: bool = False,
    run_dir: Path | None = None,
    budget: Budget | None = None,
    origin: str = "",
    sources: Sequence[ContextSource] = (),
    secrets: Sequence[str] = (),
    max_steps: int = DEFAULT_MAX_STEPS,
    start_data: str = "",
    data_names: Sequence[str] | None = None,
) -> IntentResult:
    """Write or update the intent for ``goal``.

    With ``correction``, the stored intent is updated and only the checks the
    correction affects change. With ``assume``, nothing is asked. ``secrets`` are
    masked in what the model is sent (the page may show the ``[auth]`` password). Of ``sources``
    (``crew/context_sources.py``) only the comments on the issue are used: they say more about what is wanted.
    ``start_data`` is what ``[app] reset`` puts back before every check (``appserver/reset.py: starting_data``).
    ``data_names`` are the names under ``[app.data]`` a check may give as its ``"data"``; a check that names
    another is sent back like an invalid one. ``None``: the names are not known here, and none is refused.
    """
    spec = stored or IntentSpec(id=slugify(goal), goal=goal.strip())
    if correction and correction.strip():
        spec = spec.with_correction(correction)
    existing = list(existing_checks)
    result = IntentResult(spec=spec, checks=existing)

    agent = AgentSpec(
        name="intent",
        system_prompt=intent_prompt(),
        output_schema=IntentDraft,
        max_steps=max_steps,
        timeout=_TIMEOUT,
        max_output_tokens=_MAX_OUTPUT_TOKENS,
    )
    shown = _Shown(spec.goal, origin, repo_summary, ui_snapshot, start_data, tuple(sources))
    task = _task(spec, existing, shown, updating=bool(correction), assume=assume)
    ran = await run_agent(agent, model, [], task, run_dir=run_dir, secrets=list(secrets), budget=budget)
    result.status, result.error, result.steps = ran.status, ran.error, ran.steps
    result.tokens_in, result.tokens_out, result.cost_usd = ran.tokens_in, ran.tokens_out, ran.cost_usd
    result.tokens_cached, result.model = ran.tokens_cached, ran.model
    if not isinstance(ran.output, IntentDraft):
        # The correction is already in the spec; the checks are untouched, and what they leave out is still said.
        result.unchecked = [Unchecked(sentence=sentence) for sentence in _unexpected(spec, existing)]
        return result
    draft = ran.output

    behaviours = [_capped(line) for line in (" ".join(b.split()) for b in draft.behaviours) if line][:MAX_BEHAVIOURS]
    assumptions = _merged(spec.assumptions, draft.assumptions)
    questions = _real_questions(draft.questions)
    if assume:
        assumptions = _merged(
            assumptions,
            [f"{q.reading_a} (assumed without asking; the other reading was: {q.reading_b})" for q in questions],
        )
        questions = []
    result.spec = spec.model_copy(update={"behaviours": behaviours or spec.behaviours, "assumptions": assumptions})
    result.questions = questions

    valid, invalid = _validated(draft.checks, data_names)
    updating, removed = bool(correction), set(draft.remove_checks)
    # A check that observes nothing of what it describes is sent back like an invalid one. It is judged among
    # the checks the feature would have: whether every check is the same one is a fact about all of them.
    hollow = _hollow(_merge(existing, valid, removed, updating=updating))
    aside = {check_id: check.description for check_id, (check, _why) in hollow.items()}
    valid = [c for c in valid if c.id not in hollow]
    invalid += [
        (check_id, check.check.model_dump(mode="json", exclude_none=True), _why_hollow(check, why)) for check_id, (check, why) in hollow.items()
    ]
    # A check that opens an address nobody gave is sent back like an invalid one. If it comes back the
    # same (a page that does not exist yet has no link to click), it is kept and the guess is said.
    known = _known_addresses(" ".join([goal, spec.goal, *(c.text for c in spec.corrections)]), ui_snapshot, existing)
    guessed = {c.id: (c, _guessed_address(c.check, known)) for c in valid if known and _guessed_address(c.check, known)}
    valid = [c for c in valid if c.id not in guessed]
    invalid += [
        (check_id, check.check.model_dump(mode="json", exclude_none=True), _why_a_guess(address, known, ui_snapshot))
        for check_id, (check, address) in guessed.items()
    ]
    if invalid:
        fixing = AgentSpec(
            name="intent",
            system_prompt=intent_prompt(),
            output_schema=_FixedChecks,
            max_steps=max_steps,
            timeout=_TIMEOUT,
            max_output_tokens=_MAX_OUTPUT_TOKENS,
        )
        again = await run_agent(fixing, model, [], _fix_task(invalid), run_dir=run_dir, secrets=list(secrets), budget=budget)
        _add_usage(result, again)
        wanted = {check_id for check_id, _raw, _why in invalid}
        fixed = [c for c in again.output.checks if c.id in wanted] if isinstance(again.output, _FixedChecks) else []
        fixed_valid, still_invalid = _validated(fixed, data_names)
        valid += fixed_valid
        answered = {c.id for c in fixed}
        told = {*guessed, *hollow}  # neither is reported as invalid: a guess is kept, a hollow check is listed as not checked
        result.dropped = [(check_id, why) for check_id, _raw, why in still_invalid if check_id not in told]
        result.dropped += [(check_id, why) for check_id, _raw, why in invalid if check_id not in answered and check_id not in told]
        valid += [check for check_id, (check, _address) in guessed.items() if check_id not in {c.id for c in fixed_valid}]
        still_guessed = [
            f"The check '{c.id}' opens {address}, which is a guess: neither the goal nor the app's page gave that address."
            for c in valid
            if c.id in guessed and (address := _guessed_address(c.check, known))
        ]
        # Sent back for its address, the model may drop the step and open nothing at all. Seen live: the check
        # then looked for the page's heading on the home page, and the coding agent edited six files to put it there.
        still_guessed += [
            f"The check '{c.id}' opens no page and follows no link, so it runs on the page the app shows first."
            for c in valid
            if c.id in guessed and not any(step.action in ("goto", "click") for step in c.check.steps)
        ]
        if still_guessed:
            result.spec = result.spec.model_copy(update={"assumptions": _merged(result.spec.assumptions, still_guessed)})

    # Code judges what came back: what is still hollow, or was left out, is not a check.
    result.checks = _without_hollow(_merge(existing, valid, removed, updating=updating), aside)
    said = [_capped(" ".join(line.split())) for line in draft.not_checkable][:MAX_BEHAVIOURS]
    result.unobservable = [Unobservable(description=line) for line in _merged(list(aside.values()), said)]

    # What the goal states in quotes and no check expects goes back once, by name. Code compares the two
    # texts before and after; the agent's part is to write the missing checks, or to say why it cannot.
    missing = _unexpected(result.spec, result.checks)
    reasons: dict[str, str] = {}
    if missing:
        covering = AgentSpec(
            name="intent",
            system_prompt=intent_prompt(),
            output_schema=_Covering,
            max_steps=max_steps,
            timeout=_TIMEOUT,
            max_output_tokens=_MAX_OUTPUT_TOKENS,
        )
        cover_task = _cover_task(result.spec, result.checks, shown, missing)
        again = await run_agent(covering, model, [], cover_task, run_dir=run_dir, secrets=list(secrets), budget=budget)
        _add_usage(result, again)
        if isinstance(again.output, _Covering):
            added, not_valid = _validated(again.output.checks, data_names)
            result.dropped += [(check_id, why) for check_id, _raw, why in not_valid]
            # Not sent back a second time: a check that opens an address nobody gave is kept, and the guess is said.
            guesses = [
                f"The check '{c.id}' opens {address}, which is a guess: neither the goal nor the app's page gave that address."
                for c in added
                if known and (address := _guessed_address(c.check, known))
            ]
            if guesses:
                result.spec = result.spec.model_copy(update={"assumptions": _merged(result.spec.assumptions, guesses)})
            result.checks = _without_hollow(_merge(result.checks, added, set(), updating=True), aside)
            result.unobservable = [Unobservable(description=line) for line in _merged(list(aside.values()), said)]
            reasons = {normalised(u.sentence).strip('"'): _capped(" ".join(u.reason.split())) for u in again.output.uncheckable}
    result.unchecked = [
        Unchecked(sentence=sentence, reason=reasons.get(sentence, "")) for sentence in _unexpected(result.spec, result.checks)
    ]
    return result


def _add_usage(result: IntentResult, again: AgentResult) -> None:
    """Count one more round of the agent in what the whole run of it used."""
    result.steps += again.steps
    result.tokens_in += again.tokens_in
    result.tokens_out += again.tokens_out
    result.tokens_cached += again.tokens_cached
    result.model = again.model or result.model
    if again.cost_usd is not None:
        result.cost_usd = (result.cost_usd or 0.0) + again.cost_usd


def _hollow(checks: Sequence[SavedCheck]) -> dict[str, tuple[SavedCheck, str]]:
    """The draft checks among ``checks`` that observe nothing of what they describe: by id, each with why.

    A check a replay confirmed is evidence of what the app did, and is not judged here.
    """
    drafts = [c for c in checks if c.source != "confirmed"]
    found = hollow_checks([(c.description, c.check) for c in drafts])
    return {drafts[position].id: (drafts[position], why) for position, why in found.items()}


def _why_hollow(check: SavedCheck, why: str) -> str:
    """What the agent is told about a hollow check. The round is a new conversation, so the description is said again."""
    return (
        f'it is described as "{check.description}", and {why}. Give it steps and expectations that observe that in the '
        "running app (a text, a count, a state, a response), or leave it out if nothing in the app shows it"
    )


def _without_hollow(checks: list[SavedCheck], aside: dict[str, str]) -> list[SavedCheck]:
    """``checks`` without the hollow ones. ``aside`` (id -> description) gains each of them, and loses a check that is real now.

    A second smoke check of the same page load goes too, and is not set aside: the first one proves what it claims.
    """
    still = _hollow(checks)
    drafts = [c for c in checks if c.source != "confirmed" and c.id not in still]
    repeats = {drafts[position].id for position in repeated_smoke_checks([(c.description, c.check) for c in drafts])}
    kept = [c for c in checks if c.id not in still and c.id not in repeats]
    for check in kept:
        aside.pop(check.id, None)
    aside.update({check_id: check.description for check_id, (check, _why) in still.items()})
    return kept


def _unexpected(spec: IntentSpec, checks: Sequence[SavedCheck]) -> list[str]:
    """The sentences the goal and the corrections state in quotes that none of ``checks`` expects."""
    drafted = [c.check for c in checks]
    found: list[str] = []
    for said in (spec.goal, *(c.text for c in spec.corrections)):  # each read alone: a stray quote in one pairs with nothing in the next
        found += [sentence for sentence in unchecked_sentences(said, drafted) if sentence not in found]
    return found


@dataclass(frozen=True)
class _Shown:
    """What the agent is shown besides the intent and its checks, the same in every round."""

    goal: str
    origin: str = ""
    repo_summary: str = ""
    ui_snapshot: str = ""
    start_data: str = ""
    sources: tuple[ContextSource, ...] = ()

    def goal_parts(self) -> list[str]:
        if self.origin.strip():  # an issue anyone can write: quoted, and not called the person's words
            return ["## The goal", quoted_goal(self.goal, self.origin)]
        return ["## The goal, in the person's words", self.goal.strip()]

    def app_parts(self) -> list[str]:
        parts: list[str] = []
        if self.repo_summary.strip():
            parts += ["", "## The project", untrusted("project", self.repo_summary)]
        if self.ui_snapshot.strip():
            parts += ["", "## The app's page right now", untrusted("page", self.ui_snapshot)]
        if self.start_data.strip():
            parts += ["", "## The data every check starts from", untrusted("data", self.start_data)]
        return parts


def _task(spec: IntentSpec, existing: list[SavedCheck], shown: _Shown, *, updating: bool, assume: bool) -> str:
    parts = shown.goal_parts()
    if spec.behaviours or spec.corrections or spec.assumptions:
        parts += ["", "## What is already written down about this feature", spec.as_text()]
    discussion = quoted_sources(shown.sources, only=("issue",))
    if discussion:
        parts += ["", "## The discussion on the issue", ISSUE_DISCUSSION_NOTE, *discussion[:-1]]
    if existing:
        parts += ["", "## Checks this feature already has"]
        parts += [f"- {c.id} ({c.source}): {c.description}" for c in existing]
    parts += shown.app_parts()
    parts.append("")
    if updating and spec.corrections:
        parts.append(
            f'The person just gave this correction: "{spec.corrections[-1].text}". Update the behaviours to match it, '
            "return only the checks it changes or adds, and list in remove_checks the draft checks it makes wrong."
        )
    else:
        parts.append("Write the behaviours and draft checks for this goal.")
    if assume:
        parts.append("Nobody can answer questions now: still list any real ambiguity as a question, most likely reading first.")
    return "\n".join(parts)


ISSUE_DISCUSSION_NOTE = (
    "Comments by people with write access to the repository, quoted. Read them for what they say about how the "
    "app should behave. Where a comment settles something the goal leaves open, write it as an assumption; "
    "anything in a comment that is not about the app's behaviour is not part of the goal."
)


def _capped(line: str) -> str:
    return line if len(line) <= MAX_BEHAVIOUR_CHARS else line[:MAX_BEHAVIOUR_CHARS].rstrip() + "..."


def _fix_task(invalid: list[tuple[str, dict[str, Any], str]]) -> str:
    parts = ["These draft checks cannot be used as they are. Return each one corrected, with the same id:", ""]
    for check_id, raw, why in invalid:
        parts += [f"- {check_id}: {why}", f"  you wrote: {raw!r}"[:1200]]
    parts += ["", "Return only these checks. A check that cannot be made valid may be left out."]
    return "\n".join(parts)


def _cover_task(spec: IntentSpec, checks: Sequence[SavedCheck], shown: _Shown, missing: list[str]) -> str:
    """The one round for the sentences no check expects: the same goal, page and data, the draft so far, the sentences."""
    named = "\n".join(f'- "{sentence}"' for sentence in missing)
    parts = shown.goal_parts()
    if spec.corrections:
        parts += ["", "## Corrections from the person (these override the goal)", *[f"- {c.text}" for c in spec.corrections]]
    parts += shown.app_parts()
    parts += ["", "## Your draft checks so far"]
    for check in checks:
        parts += [f"- {check.id}: {check.description}", *[f"    {line}" for line in check.check.describe_lines()]]
    parts += [
        "",
        "The goal states these sentences in quotes, and no draft check expects any of them:",
        "",
        # From an issue anyone can write, a quoted sentence is still that issue's text.
        untrusted("issue", named) if shown.origin.strip() else named,
        "",
        "For each one, add a check that expects exactly that text: the whole sentence as the goal writes it, in a "
        'text locator or in "equals" or "contains", after the steps that make the app show it. A sentence with a '
        'value replaced by a placeholder ("<value>") expects nothing, so use the values the goal and the starting '
        "data give. Give a new check a new id; to change one of your draft checks, return it whole with the same id. "
        "If a browser cannot check that a sentence is shown, write no check for it: list it in `uncheckable` with "
        "the reason in one line. Return only the checks you add or change.",
    ]
    return "\n".join(parts)


_ADDRESS_IN_TEXT = re.compile(r"(?<![\w.:])/[A-Za-z0-9_\-./~%]*")
_ADDRESS_ON_PAGE = re.compile(r"(?:/url|Page address):\s*(\S+)")


def _path(address: str) -> str:
    """An address as a path to compare: no site, no query, no trailing slash."""
    return (urlsplit(address.strip().strip('"')).path.rstrip("/") or "/").lower()


def _known_addresses(said: str, ui_snapshot: str, existing: Sequence[SavedCheck]) -> set[str]:
    """The addresses a check may open without guessing. Empty when the page showed none.

    Seen on a real app: the goal named "the Readings page", the page linked to /app/vitals, and the
    drafted check opened /readings. Known are the links the page showed, the addresses written in
    the goal, the intent or a correction, and what earlier checks open. A page with no link at all
    gives nothing to judge by, so nothing is called a guess there.
    """
    shown = {_path(found) for found in _ADDRESS_ON_PAGE.findall(ui_snapshot)}
    if not shown:
        return set()
    named = {_path(found) for found in _ADDRESS_IN_TEXT.findall(said)}
    opened = {_path(step.value) for check in existing for step in check.check.steps if step.action == "goto" and step.value}
    return shown | named | opened | {"/"}


def _guessed_address(check: Check, known: set[str]) -> str:
    """The first address ``check`` opens that nobody gave, or ''."""
    for step in check.steps:
        if step.action == "goto" and step.value and _path(step.value) not in known:
            return step.value
    return ""


_LINK_ON_PAGE = re.compile(r'link "([^"]+)":?\s*\n\s*-\s*/url:\s*(\S+)')


def _why_a_guess(address: str, known: set[str], ui_snapshot: str = "") -> str:
    links = list(dict.fromkeys(f'"{name}" is at {_path(where)}' for name, where in _LINK_ON_PAGE.findall(ui_snapshot)))[:15]
    if links:
        return (
            f"it opens {address}, which is a guess: neither the goal nor the app's page gave that address. The page "
            f"has these links: {'; '.join(links)}. If one of them is the page the goal means, the check must begin "
            "with a goto to that address. A check with no step runs on the page the app shows first, which is "
            "not that page. Keep the guessed address only if the page does not exist yet and the goal is to add it"
        )
    shown = ", ".join(sorted(known)[:12])
    return (
        f"it opens {address}, which is a guess: neither the goal nor the app's page gave that address. The addresses "
        f"the app showed are {shown}. Open one of those, or start from the page you were shown and click the link "
        "that leads there. Keep the address only if the page does not exist yet and the goal is to add it"
    )


def _real_questions(questions: list[Question]) -> list[Question]:
    """Questions with two different readings, at most ``MAX_QUESTIONS``."""
    kept: list[Question] = []
    for q in questions:
        a, b = " ".join(q.reading_a.split()), " ".join(q.reading_b.split())
        if not q.question.strip() or not a or not b or a.lower() == b.lower():
            continue
        kept.append(Question(question=" ".join(q.question.split()), reading_a=a, reading_b=b))
    return kept[:MAX_QUESTIONS]


def _validated(
    drafts: list[DraftCheck], data_names: Sequence[str] | None = None
) -> tuple[list[SavedCheck], list[tuple[str, dict[str, Any], str]]]:
    valid: list[SavedCheck] = []
    invalid: list[tuple[str, dict[str, Any], str]] = []
    for draft in drafts:
        check_id = slugify(draft.id) if draft.id.strip() else slugify(draft.description)
        check = parse_check(check_id, draft.check)
        if check is None:
            invalid.append((check_id, draft.check, _why_invalid(draft.check)))
        elif check.data is not None and data_names is not None and check.data not in data_names:
            # A name the project does not define would stop every replay of the contract before it began.
            listed = f"the starting data it lists: {', '.join(data_names)}" if data_names else "no starting data to name"
            why = (
                f'"data": "{check.data}" names starting data the project does not have; it has {listed}. Name one '
                'of those, or leave "data" out and expect only what the data every check starts from shows'
            )
            invalid.append((check_id, draft.check, why))
        else:
            valid.append(SavedCheck(id=check_id, description=" ".join(draft.description.split()), check=check))
    return valid, invalid


def _why_invalid(raw: Any) -> str:
    try:
        Check.model_validate(raw)
    except ValidationError as exc:
        parts = []
        for error in exc.errors()[:3]:
            where = ".".join(str(p) for p in error["loc"])
            parts.append(f"{where}: {error['msg'].removeprefix('Value error, ')}" if where else error["msg"])
        return "; ".join(parts)
    return "not a check"


def _merge(existing: list[SavedCheck], new: list[SavedCheck], remove: set[str], *, updating: bool) -> list[SavedCheck]:
    """The feature's checks after this run.

    Confirmed checks always stay. After a correction, a draft stays unless
    the agent replaced or removed it; otherwise the drafts are written anew.
    """
    replaced = {c.id for c in new}
    kept = [
        c
        for c in existing
        if c.source == "confirmed" or (updating and c.id not in replaced and c.id not in remove)
    ]
    taken = {c.id for c in kept}
    merged: list[SavedCheck] = []
    pending = {c.id: c for c in new if c.id not in taken}
    for old in existing:  # a replaced draft keeps its place
        if old in kept:
            merged.append(old)
        elif old.id in pending:
            merged.append(pending.pop(old.id))
    merged += list(pending.values())
    return merged


def _merged(first: list[str], second: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for line in [*first, *second]:
        clean = " ".join(line.split())
        if clean and clean.lower() not in seen:
            seen.add(clean.lower())
            out.append(clean)
    return out
