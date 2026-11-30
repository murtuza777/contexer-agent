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
"""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from pydantic import BaseModel, Field

from contexer.agents.base import AgentTurn, CodingAgentAdapter
from contexer.bench.runner import FixtureApp, Variant, Workspace, discover
from contexer.bench.sample import sample_line, spread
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


class RepairScore(BaseModel):
    bugs: int = 0
    fixed: int = 0
    first_try: int = 0
    after_repair: int = 0
    attempts: int = 0
    seconds: float = 0.0
    # The coding agent's cost over the runs that reported one; None when none did.
    cost_usd: float | None = None


class RepairReport(BaseModel):
    suite: str = "repair"
    agent: str = ""
    crew_model: str = ""
    repair_only: bool = False
    rounds: int = 2
    # Runs of each bug. The score counts runs.
    repeats: int = 1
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
) -> RepairReport:
    """Run every chosen bug, ``repeats`` times over. ``make_agent`` is called once per run, for a clean session.

    ``sample`` runs only that many of the bugs ``only`` and ``bugs`` left, the same ones every time and
    spread over the apps (:func:`sampled`). ``limit`` takes the first bugs instead, so the two are not combined.
    """
    if sample is not None and limit is not None:
        raise ValueError("--sample and --limit both cut the suite down: use --sample (spread over the apps) or --limit (the first bugs)")
    apps = discover(Path(fixtures_root), only)
    chosen = [(app, bug) for app in apps for bug in app.bugs]
    if bugs:
        known = {f"{app.name}/{bug.name}" for app, bug in chosen}
        missing = [name for name in bugs if name not in known]
        if missing:
            raise ValueError(f"no bug named '{missing[0]}' in {fixtures_root} (bugs are named app/bug)")
        chosen = [(app, bug) for app, bug in chosen if f"{app.name}/{bug.name}" in bugs]
    if limit is not None:
        chosen = chosen[:limit]

    started = time.monotonic()
    report = RepairReport(repair_only=repair_only, rounds=rounds, repeats=repeats)
    if sample is not None and sample < len(chosen):
        chosen = sampled(chosen, sample)
        report.sample, report.cases = sample, [f"{app.name}/{bug.name}" for app, bug in chosen]
    # No Planner: this suite measures the repair loop, and its published numbers were made without a brief.
    settings = RunSettings(max_repair_rounds=rounds + (1 if repair_only else 0), replay_others=False, plan=False)
    workspaces: dict[str, Workspace] = {}
    try:
        # One whole pass after another, so what changes over the hours of a run touches every bug alike.
        for repeat, (app, bug) in ((r, pair) for r in range(repeats) for pair in chosen):
            workspace = workspaces.setdefault(app.name, Workspace(app))
            run = await _one(app, bug, workspace, make_agent, settings, repair_only, model, crew_tokens, runner)
            run.repeat = repeat
            report.runs.append(run)
            if on_run is not None:
                on_run(run)
    finally:
        for workspace in workspaces.values():
            workspace.close()
    report.score = _score(report.runs, repair_only)
    report.duration_seconds = time.monotonic() - started
    return report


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
) -> RepairRun:
    run = RepairRun(app=app.name, bug=bug.name)
    started = time.monotonic()
    project = workspace.materialise(bug.overlay)  # the good app, the bug on top, and nothing of the last run
    agent: CodingAgentAdapter | None = None
    try:
        agent = make_agent()
        driven: CodingAgentAdapter = _ReadsFirst(agent) if repair_only else agent
        contract = next((c for c in app.contracts if c.status == "approved"), None)
        if contract is None:
            raise ValueError(f"{app.name} has no approved contract")
        budget = Budget(max_tokens=crew_tokens) if crew_tokens else None
        controller = GraphController(project, driven, settings, runner=runner, model=model, budget=budget)
        outcome: RunOutcome = await controller.run(contract)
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
    )


def results_markdown(report: RepairReport) -> str:
    """The report as a table, and the bugs that were not fixed."""
    lines = [
        f"Coding agent: {report.agent or 'unknown'}. Contexer's own agents: "
        f"{report.crew_model or 'none (the rules decide)'}. Up to {report.rounds} repair round(s) per bug."
    ]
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
    lines += sample_line(report.sample, report.cases)
    if report.repeats > 1:
        lines += ["", f"Each bug ran {report.repeats} times; the table counts runs."]
    unfixed = [r for r in report.runs if not r.fixed]
    lines += ["", "Not fixed:" if unfixed else "Not fixed: none."]
    lines += [f"- `{r.app}/{r.bug}`: {r.terminal} after {r.attempts} attempt(s)" for r in unfixed]
    return "\n".join(lines) + "\n"
