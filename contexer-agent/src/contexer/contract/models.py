"""Acceptance contracts: the approved definition of "done" for one goal.

A contract is a goal plus its acceptance criteria and their executable checks.
Once a person approves it, its content hash is recorded; any later edit makes
the contract *modified*, and a modified contract is never treated as approved.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

from contexer.contract.coverage import expects, hollow_checks, observes_nothing
from contexer.verification.models import AcceptanceCriterion, GoalAnalysis

CONTRACT_VERSION = 1

ContractStatus = Literal["approved", "draft", "modified"]
ContractSource = Literal["llm", "rules", "user"]


class Approval(BaseModel):
    """Who approved a contract, when, and the content hash they approved."""

    by: str
    at: str
    sha256: str


class Unchecked(BaseModel):
    """A sentence the goal states in quotes that no check expects (``contract/coverage.py`` finds them)."""

    sentence: str
    # Why the Intent agent wrote no check for it, in its words. Advice: code decided the sentence is unchecked.
    reason: str = ""

    def line(self) -> str:
        return f'"{self.sentence}"' + (f" (the Intent agent's reason: {self.reason})" if self.reason else "")


class Unobservable(BaseModel):
    """A part of the goal that is not checked, because nothing in the running app shows it.

    It is the description of a check that was drafted and observed nothing of it (``contract/coverage.py:
    hollow_checks``), or what the Intent agent itself said no check can show.
    """

    description: str


class Contract(BaseModel):
    """A goal and the acceptance criteria that define it as done."""

    version: int = CONTRACT_VERSION
    # A file name under .contexer/contracts, and part of a branch name: a plain name, never a path.
    id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
    goal: str
    summary: str = ""
    criteria: list[AcceptanceCriterion] = Field(default_factory=list)
    source: ContractSource = "user"
    created_at: str = Field(default_factory=lambda: utc_now())
    # Where the goal's words came from when a person did not type them to Contexer, e.g. "GitHub issue #7".
    # Such a goal is quoted as data in every prompt (crew/untrusted.py: quoted_goal). Not part of what is approved.
    origin: str = ""
    # What the goal states in quotes and no check expected when the checks were drafted. Shown with the checks
    # before approval and in the run's last line, so "every check proven" is never read as "the whole goal".
    unchecked: list[Unchecked] = Field(default_factory=list)
    # Parts of the goal a check was drafted for that observed nothing of them. They are not criteria: they are
    # shown apart, before approval and in the run's last line, as what Contexer does not claim.
    unobservable: list[Unobservable] = Field(default_factory=list)
    approval: Approval | None = None

    # -- identity -------------------------------------------------------------

    def content_hash(self) -> str:
        """SHA-256 of the canonical goal and criteria; what an approval covers.

        The unchecked sentences are covered too when there are any: a person approved the checks knowing
        what they leave out, and taking a sentence off the list afterwards is a change. A contract with
        none hashes as it did before the list existed, so every earlier approval still verifies. The same
        holds for the parts that are not checked because nothing in the app shows them.
        """
        payload: dict[str, Any] = {
            "goal": self.goal,
            "criteria": [_criterion_payload(c) for c in self.criteria],
        }
        if self.unchecked:
            payload["unchecked"] = [u.sentence for u in self.unchecked]
        if self.unobservable:
            payload["unobservable"] = [u.description for u in self.unobservable]
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    @property
    def status(self) -> ContractStatus:
        if self.approval is None:
            return "draft"
        return "approved" if self.approval.sha256 == self.content_hash() else "modified"

    def approved_by(self, by: str) -> Contract:
        """Return a copy approved by ``by`` at the current content hash."""
        approval = Approval(by=by, at=utc_now(), sha256=self.content_hash())
        return self.model_copy(update={"approval": approval})

    # -- conversion -----------------------------------------------------------

    def to_analysis(self) -> GoalAnalysis:
        return GoalAnalysis(
            goal=self.goal,
            summary=self.summary,
            acceptance_criteria=list(self.criteria),
            generated_by=self.source,
        )

    @classmethod
    def from_analysis(cls, analysis: GoalAnalysis, contract_id: str) -> Contract:
        return cls(
            id=contract_id,
            goal=analysis.goal,
            summary=analysis.summary,
            criteria=list(analysis.acceptance_criteria),
            source=analysis.generated_by,
            unobservable=[Unobservable(description=description) for description in analysis.unobservable],
        )

    def to_file_dict(self) -> dict[str, Any]:
        """JSON-ready dict in the on-disk format (DSL aliases, no nulls inside checks)."""
        data = self.model_dump(mode="json", exclude={"criteria"})
        if not self.unchecked:
            del data["unchecked"]  # a contract with nothing unchecked is the file it always was
        if not self.unobservable:
            del data["unobservable"]
        data["criteria"] = [_criterion_payload(c) for c in self.criteria]
        return data

    def still_unchecked(self) -> list[Unchecked]:
        """The unchecked sentences no check expects now: a check added by hand takes its sentence off."""
        checks = [c.check for c in self.criteria]
        return [u for u in self.unchecked if not expects(checks, u.sentence)]

    def unchecked_lines(self) -> list[str]:
        """One line for each sentence still unchecked, with the Intent agent's reason when it gave one."""
        return [u.line() for u in self.still_unchecked()]

    def hollow_criteria(self) -> list[AcceptanceCriterion]:
        """The criteria whose check observes nothing of what they describe (``contract/coverage.py: hollow_checks``).

        None in a contract Contexer drafts: there they are taken out and listed in ``unobservable`` before
        the contract is shown. One written by hand, or approved by an earlier version, can still hold them.
        """
        found = hollow_checks([(c.description, c.check) for c in self.criteria])
        return [c for position, c in enumerate(self.criteria) if position in found]

    def unobservable_lines(self) -> list[str]:
        """Each part of the goal that is not checked because nothing in the app shows it, by its description."""
        listed = [u.description for u in self.unobservable]
        return [*listed, *[c.description for c in self.hollow_criteria() if c.description not in listed]]

    def nothing_tests_the_goal(self) -> bool:
        """True when parts of the goal are not checked and no check is left but a page load without errors.

        A contract whose only check is a smoke check is a contract (the goal may be that the page loads
        clean). Beside parts that were set aside, a smoke check is no evidence for the goal.
        """
        hollow = {c.id for c in self.hollow_criteria()}
        left = [c.check for c in self.criteria if c.id not in hollow]
        return bool(self.unobservable or hollow) and observes_nothing(left)

    def describe_lines(self) -> list[str]:
        """Human-readable checklist, one criterion per line plus its check."""
        lines: list[str] = []
        for c in self.criteria:
            kind = "check" if c.check else "judged"
            lines.append(f"[{c.id}] {c.description} ({kind})")
            if c.check:
                lines.extend(f"    {line}" for line in c.check.describe_lines())
        return lines


UNCHECKED_HEADING = "Stated in the goal, checked by nothing:"


def unchecked_line(count: int) -> str:
    """What a result says next to "every check proven" when the goal states more than the checks expect."""
    if count == 1:
        return "1 sentence the goal states is checked by nothing."
    return f"{count} sentences the goal states are checked by nothing."


UNOBSERVABLE_HEADING = "Not checked: nothing in the app shows this"


def unobservable_line(count: int) -> str:
    """What a result says next to "every check proven" when parts of the goal were set aside as not observable."""
    if count == 1:
        return "1 part of the goal is not checked: nothing in the app shows it."
    return f"{count} parts of the goal are not checked: nothing in the app shows them."


# What a person can do when no check tests their goal: the "Next:" of every command that refuses it.
INSTEAD_OF_A_RUN = "state the goal as something visible in the app (a page, a message, what a button does), or do this work without Contexer."


def unobservable_parts(parts: Sequence[str]) -> str:
    """Why nothing is run for a goal no check tests: what it is about, and its parts by name."""
    named = "; ".join(f"({number}) {part.strip().rstrip('.')}" for number, part in enumerate(parts, 1))
    return (
        "this goal is about something a browser check cannot observe, so no check is left that tests it. "
        f"Not checked, because nothing in the app shows it: {named}"
    )


def cannot_observe(parts: Sequence[str], then: str = "") -> str:
    """The same as whole sentences, with what to do instead. ``then`` is what the command did not do, in its own words."""
    why = unobservable_parts(parts)
    said = [f"{why[0].upper()}{why[1:]}.", then.strip(), f"{INSTEAD_OF_A_RUN[0].upper()}{INSTEAD_OF_A_RUN[1:]}"]
    return " ".join(part for part in said if part)


def _criterion_payload(criterion: AcceptanceCriterion) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": criterion.id,
        "description": criterion.description,
        "verification_method": criterion.verification_method,
    }
    if criterion.check is not None:
        data["check"] = criterion.check.model_dump(mode="json", by_alias=True, exclude_none=True)
    return data


def utc_now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


_SLUG_STOP_WORDS = {"a", "an", "the", "and", "or", "of", "to", "in", "on", "for", "with", "that", "so", "it"}


def slugify(text: str, max_words: int = 6) -> str:
    """``"Users can complete a task!"`` -> ``"users-can-complete-task"``."""
    words = [w for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in _SLUG_STOP_WORDS]
    return "-".join(words[:max_words]) or "contract"
