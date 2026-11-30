"""A stronger coding model only for what the first could not fix (MOD-7).

The two coding agents are scripted, one for each model; the snapshots, the app, the browser and the
checks are real. Code alone decides the switch: it never asks a model.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

import contexer
from contexer.agents import AgentTurn, ScriptedAgent, create_agent
from contexer.cli import app as cli
from contexer.cli.doctor_cli import project_findings
from contexer.cli.run_resources import EscalationRefused, escalate_after_for, escalation_agent
from contexer.config.project import AgentSettings, ProjectConfigError, load_project_config
from contexer.controller import RunOutcome, RunSettings
from contexer.github.handoff import _attempt_lines
from contexer.graph import GraphController
from contexer.graph.engine import ResumeError
from contexer.graph.facts import escalation_due
from tests.fakes import AgentScript, submit
from tests.loop_helpers import BROKEN_JS, CONTRACT_ID, COUNT_BUG_JS, GOOD_JS, contract, copy_todo, fast_runner
from tests.test_issue_flow import _post_draft, git, github  # noqa: F401  (a fixture and its helpers)

SMALL, LARGE = "small-model", "large-model"


@pytest.fixture
def project(tmp_path: Path) -> Path:
    return copy_todo(tmp_path)


class _OnModel(ScriptedAgent):
    """A scripted coding agent that was told its model, and says so as the real adapters do."""

    def __init__(self, model: str, turns: list[dict[str, str | None]]) -> None:
        super().__init__(turns)
        self.model = model

    def describe(self) -> str:
        return f"scripted ({self.model})"


def _agent(model: str, *turns: dict[str, str | None]) -> ScriptedAgent:
    return _OnModel(model, list(turns))


def _still_wrong(n: int) -> dict[str, str | None]:
    """The seeded bug again, in other words: the same check fails in the same way, and the score does not move."""
    return {"app.js": COUNT_BUG_JS + f"\n// try {n}\n"}


def _graph(project: Path, first: Any, second: Any, *, rounds: int, after: int, **kwargs: Any) -> GraphController:
    settings = RunSettings(max_repair_rounds=rounds, escalate_after=after)
    return GraphController(project, first, settings, runner=fast_runner(), escalation=second, **kwargs)


def _saved(outcome: RunOutcome) -> dict[str, Any]:
    return json.loads((Path(outcome.run_dir) / "run.json").read_text(encoding="utf-8"))


def test_the_tests_import_this_checkout() -> None:
    assert Path(contexer.__file__).resolve().is_relative_to(Path(__file__).resolve().parents[1])


# -- the rule, as a function of the state ------------------------------------------------------------


@pytest.mark.parametrize(
    ("state", "after", "due"),
    [
        ({}, 2, False),  # nothing has been repaired yet
        ({"stalled": 1}, 2, False),
        ({"stalled": 2}, 2, True),
        ({"stalled": 3}, 2, True),
        ({"stalled": 1}, 1, True),
        ({"stalled": 5, "escalated_at": 4}, 2, False),  # at most once in a run
    ],
)
def test_the_switch_is_due_after_that_many_repairs_in_a_row_that_did_not_help(state: Any, after: int, due: bool) -> None:
    assert escalation_due(state, after) is due


# -- the loop ----------------------------------------------------------------------------------------


@pytest.mark.anyio
async def test_the_second_model_gets_what_the_first_could_not_fix_and_the_run_ends_proven(project: Path) -> None:
    first = _agent(SMALL, _still_wrong(1), _still_wrong(2), _still_wrong(3), _still_wrong(4))
    second = _agent(LARGE, {"app.js": GOOD_JS})
    said: list[tuple[str, str]] = []
    controller = _graph(project, first, second, rounds=4, after=2, on_event=lambda kind, message: said.append((kind, message)))

    outcome = await controller.run(contract(project))

    assert outcome.terminal == "succeeded", outcome.reason
    # One first turn and exactly two repairs that did not help; the fourth turn is the stronger model's.
    assert [a.model for a in outcome.attempts] == [SMALL, SMALL, SMALL, LARGE]
    assert len(first.prompts) == 3 and len(second.prompts) == 1
    assert (outcome.agent_model, outcome.escalate_model, outcome.escalated_at) == (SMALL, LARGE, 4)
    # A new session, with the whole job and what the browser saw for the check that still fails.
    assert second.sessions == [None] and outcome.attempts[3].fresh_session
    assert "Acceptance checks" in second.prompts[0] and "complete-decrements" in second.prompts[0]
    assert "expected:" in second.prompts[0]
    switch = [message for kind, message in said if kind == "strategy" and "witching the coding agent" in message]
    assert switch == [f"Switching the coding agent to {LARGE} after 2 repairs that did not help; the next turn starts a new session."]
    assert any(LARGE in message for kind, message in said if kind == "phase" and message.startswith("Attempt 4"))
    # Code decided it, and the record says so.
    decided = outcome.triage[2]
    assert (decided.attempt, decided.move, decided.source) == (3, "fresh_approach", "rules")

    saved = _saved(outcome)
    assert (saved["agent_model"], saved["escalate_model"], saved["escalated_at"]) == (SMALL, LARGE, 4)
    assert [a["model"] for a in saved["attempts"]] == [SMALL, SMALL, SMALL, LARGE]
    # Where attempts are listed in a table, each says its model.
    report = (Path(outcome.run_dir) / "report.html").read_text(encoding="utf-8")
    assert SMALL in report and LARGE in report
    table = "\n".join(_attempt_lines(outcome))
    assert "| # | Model | Result |" in table and f"| 4 | {LARGE} |" in table and f"| 1 | {SMALL} |" in table


@pytest.mark.anyio
async def test_the_switch_is_decided_by_code_even_when_a_model_does_triage(project: Path) -> None:
    """Triage's model would end the run here. It is not asked: the stronger model gets its turn."""
    first = _agent(SMALL, _still_wrong(1), _still_wrong(2))
    second = _agent(LARGE, {"app.js": GOOD_JS})
    crew = AgentScript(
        planner=[submit(order=["The count is computed in render(); change it there."])],
        triage=[submit(move="repair_same_session", reason="A first failure."), submit(move="stop", reason="Another round would not help.")],
    )
    controller = _graph(project, first, second, rounds=2, after=1, model=crew)

    outcome = await controller.run(contract(project))

    assert outcome.terminal == "succeeded", outcome.reason
    assert [a.model for a in outcome.attempts] == [SMALL, SMALL, LARGE]
    assert len(crew.seen["triage"]) == 1  # asked after attempt 1, not after the repair that did not help
    assert [(d.source, d.move) for d in outcome.triage] == [("model", "repair_same_session"), ("rules", "fresh_approach")]
    # The Planner's brief goes to the second model too: the instruction, then the brief, then what was observed.
    assert "The count is computed in render()" in first.prompts[0]
    sent = second.prompts[0]
    assert sent.index("Acceptance checks") < sent.index("The count is computed in render()") < sent.index("Earlier attempts did not pass")


@pytest.mark.anyio
async def test_a_first_model_that_keeps_improving_is_not_replaced(project: Path) -> None:
    first = _agent(SMALL, {"app.js": BROKEN_JS}, {"app.js": COUNT_BUG_JS}, {"app.js": GOOD_JS})
    second = _agent(LARGE, {"app.js": GOOD_JS})

    outcome = await _graph(project, first, second, rounds=3, after=1).run(contract(project))

    assert outcome.terminal == "succeeded", outcome.reason
    assert [a.model for a in outcome.attempts] == [SMALL, SMALL, SMALL]
    assert second.prompts == []
    # The pair that was set is on record; that it was never used is too.
    assert (outcome.escalate_model, outcome.escalated_at) == (LARGE, None)


@pytest.mark.anyio
async def test_the_switch_adds_no_round(project: Path) -> None:
    """Two rounds, and two repairs that did not help: the rounds are used up, so the second model gets no turn."""
    first = _agent(SMALL, _still_wrong(1), _still_wrong(2), _still_wrong(3), _still_wrong(4))
    second = _agent(LARGE, {"app.js": GOOD_JS})

    outcome = await _graph(project, first, second, rounds=2, after=2).run(contract(project))

    assert outcome.terminal == "failed_checks"
    assert len(outcome.attempts) == 3 and second.prompts == []
    assert outcome.escalated_at is None


@pytest.mark.anyio
async def test_without_a_second_model_a_run_is_as_it_was(project: Path) -> None:
    agent = ScriptedAgent([_still_wrong(1), _still_wrong(2), _still_wrong(3)])

    outcome = await GraphController(project, agent, RunSettings(max_repair_rounds=2), runner=fast_runner()).run(contract(project))

    assert outcome.terminal == "failed_checks"
    assert agent.sessions == [None, "scripted-1", None]  # the same failure twice, then a fresh session: as before
    saved = _saved(outcome)
    assert (saved["escalate_model"], saved["escalated_at"]) == (None, None)
    assert [a["model"] for a in saved["attempts"]] == [None, None, None]
    assert "Model" not in "\n".join(_attempt_lines(outcome))


def test_a_run_json_from_before_still_loads(project: Path) -> None:
    old = RunOutcome(run_id="r", contract_id=CONTRACT_ID, agent="scripted", terminal="failed_checks").model_dump(mode="json")
    for name in ("escalate_model", "escalated_at"):
        del old[name]
    old["attempts"] = [{"n": 1, "kind": "implement", "fresh_session": True, "agent": {"status": "completed"}, "snapshot": "abc", "outcome": "fail", "score": 0}]
    loaded = RunOutcome.model_validate(old)
    assert (loaded.escalate_model, loaded.escalated_at, loaded.attempts[0].model) == (None, None, None)


# -- --resume ----------------------------------------------------------------------------------------


class _Stuck(ScriptedAgent):
    """Never returns from its first turn."""

    def __init__(self) -> None:
        super().__init__([])
        self.started = asyncio.Event()

    async def run_turn(self, workdir: Path, prompt: str, **kwargs: Any) -> AgentTurn:
        self.started.set()
        await asyncio.sleep(3600)
        raise AssertionError("unreachable")


@pytest.mark.anyio
async def test_a_resumed_run_keeps_the_model_it_had_reached(project: Path) -> None:
    stuck = _Stuck()
    stuck.model = LARGE
    controller = _graph(project, _agent(SMALL, _still_wrong(1), _still_wrong(2)), stuck, rounds=3, after=1)
    task = asyncio.create_task(controller.run(contract(project)))
    await asyncio.wait_for(stuck.started.wait(), 120)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    stopped = controller.last_outcome
    assert stopped is not None and stopped.terminal == "cancelled"

    # Without the second model the run cannot go on as it was: that is said, and nothing is run.
    alone = _agent(SMALL, {"app.js": GOOD_JS})
    with pytest.raises(ResumeError, match="escalate_model"):
        await GraphController(project, alone, RunSettings(max_repair_rounds=3), runner=fast_runner()).resume(stopped.run_id)
    assert alone.prompts == []

    first, second = _agent(SMALL, {"app.js": GOOD_JS}), _agent(LARGE, {"app.js": GOOD_JS})
    resumed = await _graph(project, first, second, rounds=3, after=1).resume(stopped.run_id)

    assert resumed.terminal == "succeeded", resumed.reason
    assert first.prompts == [] and len(second.prompts) == 1
    assert second.sessions == [None]  # never the first model's session
    assert [a.model for a in resumed.attempts] == [SMALL, SMALL, LARGE]
    assert resumed.escalated_at == 3


# -- contexer.toml -----------------------------------------------------------------------------------


def _toml(project: Path, text: str) -> None:
    (project / "contexer.toml").write_text(text, encoding="utf-8")


def test_the_pair_is_read_from_the_project_file(tmp_path: Path) -> None:
    assert (AgentSettings().escalate_model, AgentSettings().escalate_after) == (None, None)  # unset is not 2
    _toml(tmp_path, '[agent]\nmodel = "sonnet"\nescalate_model = "opus"\nescalate_after = 1\n')
    agent = load_project_config(tmp_path).agent
    assert (agent.model, agent.escalate_model, agent.escalate_after) == ("sonnet", "opus", 1)


@pytest.mark.parametrize("line", ["escalate_after = 0", "escalate_after = -1", 'escalate_model = ""', 'escalate_model = "  "'])
def test_a_setting_that_cannot_work_is_refused_when_the_file_is_read(tmp_path: Path, line: str) -> None:
    _toml(tmp_path, f"[agent]\n{line}\n")
    with pytest.raises(ProjectConfigError, match=r"\[agent\] escalate_"):
        load_project_config(tmp_path)


# -- refused at the start ----------------------------------------------------------------------------


def _settings(**values: Any) -> AgentSettings:
    return AgentSettings(**values)


def test_no_second_model_means_no_second_agent() -> None:
    assert escalation_agent(_settings(), "codex", create_agent("codex", "gpt-small"), rounds=2) is None


@pytest.mark.parametrize(("name", "first", "second"), [("claude-code", "sonnet", "opus"), ("codex", "gpt-small", "gpt-large"), ("opencode", "azure/small", "azure/large")])
def test_each_agent_whose_model_contexer_sets_takes_a_second_model(name: str, first: str, second: str) -> None:
    built = escalation_agent(_settings(escalate_model=second, escalate_after=1), name, create_agent(name, first), rounds=2)
    assert built is not None and built.name == name and built.model == second


def test_the_first_model_may_be_the_agents_own_default() -> None:
    built = escalation_agent(_settings(escalate_model="opus", escalate_after=1), "claude-code", create_agent("claude-code"), rounds=2)
    assert built is not None and built.model == "opus"


def test_a_second_model_that_is_the_first_is_refused() -> None:
    with pytest.raises(EscalationRefused, match="same model"):
        escalation_agent(_settings(escalate_model="sonnet", escalate_after=1), "claude-code", create_agent("claude-code", "sonnet"), rounds=2)
    first = create_agent("opencode", "azure/gpt-x")
    with pytest.raises(EscalationRefused, match="same model"):
        escalation_agent(_settings(escalate_model="azure/gpt-x", escalate_after=1), "opencode", first, rounds=2)


def test_an_agent_whose_model_contexer_cannot_set_is_refused(tmp_path: Path) -> None:
    turns = tmp_path / "turns.json"
    turns.write_text("[]", encoding="utf-8")
    with pytest.raises(EscalationRefused, match="scripted"):
        escalation_agent(_settings(escalate_model="opus", escalate_after=1), "scripted", create_agent("scripted", str(turns)), rounds=2)


@pytest.mark.parametrize(("rounds", "after"), [(2, 1), (3, 2), (4, 2), (10, 2)])
def test_an_unset_count_is_two_lowered_so_the_second_model_gets_the_last_round(rounds: int, after: int) -> None:
    """Setting only escalate_model works with the default two rounds: one repair for the first model, the last for the second."""
    project = _settings(escalate_model="opus")
    assert escalate_after_for(project, rounds) == after
    assert escalation_agent(project, "claude-code", create_agent("claude-code", "sonnet"), rounds=rounds) is not None


def test_a_count_that_was_set_is_kept_and_without_a_second_model_nothing_is_asked() -> None:
    assert escalate_after_for(_settings(escalate_model="opus", escalate_after=3), 5) == 3
    assert escalate_after_for(_settings(), 0) == 2 and escalate_after_for(_settings(escalate_after=4), 1) == 4


@pytest.mark.parametrize("after", [2, 3])
def test_a_count_that_was_set_and_no_round_is_left_for_is_refused(after: int) -> None:
    """With two rounds and a switch after two repairs, the second model would never get a turn. That is said, not left to be found."""
    project = _settings(escalate_model="opus", escalate_after=after)
    with pytest.raises(EscalationRefused, match="never get a turn") as refused:
        escalation_agent(project, "claude-code", create_agent("claude-code", "sonnet"), rounds=2)
    assert f"at least {after + 1}" in refused.value.remedy and "escalate_after" in refused.value.remedy


@pytest.mark.parametrize("rounds", [0, 1])
def test_with_one_repair_round_there_is_no_turn_for_a_second_model(rounds: int) -> None:
    for project in (_settings(escalate_model="opus"), _settings(escalate_model="opus", escalate_after=1)):
        with pytest.raises(EscalationRefused, match="never get a turn") as refused:
            escalation_agent(project, "claude-code", create_agent("claude-code", "sonnet"), rounds=rounds)
        assert "at least 2" in refused.value.remedy and "below" not in refused.value.remedy


@pytest.mark.anyio
async def test_with_the_default_rounds_the_second_model_gets_the_last_one(project: Path) -> None:
    first = _agent(SMALL, _still_wrong(1), _still_wrong(2), _still_wrong(3))
    second = _agent(LARGE, {"app.js": GOOD_JS})
    after = escalate_after_for(_settings(escalate_model=LARGE), 2)

    outcome = await _graph(project, first, second, rounds=2, after=after).run(contract(project))

    assert outcome.terminal == "succeeded", outcome.reason
    assert [a.model for a in outcome.attempts] == [SMALL, SMALL, LARGE]


def test_an_issue_build_refuses_it_with_exit_2_before_any_turn(github: Any, tmp_path: Path) -> None:  # noqa: F811
    fake, root = github
    (root / "contexer.toml").write_text('[agent]\nescalate_model = "opus"\n', encoding="utf-8")
    git(root, "add", "-A")
    git(root, "commit", "--quiet", "-m", "a second coding model")
    _post_draft(fake)
    turns = tmp_path / "turns.json"
    turns.write_text(json.dumps([{"app.js": GOOD_JS}]), encoding="utf-8")

    result = CliRunner().invoke(cli, ["issue", "build", "7", "--by", "alice", "--dir", str(root), "--agent", "scripted", "--model", str(turns)])

    assert result.exit_code == 2, result.output
    said = fake.comments[-1]["body"]
    assert "escalate_model" in said and "scripted" in said
    assert fake.pulls == []
    assert (root / "app.js").read_text(encoding="utf-8") == COUNT_BUG_JS  # no turn was run
    assert not (root / ".contexer" / "contracts" / "todo-basics.json").exists()  # and nothing was approved


def test_contexer_run_refuses_it_with_exit_2_before_any_turn(project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("contexer.cli.run_cli.crew_model", lambda *_a, **_k: None)
    _toml(project, '[agent]\nescalate_model = "opus"\nescalate_after = 1\n')
    turns = tmp_path / "turns.json"
    turns.write_text(json.dumps([{"app.js": GOOD_JS}]), encoding="utf-8")

    result = CliRunner().invoke(cli, ["run", "--dir", str(project), "--agent", "scripted", "--model", str(turns), "--contract", CONTRACT_ID])

    assert result.exit_code == 2, result.output
    said = " ".join(result.output.split())
    assert "escalate_model" in said and "scripted" in said
    assert not (project / ".contexer" / "runs").exists()  # no run began
    assert json.loads(turns.read_text(encoding="utf-8")) == [{"app.js": GOOD_JS}] and (project / "app.js").read_text(encoding="utf-8") == GOOD_JS


# -- contexer doctor ---------------------------------------------------------------------------------


def test_doctor_shows_the_pair_when_it_is_set(project: Path) -> None:
    assert not [f for f in project_findings(project) if f.area == "Coding models"]
    _toml(project, '[agent]\nmodel = "sonnet"\nescalate_model = "opus"\nescalate_after = 3\nmax_repair_rounds = 4\n')
    [finding] = [f for f in project_findings(project) if f.area == "Coding models"]
    assert finding.status == "ok"
    assert "sonnet" in finding.detail and "opus" in finding.detail and "3 repairs" in finding.detail
    # An unset count is shown as the run would resolve it: one repair, with the default two rounds.
    _toml(project, '[agent]\nescalate_model = "opus"\n')
    [finding] = [f for f in project_findings(project) if f.area == "Coding models"]
    assert finding.status == "ok" and "after 1 repair that" in finding.detail
    # A pair that a run would refuse is a failure here too, with what to change.
    _toml(project, '[agent]\nescalate_model = "opus"\nmax_repair_rounds = 1\n')
    [finding] = [f for f in project_findings(project) if f.area == "Coding models"]
    assert finding.status == "fail" and "never get a turn" in finding.detail and "at least 2" in finding.fix
