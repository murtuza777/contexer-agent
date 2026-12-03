"""Results of verifying an application against its contracts."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from contexer.contract.models import Contract, ContractStatus
from contexer.observer.models import BrowserObservation
from contexer.verification.models import VerificationResult

GateOutcome = Literal["pass", "fail", "needs_action", "error"]
JudgedPolicy = Literal["advisory", "block"]

EXIT_CODES: dict[GateOutcome, int] = {"pass": 0, "fail": 1, "needs_action": 2, "error": 3}


class ContractOutcome(BaseModel):
    """One contract's verification inside a run."""

    contract: Contract
    verification: VerificationResult | None = None
    error: str | None = None

    @property
    def status(self) -> ContractStatus:
        return self.contract.status


class GateDecision(BaseModel):
    """The verdict a merge gate acts on, with the reasons behind it."""

    outcome: GateOutcome
    reasons: list[str] = Field(default_factory=list)
    verified: int = 0
    refuted: int = 0
    unverified: int = 0
    # Judged or heuristic results that did not count toward the outcome.
    advisory: int = 0
    # Checks of earlier contracts ("contract/check") that already failed before the run and fail now. They did
    # not count toward the outcome, and they are not proven. Only a run has a baseline to know this from.
    stale: list[str] = Field(default_factory=list)
    # Checks of earlier contracts that passed before the run and fail now -> the attempt that broke them.
    regressions: dict[str, int] = Field(default_factory=dict)

    @property
    def exit_code(self) -> int:
        return EXIT_CODES[self.outcome]

    def headline(self) -> str:
        label = {
            "pass": "PASS",
            "fail": "FAIL",
            "needs_action": "NEEDS ACTION",
            "error": "ERROR",
        }[self.outcome]
        counts = f"{self.verified} verified, {self.refuted} refuted, {self.unverified} unverified"
        if self.advisory:
            counts += f", {self.advisory} advisory"
        if self.stale:
            counts += f", {len(self.stale)} already failing before"
        return f"{label}: {counts}"

    @property
    def total(self) -> int:
        """Every check the decision saw: proven, failed, undecided, advisory, and failing before the run."""
        return self.verified + self.refuted + self.unverified + self.advisory + len(self.stale)

    def proven_count(self) -> str:
        """``all 6 checks`` only when every check was proven; otherwise the count out of the total, ``6 of 9 checks``.

        Seen on a real project: a commit said "proved all 6 checks" while 9 were replayed and 3 earlier ones
        were failing before the change. Every sentence that says how much was proven starts from here.
        """
        return f"all {self.verified} checks" if self.verified == self.total else f"{self.verified} of {self.total} checks"

    def not_proven(self, names: int = 5) -> str:
        """What stands beside the proven checks, as one clause with no full stop, or '' when nothing does.

        At most ``names`` of the checks that were failing before are named, each on one line and cut to 80
        characters: an id is whatever a contract calls its check, and this is written into one line of a
        commit message and a heading.
        """
        parts: list[str] = []
        if self.stale:
            one = len(self.stale) == 1
            named = ", ".join(" ".join(label.split())[:80] for label in self.stale[:names])
            more = f" and {len(self.stale) - names} more" if len(self.stale) > names else ""
            parts.append(
                f"{len(self.stale)} earlier check{' was' if one else 's were'} already failing before this change "
                f"and {'is' if one else 'are'} not proven: {named}{more}"
            )
        for count, what in (
            (self.advisory, "judged by a model or a heuristic, not proven"),
            (self.refuted, "seen to fail"),
            (self.unverified, "not decided"),
        ):
            if count:
                parts.append(f"{count} check{' was' if count == 1 else 's were'} {what}")
        return "; ".join(parts)

    def stale_line(self) -> str:
        """One sentence for the checks that were failing before the run, or '' when there are none."""
        if not self.stale:
            return ""
        one = len(self.stale) == 1
        return (
            f"{len(self.stale)} earlier check{' was' if one else 's were'} already failing before this change "
            f"and {'is' if one else 'are'} not proven: {', '.join(self.stale)}."
        )


class AttemptRow(BaseModel):
    """One agent attempt, as shown in the report."""

    n: int
    kind: str
    fresh_session: bool = False
    # The coding model of this attempt; set only for a run that switched models, where the attempts differ in it.
    model: str | None = None
    agent_status: str = ""
    agent_summary: str = ""
    agent_error: str | None = None
    changed_files: list[str] = Field(default_factory=list)
    outcome: str = ""
    verified: int = 0
    refuted: int = 0
    unverified: int = 0
    note: str = ""
    duration_seconds: float = 0.0
    cost_usd: float | None = None


class TriageRow(BaseModel):
    """One decision about what to do after an attempt that did not pass (graph engine)."""

    attempt: int
    move: str
    reason: str = ""
    source: str = "rules"  # "model" or "rules"
    rejected: str = ""  # what a model answered when that answer was not used


class ReviewRow(BaseModel):
    """One note from the review of the diff. ``backed`` means code saw it; otherwise it is a model's advice."""

    file: str = ""
    line: int = 0
    severity: str = "low"
    category: str = "other"
    explanation: str = ""
    source: str = "reviewer"
    backed: bool = False
    # Who stands behind it, in words (crew/reviewer.py: found_by). '' in a run.json older than this field.
    found_by: str = ""


class CommandRow(BaseModel):
    """One of the project's own commands as the review ran it: how it ended, its seconds and its time limit."""

    command: str
    status: str  # passed, failed, timed_out or not_run
    exit_code: int | None = None
    seconds: float = 0.0
    limit: float | None = None
    # For a command that was not run: why.
    output_tail: str = ""


class AgentRow(BaseModel):
    """What one of Contexer's own agents used in the run."""

    agent: str
    steps: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: float | None = None


class AgentRunSummary(BaseModel):
    """How a coding agent was driven to the state that was verified."""

    agent: str
    terminal: str
    reason: str = ""
    best_attempt: int | None = None
    attempts: list[AttemptRow] = Field(default_factory=list)
    cost_usd: float = 0.0
    diff: str = ""
    engine: str = "classic"
    triage: list[TriageRow] = Field(default_factory=list)
    agents: list[AgentRow] = Field(default_factory=list)
    intent_id: str = ""
    corrections: list[str] = Field(default_factory=list)
    review: list[ReviewRow] = Field(default_factory=list)
    commands: list[CommandRow] = Field(default_factory=list)
    # What a run that succeeded does not know; the same sentences end `reason`.
    caveats: list[str] = Field(default_factory=list)
    # Whether the earlier contracts were replayed before the first turn. None: there were none to replay.
    baseline_ran: bool | None = None


class RunResult(BaseModel):
    """Everything a verification run produced; serialised as ``result.json``."""

    run_id: str
    project_dir: str
    app_url: str = ""
    started_at: str
    duration_seconds: float = 0.0
    # Gate mode requires approved contracts; ad-hoc mode (a fresh goal) does not.
    require_approval: bool = True
    contracts: list[ContractOutcome] = Field(default_factory=list)
    decision: GateDecision
    load: BrowserObservation | None = None
    server_log_tail: str = ""
    contexer_version: str = ""
    run_dir: str = ""
    error: str | None = None
    agent_run: AgentRunSummary | None = None
