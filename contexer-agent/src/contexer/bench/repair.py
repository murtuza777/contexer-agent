"""The repair benchmark: can a coding agent, driven by Contexer, fix each seeded bug?

Every bug of every fixture app is laid out with the app's approved contract
and handed to a coding agent. A run counts as fixed only when it ends
``succeeded``, which is the gate's word, not the agent's.

This is how a weaker coding model is measured: same bugs, same checks,
another ``--model``. Until 0.5.0 it also compared two run loops; the result
that settled that (46 of 46 on each) is kept in ``bench/repair-results``.

``repair_only``. A capable model fixes most of these bugs in its first turn,
and a first turn shows nothing of the repair: what Triage chooses, and
whether the Diagnoser's lead is in the prompt. With ``repair_only`` the first
turn gives the agent the whole job and tells it to change nothing yet, so the
checks fail on the seeded bug and every fix is a repair, in the session that
already knows the job.

Arms (EVAL-2). Does Contexer make a cheap coding model deliver what otherwise needs a bigger one, and what
does each part of the loop add? ``arm`` runs the same bugs under one of five configurations of the product's
own :class:`RunSettings`, all scored the same way (the contract replayed by code at the end):

* ``goal``: one coding turn told only the contract's goal, in words, and that the app does not do all of
  it. This is the model with no Contexer at all: what a person types into the agent. It is never shown a
  check, and the contract it was not shown scores it. ``alone`` is not that baseline: its instruction
  carries the approved checks, which are already Contexer's work.
* ``alone``: one coding turn with the goal (the run's first instruction, with no Planner brief), and
  nothing else: no repair round, no Triage, no Diagnoser, no review.
* ``rules``: the repair rounds, decided by the fixed rules (no model for Contexer's agents), no brief, no review.
* ``agents``: the loop a user with a model gets: the Planner's brief, Triage, the Diagnoser and the review
  (a review only reads a passing attempt and can never take the pass away, so it changes attempts, time
  and tokens, never "fixed").
* ``ladder``: ``agents`` and a second coding model the run switches to, by the product's rule.

Stacks (EVAL-5). ``stack`` lays up to that many of an app's bugs on the good app at once
(:mod:`contexer.bench.stack`): a harder job from the same fixtures, for a model that fixes one bug in
one turn. A case is then named ``a+b+c`` and is fixed only when every check passes.

With no arm the run is the one this suite has always made (no brief, the review on, Contexer's agents on
whatever model is configured, or the rules), and so is its report.
"""

from __future__ import annotations

import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from pydantic import BaseModel, Field

from contexer.agents.base import AgentTurn, CodingAgentAdapter
from contexer.bench.runner import FixtureApp, Variant, Workspace, discover
from contexer.bench.sample import sample_line, spread
from contexer.bench.stack import size_of, stacks
from contexer.bench.stats import Rate, Spend, cached, sentence
from contexer.controller import RunOutcome, RunSettings
from contexer.crew.budget import Budget
from contexer.graph import GraphController
from contexer.verification.runner import CheckRunner

WARM_UP_PROMPT = (
    "For this first turn, do not change, create or delete any file. Read the code that the checks above "
    "exercise and reply with one line: where you would look first."
)


class RepairRun(BaseModel):
    app: str
    bug: str
    repeat: int = 0
    fixed: bool = False
    terminal: str = ""
    attempts: int = 0
    # How each attempt after the first was started: what Triage (a model, or the fixed rules) chose.
    moves: list[str] = Field(default_factory=list)
    duration_seconds: float = 0.0
    # What the coding agent said its turns cost. None: it reported no price (an earlier report has 0.0
    # there, which meant the same).
    cost_usd: float | None = None
    # What Contexer's own agents (Triage, Diagnoser, ...) used. A coding agent reports no tokens.
    tokens_in: int = 0
    tokens_cached: int = 0
    tokens_out: int = 0
    crew_cost_usd: float | None = None
    error: str = ""
    # The first attempt made on the second coding model (the ladder arm); None when the run never switched.
    escalated_at: int | None = None


class RepairScore(BaseModel):
    bugs: int = 0
    fixed: int = 0
    first_try: int = 0
    after_repair: int = 0
    attempts: int = 0
    seconds: float = 0.0
    # The coding agent's cost over the runs that reported one; None when none did.
    cost_usd: float | None = None
    # Runs that switched to the second coding model, and how many of those ended fixed (the ladder arm).
    switched: int = 0
    switched_fixed: int = 0


ARMS = ("goal", "alone", "rules", "agents", "ladder")
# One coding turn and nothing after it.
_ONE_TURN = ("goal", "alone")

GOAL_PROMPT = (
    "This project is meant to do the following:\n\n{goal}\n\n"
    "It does not do all of that correctly. Find what is wrong and fix it in the code that is here. "
    "Do not ask questions. When you are done, say in a line or two what you changed."
)

# What a report of an arm has and a report of the suite's default run does not: left out of the default's
# JSON, so that report is the one this suite has always written.
_ARM_FIELDS = {"arm", "arm_settings", "coding_model", "escalate_model"}
_ARM_RUN_FIELDS = {"escalated_at"}
_ARM_SCORE_FIELDS = {"switched", "switched_fixed"}
# What a stacked report has (EVAL-5), left out of every other report's JSON for the same reason.
_STACK_FIELDS = {"stack"}


class RepairReport(BaseModel):
    suite: str = "repair"
    agent: str = ""
    crew_model: str = ""
    # The arm (EVAL-2), empty for the suite's default run; the settings that define it; the coding model and
    # the second one (empty: the agent's own default, or no second model).
    arm: str = ""
    arm_settings: dict[str, Any] = Field(default_factory=dict)
    coding_model: str = ""
    escalate_model: str = ""
    repair_only: bool = False
    rounds: int = 2
    # Runs of each bug. The score counts runs.
    repeats: int = 1
    # Set when ``--stack N`` ran up to N of an app's bugs at once; ``cases`` then names every case run.
    stack: int | None = None
    # Set when ``--sample N`` ran a part of the suite: N, and the bugs (app/bug) in the order they ran.
    sample: int | None = None
    cases: list[str] = Field(default_factory=list)
    runs: list[RepairRun] = Field(default_factory=list)
    score: RepairScore = Field(default_factory=RepairScore)
    duration_seconds: float = 0.0

    def rates(self) -> dict[str, Rate]:
        return {"seeded bugs fixed": Rate(self.score.fixed, self.score.bugs)}

    def spend(self) -> dict[str, Spend]:
        """The coding agent's cost, and what Contexer's own agents used: two bills, so two lines."""
        n = len(self.runs)
        return {
            # `or None`: an earlier report wrote 0.0 for a cost nobody reported.
            "coding agent cost": Spend.of_costs(r.cost_usd or None for r in self.runs),
            "input tokens of Contexer's agents": Spend(sum(r.tokens_in for r in self.runs), n),
            "cached input tokens of Contexer's agents": Spend(sum(r.tokens_cached for r in self.runs), n),
            "output tokens of Contexer's agents": Spend(sum(r.tokens_out for r in self.runs), n),
            "cost of Contexer's agents": Spend.of_costs(r.crew_cost_usd for r in self.runs),
        }

    def means(self) -> dict[str, str]:
        """Attempts and seconds per run: what ``--compare`` sets beside the other report's."""
        n = len(self.runs)
        if not n:
            return {}
        return {
            "attempts per run": f"{sum(r.attempts for r in self.runs) / n:.2f}",
            "seconds per run": f"{sum(r.duration_seconds for r in self.runs) / n:.1f}",
        }

    def label(self) -> str:
        """The arm and the models, for ``--compare``: ``ladder, coding model X, second model Y``."""
        parts = [self.arm or "default (no --arm)", f"coding model {self.coding_model or self.agent or 'unknown'}"]
        if self.escalate_model:
            parts.append(f"second model {self.escalate_model}")
        parts.append(f"Contexer's agents {self.crew_model or 'off (the rules decide)'}")
        return ", ".join(parts)

    def to_json(self) -> str:
        """The report as ``--out`` writes it. Without an arm, exactly the fields the suite always wrote."""
        exclude: Any = {}
        if not self.arm:
            exclude = {**dict.fromkeys(_ARM_FIELDS, True), "score": _ARM_SCORE_FIELDS, "runs": {"__all__": _ARM_RUN_FIELDS}}
        if self.stack is None:
            exclude.update(dict.fromkeys(_STACK_FIELDS, True))
        return self.model_dump_json(indent=2, exclude=exclude or None)


async def run_repair_bench(
    fixtures_root: Path,
    make_agent: Callable[[], CodingAgentAdapter],
    *,
    only: list[str] | None = None,
    bugs: list[str] | None = None,
    limit: int | None = None,
    sample: int | None = None,
    rounds: int = 2,
    repair_only: bool = False,
    repeats: int = 1,
    model: BaseChatModel | None = None,
    crew_tokens: int | None = None,
    runner: CheckRunner | None = None,
    on_run: Callable[[RepairRun], None] | None = None,
    arm: str | None = None,
    make_escalation: Callable[[], CodingAgentAdapter] | None = None,
    escalate_after: int = 2,
    stack: int | None = None,
) -> RepairReport:
    """Run every chosen bug, ``repeats`` times over. ``make_agent`` is called once per run, for a clean session.

    ``sample`` runs only that many of the bugs ``only`` and ``bugs`` left, the same ones every time and
    spread over the apps (:func:`sampled`). ``limit`` takes the first bugs instead, so the two are not combined.

    ``arm`` is one of :data:`ARMS` (see the module's docstring); None is the suite's default run.
    ``make_escalation`` makes the same coding agent on the second model, once per run (the ladder arm), and
    ``escalate_after`` is the product's count (``run_resources.escalate_after_for``), worked out by the caller.

    ``stack`` runs up to that many of an app's bugs at once (see the module's docstring). ``bugs`` names
    single bugs and is applied before they are stacked; ``limit`` and ``sample`` count stacked cases.
    """
    if sample is not None and limit is not None:
        raise ValueError("--sample and --limit both cut the suite down: use --sample (spread over the apps) or --limit (the first bugs)")
    if stack is not None and stack < 2:
        raise ValueError("a stack is at least 2 bugs at once: --stack 2 or more")
    settings = arm_settings(arm, rounds, repair_only, escalate_after)
    _check_arm(arm, repair_only, model, make_escalation)
    apps = discover(Path(fixtures_root), only)
    chosen = [(app, bug) for app in apps for bug in app.bugs]
    if bugs:
        known = {f"{app.name}/{bug.name}" for app, bug in chosen}
        missing = [name for name in bugs if name not in known]
        if missing:
            raise ValueError(f"no bug named '{missing[0]}' in {fixtures_root} (bugs are named app/bug)")
        chosen = [(app, bug) for app, bug in chosen if f"{app.name}/{bug.name}" in bugs]
    stacked = tempfile.TemporaryDirectory(prefix="contexer-bench-stacks-", ignore_cleanup_errors=True)
    if stack is not None:
        chosen = [
            (app, case)
            for app in apps
            for case in stacks(app, [bug for other, bug in chosen if other is app], stack, Path(stacked.name))
        ]
    if limit is not None:
        chosen = chosen[:limit]

    started = time.monotonic()
    report = RepairReport(repair_only=repair_only, rounds=rounds if arm not in _ONE_TURN else 0, repeats=repeats)
    if arm is not None:
        report.arm = arm
        report.arm_settings = {
            "max_repair_rounds": settings.max_repair_rounds,
            "plan": settings.plan,
            "review": settings.review,
            "crew": "on" if model is not None else "off",
        }
        if arm == "ladder":
            report.arm_settings["escalate_after"] = settings.escalate_after
        if arm == "goal":
            report.arm_settings["first_instruction"] = "goal"
    if sample is not None and sample < len(chosen):
        chosen = sampled(chosen, sample)
        report.sample = sample
    if stack is not None or report.sample is not None:
        report.stack = stack
        report.cases = [f"{app.name}/{bug.name}" for app, bug in chosen]
    workspaces: dict[str, Workspace] = {}
    try:
        # One whole pass after another, so what changes over the hours of a run touches every bug alike.
        for repeat, (app, bug) in ((r, pair) for r in range(repeats) for pair in chosen):
            workspace = workspaces.setdefault(app.name, Workspace(app))
            run = await _one(
                app, bug, workspace, make_agent, settings, repair_only, model, crew_tokens, runner, make_escalation, arm == "goal"
            )
            run.repeat = repeat
            report.runs.append(run)
            if on_run is not None:
                on_run(run)
    finally:
        for workspace in workspaces.values():
            workspace.close()
        stacked.cleanup()
    report.score = _score(report.runs, repair_only)
    report.duration_seconds = time.monotonic() - started
    return report


def arm_settings(arm: str | None, rounds: int, repair_only: bool, escalate_after: int = 2) -> RunSettings:
    """The product's run settings that make an arm. None: the suite's default run, as it always was."""
    repair_rounds = rounds + (1 if repair_only else 0)
    if arm is None:
        # No Planner: this suite measures the repair loop, and its published numbers were made without a brief.
        return RunSettings(max_repair_rounds=repair_rounds, replay_others=False, plan=False)
    if arm not in ARMS:
        raise ValueError(f"no arm named '{arm}': choose {', '.join(ARMS)}")
    if arm in _ONE_TURN:
        # No repair round: the first attempt is the last, so neither Triage nor the Diagnoser is ever reached.
        return RunSettings(max_repair_rounds=0, replay_others=False, plan=False, review=False)
    if arm == "rules":
        return RunSettings(max_repair_rounds=repair_rounds, replay_others=False, plan=False, review=False)
    return RunSettings(
        max_repair_rounds=repair_rounds,
        replay_others=False,
        plan=True,
        review=True,
        escalate_after=escalate_after if arm == "ladder" else RunSettings().escalate_after,
    )


def _check_arm(arm: str | None, repair_only: bool, model: BaseChatModel | None, make_escalation: Callable[[], Any] | None) -> None:
    """Refuse what would make an arm something other than what its name says."""
    if arm in (*_ONE_TURN, "rules") and model is not None:
        raise ValueError(f"the {arm} arm runs with no model for Contexer's own agents: the rules decide")
    if arm in ("agents", "ladder") and model is None:
        raise ValueError(f"the {arm} arm needs a model for Contexer's own agents: run `contexer setup`")
    if arm in _ONE_TURN and repair_only:
        raise ValueError(f"--repair-only gives the first turn nothing to do, and the {arm} arm has only that turn")
    if arm == "ladder" and make_escalation is None:
        raise ValueError("the ladder arm needs a second model: --escalate-model")
    if arm != "ladder" and make_escalation is not None:
        raise ValueError("a second coding model belongs to the ladder arm (--arm ladder)")


def sampled(chosen: list[tuple[FixtureApp, Variant]], n: int) -> list[tuple[FixtureApp, Variant]]:
    """``n`` of the chosen bugs, in the order they run: one from each app in turn, each app's bugs in name order."""
    by_app = [[pair for pair in chosen if pair[0].name == name] for name in dict.fromkeys(app.name for app, _ in chosen)]
    picked = spread(by_app, n)
    return [pair for pair in chosen if pair in picked]


async def _one(
    app: FixtureApp,
    bug: Variant,
    workspace: Workspace,
    make_agent: Callable[[], CodingAgentAdapter],
    settings: RunSettings,
    repair_only: bool,
    model: BaseChatModel | None,
    crew_tokens: int | None,
    runner: CheckRunner | None,
    make_escalation: Callable[[], CodingAgentAdapter] | None = None,
    goal_only: bool = False,
) -> RepairRun:
    run = RepairRun(app=app.name, bug=bug.name)
    started = time.monotonic()
    project = workspace.materialise(bug.overlay)  # the good app, the bug on top, and nothing of the last run
    agent: CodingAgentAdapter | None = None
    second: CodingAgentAdapter | None = None
    try:
        agent = make_agent()
        second = make_escalation() if make_escalation is not None else None
        contract = next((c for c in app.contracts if c.status == "approved"), None)
        if contract is None:
            raise ValueError(f"{app.name} has no approved contract")
        driven: CodingAgentAdapter = _ReadsFirst(agent) if repair_only else agent
        if goal_only:
            driven = _ToldTheGoal(agent, contract.goal)
        budget = Budget(max_tokens=crew_tokens) if crew_tokens else None
        controller = GraphController(project, driven, settings, runner=runner, model=model, budget=budget, escalation=second)
        outcome: RunOutcome = await controller.run(contract)
        run.escalated_at = outcome.escalated_at
        run.terminal = outcome.terminal
        run.fixed = outcome.terminal == "succeeded"
        run.attempts = len(outcome.attempts)
        # The run adds a turn with no price up as 0.0, so a total of zero is a cost nobody reported.
        run.cost_usd = outcome.cost_usd or None
        run.tokens_in = sum(used.tokens_in for used in outcome.agents)
        run.tokens_cached = sum(cached(used) for used in outcome.agents)
        run.tokens_out = sum(used.tokens_out for used in outcome.agents)
        run.crew_cost_usd = outcome.crew_cost_usd
        run.error = outcome.reason if not run.fixed else ""
        run.moves = [d.move for d in outcome.triage]
    except Exception as exc:  # one bug that cannot be run must not end a benchmark of forty
        run.terminal, run.error = "error", f"{type(exc).__name__}: {exc}"
    finally:
        if agent is not None:
            agent.close()
        if second is not None:
            second.close()
    run.duration_seconds = time.monotonic() - started
    return run


class _ReadsFirst(CodingAgentAdapter):
    """Wraps an agent so that its first turn gets the whole job and is told to change nothing yet."""

    def __init__(self, inner: CodingAgentAdapter) -> None:
        self.inner = inner
        self.name = inner.name
        self._turns = 0

    def describe(self) -> str:
        return self.inner.describe()

    async def run_turn(self, workdir: Path, prompt: str, **kwargs: Any) -> AgentTurn:
        self._turns += 1
        if self._turns == 1:
            prompt = f"{prompt}\n\n{WARM_UP_PROMPT}"
        return await self.inner.run_turn(workdir, prompt, **kwargs)

    def close(self) -> None:
        self.inner.close()

    def stop(self) -> None:
        self.inner.stop()


class _ToldTheGoal(_ReadsFirst):
    """Wraps an agent so that its one turn is told the goal in words and nothing of the checks."""

    def __init__(self, inner: CodingAgentAdapter, goal: str) -> None:
        super().__init__(inner)
        self._goal = goal

    async def run_turn(self, workdir: Path, prompt: str, **kwargs: Any) -> AgentTurn:
        return await self.inner.run_turn(workdir, GOAL_PROMPT.format(goal=self._goal), **kwargs)


def _score(mine: list[RepairRun], repair_only: bool) -> RepairScore:
    first = 2 if repair_only else 1  # with repair_only the first turn changes nothing by design
    return RepairScore(
        bugs=len(mine),
        fixed=sum(r.fixed for r in mine),
        first_try=sum(r.fixed and r.attempts <= 1 for r in mine),
        after_repair=sum(r.fixed and r.attempts >= first and r.attempts > 1 for r in mine),
        attempts=sum(r.attempts for r in mine),
        seconds=sum(r.duration_seconds for r in mine),
        cost_usd=Spend.of_costs(r.cost_usd for r in mine).total,
        switched=sum(r.escalated_at is not None for r in mine),
        switched_fixed=sum(r.fixed and r.escalated_at is not None for r in mine),
    )


def switch_line(score: RepairScore) -> str:
    return f"Switched to the second model in {score.switched} of {score.bugs} run(s); {score.switched_fixed} of those ended fixed."


def stack_line(report: RepairReport) -> str:
    """What a stacked run was: how many cases, how many seeded bugs in them, and the largest case."""
    sizes = [size_of(run.bug) for run in report.runs if run.repeat == 0]
    return (
        f"Stacked (`--stack {report.stack}`): each case is up to {report.stack} of an app's seeded bugs laid on the good "
        f"app at once, and is fixed only when every check passes. {len(sizes)} case(s) hold {sum(sizes)} seeded bugs "
        f"({sum(size > 1 for size in sizes)} of them more than one). \"Bugs\" in the table counts cases. Compare it only "
        "with a run of the same stacks."
    )


def results_markdown(report: RepairReport) -> str:
    """The report as a table, and the bugs that were not fixed."""
    lines = [
        f"Coding agent: {report.agent or 'unknown'}. Contexer's own agents: "
        f"{report.crew_model or 'none (the rules decide)'}. Up to {report.rounds} repair round(s) per bug."
    ]
    if report.arm:
        lines.append(f"Arm: {report.label()}. Settings: {', '.join(f'{k} {v}' for k, v in report.arm_settings.items())}.")
    if report.repair_only:
        lines.append(
            "Repair only: the first turn gave the agent the job and told it to change nothing, so every fix "
            "below is a repair. \"Attempts\" counts that first turn."
        )
    s = report.score
    cost = f"${s.cost_usd:.2f}" if s.cost_usd else "not reported"
    lines += [
        "",
        "| Bugs | Fixed | First try | After a repair | Attempts | Minutes | Agent cost |",
        "| --- | --- | --- | --- | --- | --- | --- |",
        f"| {s.bugs} | {s.fixed} | {s.first_try} | {s.after_repair} | {s.attempts} | {s.seconds / 60:.1f} | {cost} |",
        "",
        f"Rates: {sentence(report.rates())}.",
        "",
        f"Tokens and cost (totals and plain means per run, no interval): {sentence(report.spend())}.",
    ]
    if report.arm == "ladder":
        lines += ["", switch_line(s)]
    if report.stack is not None:
        lines += ["", stack_line(report)]
    lines += sample_line(report.sample, report.cases)
    if report.repeats > 1:
        lines += ["", f"Each bug ran {report.repeats} times; the table counts runs."]
    unfixed = [r for r in report.runs if not r.fixed]
    lines += ["", "Not fixed:" if unfixed else "Not fixed: none."]
    lines += [f"- `{r.app}/{r.bug}`: {r.terminal} after {r.attempts} attempt(s)" for r in unfixed]
    return "\n".join(lines) + "\n"
