"""EVAL-2: the repair suite's arms. A cheap coding model alone, and with each part of Contexer's loop.

The coding agents are scripted (one fixes only after a repair turn, one never fixes, one fixes only on a
second model) and so is the model of Contexer's own agents; the run loop, the app and the checks are real.
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

import contexer
from contexer.agents import ScriptedAgent
from contexer.bench.repair import RepairReport, RepairRun, RepairScore, results_markdown, run_repair_bench
from contexer.cli import app as cli
from tests.fakes import AgentScript
from tests.loop_helpers import COUNT_BUG_JS, FIXTURE, GOOD_JS, fast_runner

pytestmark = pytest.mark.anyio

SMALL, LARGE = "small-model", "large-model"
BUG = "todo/count-ignores-done"


@pytest.fixture
def fixtures(tmp_path: Path) -> Path:
    root = tmp_path / "fixtures"
    shutil.copytree(FIXTURE / "app", root / "todo" / "app", ignore=shutil.ignore_patterns("runs"))
    for bug in ("count-ignores-done", "complete-throws"):
        shutil.copytree(FIXTURE / "bugs" / bug, root / "todo" / "bugs" / bug)
    return root


class _OnModel(ScriptedAgent):
    """A scripted coding agent that was told its model, as the real adapters are."""

    def __init__(self, model: str, turns: list[dict[str, str | None]]) -> None:
        super().__init__(turns)
        self.model = model


def _still_wrong(n: int) -> dict[str, str | None]:
    return {"app.js": COUNT_BUG_JS + f"\n// try {n}\n"}


def _after_a_repair() -> ScriptedAgent:
    """Changes nothing on its first turn and fixes the bug on the next: only a repair turn fixes it."""
    return ScriptedAgent([{}, {"app.js": GOOD_JS}])


def _never() -> ScriptedAgent:
    return _OnModel(SMALL, [_still_wrong(n) for n in range(1, 6)])


async def _bench(fixtures: Path, make_agent: Any, **kwargs: Any) -> RepairReport:
    return await run_repair_bench(fixtures, make_agent, runner=fast_runner(), bugs=[BUG], **kwargs)


def test_the_tests_import_this_checkout() -> None:
    assert Path(contexer.__file__).resolve().is_relative_to(Path(__file__).resolve().parents[1])


# -- the four arms -------------------------------------------------------------------------------------


async def test_alone_is_one_coding_turn_and_a_fix_that_needs_a_repair_is_not_fixed(fixtures: Path) -> None:
    agents: list[ScriptedAgent] = []

    def make() -> ScriptedAgent:
        agents.append(_after_a_repair())
        return agents[-1]

    report = await _bench(fixtures, make, arm="alone")

    assert [(r.fixed, r.terminal, r.attempts, r.moves) for r in report.runs] == [(False, "failed_checks", 1, [])]
    assert len(agents[0].prompts) == 1 and "Acceptance checks" in agents[0].prompts[0]
    assert report.arm == "alone"
    assert report.arm_settings == {"max_repair_rounds": 0, "plan": False, "review": False, "crew": "off"}
    assert (report.score.fixed, report.score.first_try) == (0, 0)


async def test_alone_counts_a_first_turn_fix_as_fixed_on_the_first_try(fixtures: Path) -> None:
    report = await _bench(fixtures, lambda: ScriptedAgent([{"app.js": GOOD_JS}]), arm="alone")
    assert (report.score.fixed, report.score.first_try, report.score.attempts) == (1, 1, 1)


async def test_goal_is_one_turn_told_the_goal_in_words_and_none_of_the_checks(fixtures: Path) -> None:
    agents: list[ScriptedAgent] = []

    def make() -> ScriptedAgent:
        agents.append(ScriptedAgent([{"app.js": GOOD_JS}, {"app.js": GOOD_JS}]))
        return agents[-1]

    report = await _bench(fixtures, make, arm="goal")

    prompt = agents[0].prompts[0]
    assert len(agents[0].prompts) == 1
    assert "Users can add, complete and delete tasks, and the remaining count stays correct" in prompt
    assert "Acceptance checks" not in prompt and "expect:" not in prompt and "do:" not in prompt
    assert (report.score.fixed, report.score.first_try, report.score.attempts) == (1, 1, 1)
    assert report.arm == "goal" and report.rounds == 0
    assert report.arm_settings == {"max_repair_rounds": 0, "plan": False, "review": False, "crew": "off", "first_instruction": "goal"}


async def test_goal_is_scored_by_the_contract_it_was_never_shown(fixtures: Path) -> None:
    report = await _bench(fixtures, lambda: ScriptedAgent([{}]), arm="goal")
    assert [(r.fixed, r.terminal, r.attempts) for r in report.runs] == [(False, "failed_checks", 1)]


async def test_goal_takes_no_model_and_no_repair_only(fixtures: Path) -> None:
    with pytest.raises(ValueError, match="no model"):
        await _bench(fixtures, _after_a_repair, arm="goal", model=AgentScript())
    with pytest.raises(ValueError, match="repair-only"):
        await _bench(fixtures, _after_a_repair, arm="goal", repair_only=True)


def test_the_command_runs_the_goal_arm_without_asking_for_a_model(fixtures: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def not_asked(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("the goal arm must not ask for the model of Contexer's agents")

    monkeypatch.setattr("contexer.cli.run_cli.crew_model", not_asked)
    turns = tmp_path / "goal-turns.json"
    turns.write_text(json.dumps([{"app.js": GOOD_JS}]), encoding="utf-8")
    result = CliRunner().invoke(
        cli, ["bench", "--suite", "repair", "--fixtures", str(fixtures), "--agent", "scripted", "--model", str(turns), "--bug", BUG, "--arm", "goal"]
    )
    assert result.exit_code == 0, result.output
    assert "arm goal" in " ".join(re.sub(r"\x1b\[[0-9;]*m", "", result.output).split())


async def test_rules_repairs_and_fixes_what_alone_could_not(fixtures: Path) -> None:
    report = await _bench(fixtures, _after_a_repair, arm="rules")

    assert [(r.fixed, r.attempts, r.moves) for r in report.runs] == [(True, 2, ["repair_same_session"])]
    assert (report.score.fixed, report.score.first_try, report.score.after_repair) == (1, 0, 1)
    assert report.arm_settings == {"max_repair_rounds": 2, "plan": False, "review": False, "crew": "off"}


async def test_alone_and_rules_take_no_model_for_contexers_agents(fixtures: Path) -> None:
    for arm in ("alone", "rules"):
        with pytest.raises(ValueError, match="no model"):
            await _bench(fixtures, _after_a_repair, arm=arm, model=AgentScript())


async def test_agents_runs_the_planner_triage_the_diagnoser_and_the_review(fixtures: Path) -> None:
    crew = AgentScript()
    report = await _bench(fixtures, _after_a_repair, arm="agents", model=crew)

    assert [(r.fixed, r.attempts) for r in report.runs] == [(True, 2)]
    assert {"planner", "triage", "diagnoser", "reviewer"} <= set(crew.seen)
    assert report.arm_settings == {"max_repair_rounds": 2, "plan": True, "review": True, "crew": "on"}
    assert report.runs[0].tokens_in >= 0


async def test_agents_and_ladder_need_a_model_for_contexers_agents(fixtures: Path) -> None:
    with pytest.raises(ValueError, match="needs a model"):
        await _bench(fixtures, _after_a_repair, arm="agents")


async def test_ladder_fixes_on_the_second_model_and_records_the_switch(fixtures: Path) -> None:
    seconds: list[ScriptedAgent] = []

    def second() -> ScriptedAgent:
        seconds.append(_OnModel(LARGE, [{"app.js": GOOD_JS}]))
        return seconds[-1]

    report = await _bench(fixtures, _never, arm="ladder", model=AgentScript(), make_escalation=second, escalate_after=1)

    run = report.runs[0]
    assert (run.fixed, run.attempts, run.escalated_at) == (True, 3, 3)
    assert len(seconds) == 1 and len(seconds[0].prompts) == 1
    assert (report.score.switched, report.score.switched_fixed) == (1, 1)
    assert report.arm_settings == {"max_repair_rounds": 2, "plan": True, "review": True, "crew": "on", "escalate_after": 1}
    text = results_markdown(report)
    assert "Switched to the second model in 1 of 1 run(s); 1 of those ended fixed." in text


async def test_the_same_agent_never_fixes_under_agents(fixtures: Path) -> None:
    report = await _bench(fixtures, _never, arm="agents", model=AgentScript())
    assert (report.score.fixed, report.runs[0].escalated_at, report.score.switched) == (0, None, 0)


async def test_a_second_model_belongs_to_the_ladder_alone(fixtures: Path) -> None:
    with pytest.raises(ValueError, match="ladder"):
        await _bench(fixtures, _never, arm="agents", model=AgentScript(), make_escalation=lambda: _OnModel(LARGE, []))
    with pytest.raises(ValueError, match="second model"):
        await _bench(fixtures, _never, arm="ladder", model=AgentScript())


async def test_an_unknown_arm_is_refused(fixtures: Path) -> None:
    with pytest.raises(ValueError, match="arm"):
        await _bench(fixtures, _never, arm="loop")


# -- the default is today's run, and today's report --------------------------------------------------------

TODAYS_KEYS = {"suite", "agent", "crew_model", "repair_only", "rounds", "repeats", "sample", "cases", "runs", "score", "duration_seconds"}
TODAYS_RUN_KEYS = set(RepairRun.model_fields) - {"escalated_at"}
TODAYS_SCORE_KEYS = {"bugs", "fixed", "first_try", "after_repair", "attempts", "seconds", "cost_usd"}


async def test_without_an_arm_the_run_and_the_report_are_todays(fixtures: Path) -> None:
    report = await _bench(fixtures, _after_a_repair)

    assert [(r.fixed, r.attempts) for r in report.runs] == [(True, 2)]
    data = json.loads(report.to_json())
    assert set(data) == TODAYS_KEYS
    assert set(data["runs"][0]) == TODAYS_RUN_KEYS and set(data["score"]) == TODAYS_SCORE_KEYS
    assert "Arm" not in results_markdown(report)


async def test_with_an_arm_the_report_records_it(fixtures: Path) -> None:
    report = await _bench(fixtures, _after_a_repair, arm="rules")
    data = json.loads(report.to_json())
    assert data["arm"] == "rules" and data["arm_settings"]["crew"] == "off"
    assert "escalated_at" in data["runs"][0] and "switched" in data["score"]
    assert "Arm: rules" in results_markdown(report)


# -- the command -------------------------------------------------------------------------------------------


def _turns(tmp_path: Path, turns: list[dict[str, str]]) -> Path:
    path = tmp_path / "turns.json"
    path.write_text(json.dumps(turns), encoding="utf-8")
    return path


def _said(output: str) -> str:
    return " ".join(re.sub(r"\x1b\[[0-9;]*m", "", output).split())


def _repair(fixtures: Path, turns: Path, *args: str) -> list[str]:
    return ["bench", "--suite", "repair", "--fixtures", str(fixtures), "--agent", "scripted", "--model", str(turns), "--bug", BUG, *args]


def test_the_command_withholds_the_crew_model_from_rules(fixtures: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def not_asked(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("the rules arm must not build a model for Contexer's agents")

    monkeypatch.setattr("contexer.cli.run_cli.crew_model", not_asked)
    out = tmp_path / "rules.json"
    result = CliRunner().invoke(cli, _repair(fixtures, _turns(tmp_path, [{}, {"app.js": GOOD_JS}]), "--arm", "rules", "--out", str(out)))
    assert result.exit_code == 0, result.output
    data = json.loads(out.read_text(encoding="utf-8"))
    assert (data["arm"], data["crew_model"], data["coding_model"], data["score"]["fixed"]) == ("rules", "", str(tmp_path / "turns.json"), 1)


@pytest.mark.parametrize(
    ("args", "words"),
    [
        (["--arm", "loop"], "--arm"),
        (["--escalate-model", "big"], "--escalate-model"),
        (["--escalate-after", "1"], "--escalate-after"),
        (["--arm", "ladder"], "--escalate-model"),
        (["--arm", "alone", "--repair-only"], "--repair-only"),
        (["--arm", "agents"], "model"),
    ],
)
def test_the_command_refuses_an_arm_that_cannot_run(
    fixtures: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, args: list[str], words: str
) -> None:
    monkeypatch.setattr("contexer.cli.run_cli.crew_model", lambda *_a, **_k: None)
    result = CliRunner().invoke(cli, _repair(fixtures, _turns(tmp_path, [{"app.js": GOOD_JS}]), *args))
    assert result.exit_code == 2, result.output
    assert words in _said(result.output)


def test_the_ladder_is_refused_when_the_product_would_refuse_the_second_model(
    fixtures: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("contexer.cli.run_cli.crew_model", lambda *_a, **_k: AgentScript())
    result = CliRunner().invoke(cli, _repair(fixtures, _turns(tmp_path, [{"app.js": GOOD_JS}]), "--arm", "ladder", "--escalate-model", "big"))
    assert result.exit_code == 2, result.output
    assert "does not choose the model" in _said(result.output)  # escalation_agent's own refusal


# -- comparing two arms -------------------------------------------------------------------------------------


def _report(arm: str, fixed: list[bool], attempts: list[int], cases: list[str], **extra: Any) -> RepairReport:
    runs = [
        RepairRun(app=c.split("/")[0], bug=c.split("/")[1], fixed=f, attempts=a, duration_seconds=10.0 * a, tokens_in=100 * a)
        for c, f, a in zip(cases, fixed, attempts, strict=True)
    ]
    score = RepairScore(bugs=len(runs), fixed=sum(fixed), first_try=sum(f and a == 1 for f, a in zip(fixed, attempts, strict=True)))
    return RepairReport(
        agent=f"opencode ({SMALL})", coding_model=SMALL, arm=arm, sample=len(cases), cases=cases, runs=runs, score=score, **extra
    )


CASES = ["todo/a", "todo/b", "todo/c", "todo/d"]


def test_compare_prints_the_difference_between_two_arms_of_the_same_sample(fixtures: Path, tmp_path: Path) -> None:
    alone, ladder = tmp_path / "alone.json", tmp_path / "ladder.json"
    alone.write_text(_report("alone", [True, False, False, False], [1, 1, 1, 1], CASES).to_json(), encoding="utf-8")
    ladder.write_text(
        _report("ladder", [True, True, True, False], [1, 2, 3, 3], CASES, escalate_model=LARGE).to_json(), encoding="utf-8"
    )

    result = CliRunner().invoke(cli, ["bench", "--suite", "repair", "--fixtures", str(fixtures), "--compare", str(alone), "--compare", str(ladder)])

    assert result.exit_code == 0, result.output
    said = _said(result.output)
    assert f"ladder, coding model {SMALL}, second model {LARGE}" in said
    assert f"alone, coding model {SMALL}" in said
    assert "seeded bugs fixed 3/4" in said and "was 1/4" in said and "95% interval for the difference" in said
    assert "attempts per run 2.25; was 1.00" in said
    assert "seconds per run 22.5; was 10.0" in said
    assert "input tokens of Contexer's agents" in said


def test_compare_refuses_two_reports_of_different_cases(fixtures: Path, tmp_path: Path) -> None:
    a, b = tmp_path / "a.json", tmp_path / "b.json"
    a.write_text(_report("rules", [True, True], [2, 2], CASES[:2]).to_json(), encoding="utf-8")
    b.write_text(_report("agents", [True, True], [2, 2], CASES[2:]).to_json(), encoding="utf-8")

    result = CliRunner().invoke(cli, ["bench", "--suite", "repair", "--fixtures", str(fixtures), "--compare", str(a), "--compare", str(b)])

    said = _said(result.output)
    assert "not compared" in said and "different cases" in said
    assert "difference" not in said


def test_a_run_compared_with_an_earlier_arm_names_both(fixtures: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("contexer.cli.run_cli.crew_model", lambda *_a, **_k: None)
    earlier = tmp_path / "alone.json"
    turns = _turns(tmp_path, [{}, {"app.js": GOOD_JS}])
    first = CliRunner().invoke(cli, _repair(fixtures, turns, "--arm", "alone", "--out", str(earlier)))
    assert first.exit_code == 0, first.output

    result = CliRunner().invoke(cli, _repair(fixtures, turns, "--arm", "rules", "--compare", str(earlier)))

    assert result.exit_code == 0, result.output
    said = _said(result.output)
    assert "This run: rules" in said and "That report: alone" in said
    assert "seeded bugs fixed 1/1" in said and "was 0/1" in said
