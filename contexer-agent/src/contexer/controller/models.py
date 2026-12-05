"""What a run is configured with and what it reports. Shared by both engines."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from contexer import __version__
from contexer.agents.base import AgentTurn
from contexer.crew.reviewer import DEFAULT_COMMAND_TIMEOUT, CommandRun, ReviewNote
from contexer.crew.triage import TriageDecision
from contexer.evidence.test_report import AgentUsage
from contexer.gate.models import JudgedPolicy, RunResult

TerminalState = Literal[
    "succeeded",
    "failed_checks",
    "needs_human",
    "budget_exhausted",
    "timed_out",
    "tampered",
    "agent_error",
    "app_error",
    "cancelled",
    # Contexer itself failed. The run still ends in order: files put back, a report, the traceback kept.
    "internal_error",
]

Engine = Literal["classic", "graph"]


class RunSettings(BaseModel):
    max_repair_rounds: int = 2
    budget_usd: float | None = None
    turn_timeout: float = 900.0
    # Seconds a turn may go with nothing from the coding agent before it is ended early
    # ([agent] silence_timeout); 0: only turn_timeout ends a turn.
    silence_timeout: float = 240.0
    wall_clock: float = 3600.0
    judged_policy: JudgedPolicy = "advisory"
    replay_others: bool = True
    # Read the project before the first coding turn and add a brief to the first instruction (crew/planner.py).
    plan: bool = True
    # Read the diff of a passing attempt before the run ends (crew/reviewer.py).
    review: bool = True
    # Seconds each of the project's own commands (test, lint, typecheck) may take in that review
    # ([review] command_timeout). One that takes longer is stopped and said: it proves nothing.
    command_timeout: float = DEFAULT_COMMAND_TIMEOUT
    # Step caps for Contexer's own agents, by name ("diagnoser", "reviewer"); the agent's default when absent.
    agent_steps: dict[str, int] = Field(default_factory=dict)
    # With a second coding agent given to the run: how many repair rounds in a row may fail to raise the
    # best score before the run switches to it ([agent] escalate_after).
    escalate_after: int = 2


class Attempt(BaseModel):
    n: int
    kind: Literal["implement", "repair"]
    fresh_session: bool
    # The model the coding agent was told to use for this attempt. None: its own default, or an older run.json.
    model: str | None = None
    agent: AgentTurn
    snapshot: str
    changed_files: list[str] = Field(default_factory=list)
    outcome: str
    verified: int = 0
    refuted: int = 0
    unverified: int = 0
    score: int
    signatures: list[str] = Field(default_factory=list)
    reverted_to: int | None = None
    note: str = ""
    result_dir: str = ""


class RunOutcome(BaseModel):
    run_id: str
    contract_id: str
    agent: str
    # The model the coding agent was told to use ([agent] model, --model, CONTEXER_AGENT_MODEL). None: its own
    # default, which Contexer does not know; also in a run.json written before this was recorded.
    agent_model: str | None = None
    # The stronger model the run could switch to ([agent] escalate_model), and the first attempt built with
    # it. `escalated_at` is None when the run never switched; both are None when no second model was set.
    escalate_model: str | None = None
    escalated_at: int | None = None
    terminal: TerminalState
    reason: str = ""
    attempts: list[Attempt] = Field(default_factory=list)
    best_attempt: int | None = None
    final: RunResult | None = None
    cost_usd: float = 0.0
    duration_seconds: float = 0.0
    started_at: str = ""
    diff: str = ""
    changed_files: list[str] = Field(default_factory=list)  # project-relative, baseline → what was left
    run_dir: str = ""
    contexer_version: str = __version__
    # Which loop drove the run. "classic" is what a run.json written before 0.5.0 holds (and what one without
    # the field means); every run since is "graph". The fields below are the graph's.
    engine: Engine = "classic"
    triage: list[TriageDecision] = Field(default_factory=list)
    agents: list[AgentUsage] = Field(default_factory=list)  # Contexer's own agents: Intent, Triage, Diagnoser
    intent_id: str = ""
    corrections: list[str] = Field(default_factory=list)
    # What the review of the final state found. Advice and facts about the diff; never part of the verdict.
    review: list[ReviewNote] = Field(default_factory=list)
    # The project's own commands as that review ran them: each with how it ended, its seconds and its time limit.
    commands: list[CommandRun] = Field(default_factory=list)
    # What a run that succeeded does not know, in plain sentences that are also the end of `reason`: a project
    # command that did not finish or could not be run, a coding turn that was stopped at its time limit.
    # Every check was still proven; these say what was not.
    caveats: list[str] = Field(default_factory=list)
    # What Contexer's own agents cost in this run. None: the provider reports no price and no rates are configured.
    crew_cost_usd: float | None = None
    # True when any of it was worked out from tokens and the configured rates.
    crew_cost_estimated: bool = False
    # The hash of the checks as they were last approved in this run. The hand-off commits no contract that differs.
    approved_hash: str = ""
    # Sentences the goal states in quotes that no approved check expects (contract/coverage.py). A run that
    # ends "every check proven" with any of these has not proven the whole goal, and its reason says so.
    unchecked: list[str] = Field(default_factory=list)
    # Parts of the goal that were never checks, because nothing in the app shows them (contract/coverage.py:
    # hollow_checks). The reason of a run that ends "every check proven" says that these are not among them.
    unobservable: list[str] = Field(default_factory=list)
    # The earlier contracts replayed before the first turn: whether that ran, and the checks ("contract/check")
    # that passed and failed then. None: there was no earlier contract, so nothing was replayed.
    baseline: dict[str, Any] | None = None
    # In the state the run left: earlier checks that were already failing before it (they did not count and are
    # not proven), and earlier checks it broke -> the attempt that broke each.
    stale: list[str] = Field(default_factory=list)
    regressions: dict[str, int] = Field(default_factory=dict)

    @property
    def exit_code(self) -> int:
        return {
            "succeeded": 0,
            "failed_checks": 1,
            "needs_human": 2,
            "tampered": 2,
            "budget_exhausted": 2,
            "timed_out": 2,
            "agent_error": 3,
            "app_error": 3,
            "cancelled": 130,  # the shell's code for Ctrl+C
            "internal_error": 3,
        }[self.terminal]
