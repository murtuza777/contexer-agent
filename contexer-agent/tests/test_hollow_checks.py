"""A check that observes nothing of what it describes is not a check, and a goal no check tests starts no run.

Seen in a real run: the goal was about the repository (remove committed secrets from git history,
rotate them, add secret scanning), no app could be started in the folder, and the Intent agent returned
three checks whose descriptions named those three things and whose executable part was the same page
load. They were shown, approved, and a coding turn was paid for. With an app running, a turn that
changed nothing would have ended "3 of 3 checks proven".

Code now decides what a hollow check is (``contract/coverage.py: hollow_checks``). A hollow check goes
back to the Intent agent once, and what is still hollow is listed apart as not checked. When nothing
is left that tests the goal, nothing is run.
"""

from __future__ import annotations

import io
import json
import re
from pathlib import Path
from typing import Any

import pytest
from rich.console import Console
from typer.testing import CliRunner

from contexer.cli import app as cli
from contexer.cli import gate_cli, run_cli
from contexer.cli.gate_cli import print_checklist
from contexer.contract import Contract, ContractStore
from contexer.contract.coverage import hollow_checks
from contexer.contract.models import Unobservable
from contexer.controller import RunSettings
from contexer.controller.models import RunOutcome
from contexer.crew.intent import intent_prompt, run_intent
from contexer.demo import create_demo_project
from contexer.github.handoff import pull_request_body
from contexer.github.issues import draft_comment
from contexer.graph import GraphController
from contexer.verification.checks import Check
from tests.fakes import AgentScript, ScriptedChatModel, submit
from tests.loop_helpers import (
    BROKEN_JS,
    CONTRACT_ID,
    FIXTURE,
    GOOD_JS,
    RecordingAgent,
    contract_checks,
    copy_todo,
    fast_runner,
)

# The run of 2026-12-05: the goal, and the three checks the Intent agent returned for it.
GOAL = "Remove the committed secrets from git history, rotate the ones that are real, and add secret scanning"
HISTORY = "Repository history no longer contains the exposed credentials, cookie, or API key values."
ROTATED = "Previously committed live credentials or tokens are rotated so the old values are no longer usable."
SCANNING = "The repository includes automated secret scanning to detect future committed secrets."
LOADS: dict[str, Any] = {"steps": [{"action": "goto", "value": "/"}], "expect": [{"kind": "no_errors"}]}
SMOKE = "The app loads without uncaught exceptions or console errors"
HEADING: dict[str, Any] = {"steps": [], "expect": [{"kind": "visible", "target": {"role": "heading", "name": "Todo"}}]}


def _draft(check_id: str, description: str, check: dict[str, Any]) -> dict[str, Any]:
    return {"id": check_id, "description": description, "check": check}


def _the_three() -> list[dict[str, Any]]:
    return [_draft("history-clean", HISTORY, LOADS), _draft("secrets-rotated", ROTATED, LOADS), _draft("scanning-added", SCANNING, LOADS)]


def _hollow(*described: tuple[str, dict[str, Any] | None]) -> list[int]:
    return sorted(hollow_checks([(text, Check.model_validate(raw) if raw is not None else None) for text, raw in described]))


def _plain(text: str) -> str:
    return " ".join(re.sub(r"\x1b\[[0-9;]*m", "", text).replace("│", " ").split())


# -- code decides what a hollow check is ---------------------------------------------------------------


def test_the_three_checks_of_the_real_run_are_all_hollow() -> None:
    assert _hollow((HISTORY, LOADS), (ROTATED, LOADS), (SCANNING, LOADS)) == [0, 1, 2]


def test_only_a_bare_page_load_that_expects_no_errors_can_be_hollow() -> None:
    # Until the review of 0.9.1 this was hollow "whatever its steps are". A click the page must be able to take
    # observes that the flow raises no error: a real check (tests/test_hollow_false_positives.py).
    clicks = {"steps": [{"action": "click", "target": {"role": "button", "name": "Rotate"}}], "expect": [{"kind": "no_errors"}]}
    assert _hollow(("Rotating a key stores the new one", clicks), ("The heading says Todo", HEADING)) == []
    assert _hollow(("Rotating a key stores the new one", LOADS), ("The heading says Todo", HEADING)) == [0]


@pytest.mark.parametrize(
    "description",
    [
        SMOKE,
        "No errors",
        "The app loads",
        "The page renders",
        "Completing a task throws nothing",
        "The settings page does not crash",
        "Opening the page raises no exception",
    ],
)
def test_a_smoke_check_whose_description_says_that_it_checks_for_errors_is_honest(description: str) -> None:
    assert _hollow((description, LOADS)) == []
    assert _hollow((description, LOADS), ("The heading says Todo", HEADING)) == []


def test_one_page_load_is_one_smoke_check_whatever_the_others_are_called() -> None:
    # Smoke checks of different pages are all honest.
    settings = {"steps": [{"action": "goto", "value": "/settings"}], "expect": [{"kind": "no_errors"}]}
    assert _hollow(("The home page loads without errors", LOADS), ("The settings page loads without errors", settings)) == []
    # The same page load under descriptions reworded to name errors. Until the review of 0.9.1 the first of them
    # was kept as the smoke check; now none is, because each still claims something that is not about the page loading.
    reworded = [(f"{claim} The page shows no errors.", LOADS) for claim in (HISTORY, ROTATED, SCANNING)]
    assert _hollow(*reworded) == [0, 1, 2]
    assert _hollow((SMOKE, LOADS), *reworded) == [1, 2, 3]
    assert _hollow((SMOKE, LOADS), (f"  {SMOKE.upper()} ", LOADS)) == []  # said twice, not two claims


def test_one_observation_under_several_descriptions_proves_none_of_them() -> None:
    # A real expectation, but the same one for three different claims: code cannot say which it proves.
    assert _hollow((HISTORY, HEADING), (ROTATED, HEADING), (SCANNING, HEADING)) == [0, 1, 2]
    # The honest smoke check beside them is not part of the comparison, and stays.
    assert _hollow((SMOKE, LOADS), (HISTORY, HEADING), (ROTATED, HEADING)) == [1, 2]
    # A criterion a person judges has no check: it claims no proof, and is never hollow.
    assert _hollow((HISTORY, HEADING), (ROTATED, HEADING), ("Looks modern", None)) == [0, 1]


def test_checks_that_differ_or_say_the_same_thing_are_not_hollow() -> None:
    other = {"steps": [], "expect": [{"kind": "visible", "target": {"test_id": "remaining-count"}}]}
    assert _hollow(("The heading says Todo", HEADING), ("The count is shown", other)) == []
    assert _hollow(("The heading says Todo", HEADING), ("the heading  says todo", HEADING)) == []  # said twice, not two claims
    assert _hollow(("The heading says Todo", HEADING)) == []  # one check has nothing to be the same as
    signed_out = {**HEADING, "login": False}
    assert _hollow(("Visitors see the heading", signed_out), ("Members see the heading", HEADING)) == []
    # Two behaviours of one flow, drafted with the same steps and expectation: the flow acts on the page and observes both.
    adds = {
        "steps": [
            {"action": "fill", "target": {"placeholder": "What needs doing?"}, "value": "Buy milk"},
            {"action": "click", "target": {"role": "button", "name": "Add"}},
        ],
        "expect": [{"kind": "visible", "target": {"text": "Buy milk"}}],
    }
    assert _hollow(("Adding a task shows it", adds), ("Clicking Add works", adds)) == []


def test_no_check_of_the_benchmark_apps_is_hollow() -> None:
    contracts = sorted(FIXTURE.parent.glob("*/app/.contexer/contracts/*.json"))
    assert len(contracts) >= 7
    for path in contracts:
        contract = Contract.model_validate(json.loads(path.read_text(encoding="utf-8")))
        assert contract.hollow_criteria() == [], path
        assert contract.nothing_tests_the_goal() is False


# -- the Intent agent is told once, and code judges what comes back ------------------------------------


@pytest.mark.anyio
async def test_hollow_checks_go_back_once_and_what_is_still_hollow_is_listed_apart(tmp_path: Path) -> None:
    model = ScriptedChatModel(submit(behaviours=["Secrets are gone"], checks=_the_three()), submit(checks=_the_three()))
    result = await run_intent(GOAL, model, run_dir=tmp_path)

    assert result.checks == [] and result.dropped == []
    assert [u.description for u in result.unobservable] == [HISTORY, ROTATED, SCANNING]
    assert len(model.seen) == 2  # the draft, and one round to put it right: no third
    sent_back = str(model.seen[1][1].content)
    for check_id in ("history-clean", "secrets-rotated", "scanning-added"):
        assert f"- {check_id}:" in sent_back
    assert "no_errors" in sent_back and "leave" in sent_back and "nothing in the app shows it" in sent_back


@pytest.mark.anyio
async def test_a_check_the_agent_makes_real_is_kept_and_the_ones_it_leaves_out_are_listed(tmp_path: Path) -> None:
    shows = {"steps": [{"action": "goto", "value": "/security"}], "expect": [{"kind": "visible", "target": {"text": "Secret scanning is on"}}]}
    model = ScriptedChatModel(
        submit(behaviours=["Secrets are gone"], checks=_the_three()),
        submit(checks=[_draft("scanning-added", "The Security page says that secret scanning is on", shows)]),
    )
    result = await run_intent(GOAL, model, run_dir=tmp_path)

    assert [c.id for c in result.checks] == ["scanning-added"]
    assert [u.description for u in result.unobservable] == [HISTORY, ROTATED]


@pytest.mark.anyio
async def test_what_the_agent_itself_says_cannot_be_checked_is_listed_and_costs_no_round(tmp_path: Path) -> None:
    model = ScriptedChatModel(
        submit(
            behaviours=["The heading says Todo"],
            checks=[_draft("heading", "The heading says Todo", HEADING)],
            not_checkable=["  The old credentials are\n rotated.", ""],
        )
    )
    result = await run_intent(f"{GOAL}, and the heading says Todo", model, run_dir=tmp_path)

    assert len(model.seen) == 1
    assert [c.id for c in result.checks] == ["heading"]
    assert [u.description for u in result.unobservable] == ["The old credentials are rotated."]


@pytest.mark.anyio
async def test_a_round_that_fails_leaves_the_hollow_checks_out_and_named(tmp_path: Path) -> None:
    real = _draft("heading", "The heading says Todo", HEADING)
    model = ScriptedChatModel(submit(behaviours=["x"], checks=[real, *_the_three()[:1]]), RuntimeError("no answer"))
    result = await run_intent(GOAL, model, run_dir=tmp_path, max_steps=1)

    assert [c.id for c in result.checks] == ["heading"]
    assert [u.description for u in result.unobservable] == [HISTORY]


def test_the_intent_agents_prompt_says_a_check_must_observe_what_it_describes() -> None:
    prompt = intent_prompt()
    assert "not_checkable" in prompt and "observe" in prompt and "git history" in prompt


# -- kept with the contract, and said wherever the checks are read -------------------------------------


def _criterion(check_id: str, description: str, check: dict[str, Any]) -> dict[str, Any]:
    return {"id": check_id, "description": description, "verification_method": "interactive_test", "check": check}


def _hollow_contract(contract_id: str = "secrets") -> Contract:
    criteria = [_criterion(d["id"], d["description"], d["check"]) for d in _the_three()]
    return Contract.model_validate({"id": contract_id, "goal": GOAL, "criteria": criteria})


def test_a_contract_with_nothing_set_aside_is_the_file_and_the_hash_it_always_was() -> None:
    plain = Contract.model_validate({"id": "heading", "goal": "g", "criteria": [_criterion("heading", "The heading says Todo", HEADING)]})
    assert "unobservable" not in plain.to_file_dict()
    named = plain.model_copy(update={"unobservable": [Unobservable(description=SCANNING)]})
    named = Contract.model_validate(named.to_file_dict())  # and it reads back from the file
    assert named.to_file_dict()["unobservable"] == [{"description": SCANNING}]
    assert named.content_hash() != plain.content_hash()  # an approval covers what the checks leave out
    assert named.unobservable_lines() == [SCANNING] and named.nothing_tests_the_goal() is False


def test_a_contract_written_by_hand_is_judged_by_the_same_rule() -> None:
    mixed = Contract.model_validate(
        {
            "id": "mixed",
            "goal": GOAL,
            "criteria": [
                _criterion("heading", "The heading says Todo", HEADING),
                _criterion("scanning-added", SCANNING, LOADS),
                _criterion("loads-clean", SMOKE, LOADS),
            ],
        }
    )
    assert [c.id for c in mixed.hollow_criteria()] == ["scanning-added"]
    assert mixed.unobservable_lines() == [SCANNING]
    assert mixed.nothing_tests_the_goal() is False  # the heading is a real check

    # With only the smoke check left beside a hollow one, nothing tests the goal.
    only_smoke = Contract.model_validate({**mixed.to_file_dict(), "criteria": mixed.to_file_dict()["criteria"][1:]})
    assert only_smoke.nothing_tests_the_goal() is True
    assert _hollow_contract().nothing_tests_the_goal() is True
    assert _hollow_contract().unobservable_lines() == [HISTORY, ROTATED, SCANNING]
    # A goal that is about the page loading clean is tested by its smoke check: nothing was set aside.
    smoke_goal = Contract.model_validate({"id": "s", "goal": "Fix the console error", "criteria": [_criterion("loads-clean", SMOKE, LOADS)]})
    assert smoke_goal.nothing_tests_the_goal() is False and smoke_goal.unobservable_lines() == []


def test_the_checklist_the_pull_request_and_the_issue_comment_list_what_is_not_checked() -> None:
    contract = Contract.model_validate(
        {"id": "mixed", "goal": GOAL, "criteria": [_criterion("heading", "The heading says Todo", HEADING)], "unobservable": [{"description": SCANNING}]}
    )
    out = io.StringIO()
    print_checklist(Console(file=out, width=200), contract)
    shown = _plain(out.getvalue())
    assert "Not checked: nothing in the app shows this" in shown and SCANNING in shown

    outcome = RunOutcome(run_id="r1", contract_id=contract.id, agent="scripted", terminal="succeeded", reason="Every check proven in the browser.")
    body = pull_request_body(outcome, contract)
    assert "1 part of the goal is not checked: nothing in the app shows it." in body and f"- {SCANNING}" in body
    assert body.index("is not checked") < body.index("### Goal")
    comment = draft_comment(contract, None)
    assert "Not checked: nothing in the app shows this" in comment and f"- {SCANNING}" in comment

    plain = contract.model_copy(update={"unobservable": []})
    assert "not checked" not in (pull_request_body(outcome, plain) + draft_comment(plain, None)).lower()


# -- `contexer run` with a goal -----------------------------------------------------------------------------


@pytest.fixture
def crew(monkeypatch: pytest.MonkeyPatch) -> Any:
    """`crew(model)` makes the run use ``model`` for Contexer's own agents; without it there is none."""
    monkeypatch.delenv("CONTEXER_ENGINE", raising=False)
    monkeypatch.setattr(run_cli, "compiler_llm", lambda *_a, **_k: None)
    monkeypatch.setattr(run_cli, "is_interactive", lambda: True)

    def install(model: Any) -> Any:
        monkeypatch.setattr(run_cli, "crew_model", lambda *_a, **_k: model)
        return model

    install(None)
    return install


def _todo(tmp_path: Path) -> Path:
    project = copy_todo(tmp_path)
    (project / ".contexer" / "contracts" / f"{CONTRACT_ID}.json").unlink()  # nothing says what done means yet
    return project


def _run(project: Path, tmp_path: Path, *args: str, turn: str = GOOD_JS, input: str | None = None) -> Any:
    turns = tmp_path / "turns.json"
    turns.write_text(json.dumps([{"app.js": turn}]), encoding="utf-8")
    return CliRunner().invoke(cli, ["run", "--dir", str(project), "--agent", "scripted", "--model", str(turns), *args], input=input)


def _latest(project: Path) -> dict[str, Any]:
    runs = [p for p in (project / ".contexer" / "runs").iterdir() if (p / "run.json").is_file()]
    return json.loads((max(runs, key=lambda p: p.stat().st_mtime_ns) / "run.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("second", ["the same three", "nothing", "a smoke check", "reworded"])
def test_the_goal_of_the_real_run_ends_before_approval_and_before_any_coding_turn(tmp_path: Path, crew: Any, second: str) -> None:
    project = _todo(tmp_path)
    # What the Intent agent answers when it is told: the same again, nothing, one of them as an honest smoke check,
    # or all three with "without errors" added so that each reads like one.
    reworded = [_draft(d["id"], f"{d['description'].rstrip('.')}, without errors.", LOADS) for d in _the_three()]
    again = {"the same three": _the_three(), "nothing": [], "a smoke check": [_draft("history-clean", SMOKE, LOADS)], "reworded": reworded}[second]
    model = crew(AgentScript(intent=[submit(behaviours=["Secrets are gone"], checks=_the_three()), submit(checks=again)]))

    result = _run(project, tmp_path, GOAL, "--yes", turn=BROKEN_JS)
    out = _plain(result.output)

    assert result.exit_code == 2, result.output
    assert "Needs human" in out and "about something a browser check cannot observe" in out
    listed = [HISTORY, ROTATED, SCANNING] if second in ("the same three", "nothing") else [ROTATED, SCANNING]
    for part in listed:
        assert part.rstrip(".") in out
    assert "Nothing was built and nothing was spent on the coding agent" in out
    assert "State the goal as something visible in the app" in out and "do this work without Contexer" in out
    # Never offered for approval, and no coding turn: the project is as it was.
    assert "Approved" not in out and "Approve these checks" not in out
    run = _latest(project)
    assert run["terminal"] == "needs_human" and run["attempts"] == []
    assert (project / "app.js").read_text(encoding="utf-8") == GOOD_JS
    assert ContractStore(project).list() == []  # nothing was saved that could be approved later
    assert len(model.seen["intent"]) == 2 and "planner" not in model.seen


def test_two_real_checks_and_a_hollow_one_go_on_with_two_and_the_third_is_named_to_the_end(tmp_path: Path, crew: Any) -> None:
    project = _todo(tmp_path)
    real = contract_checks()[:2]
    model = crew(
        AgentScript(intent=[submit(behaviours=["Tasks can be added"], checks=[*real, _draft("scanning-added", SCANNING, LOADS)]), submit(checks=[])])
    )

    result = _run(project, tmp_path, f"{GOAL}; tasks can be added", "--yes")
    out = _plain(result.output)

    assert result.exit_code == 0, result.output
    # On the checklist, apart from the checks, before the approval.
    assert "Not checked: nothing in the app shows this" in out and SCANNING in out
    assert out.index("Not checked: nothing in the app shows this") < out.index("Approved")
    assert "scanning-added" not in out  # it is not offered as a check
    [stored] = ContractStore(project).list()
    assert stored.status == "approved" and [c.id for c in stored.criteria] == [c["id"] for c in real]
    assert [u.description for u in stored.unobservable] == [SCANNING]
    # The run's last line is not a bare "proven", and run.json carries the list.
    assert "Succeeded" in out and "1 part of the goal is not checked: nothing in the app shows it." in out
    run = _latest(project)
    assert run["unobservable"] == [SCANNING] and "is not checked" in run["reason"]
    assert len(model.seen["intent"]) == 2


def test_a_goal_about_the_page_loading_clean_runs_on_its_one_honest_smoke_check(tmp_path: Path, crew: Any) -> None:
    project = _todo(tmp_path)
    model = crew(AgentScript(intent=[submit(behaviours=["The app loads clean"], checks=[_draft("loads-clean", SMOKE, LOADS)])]))

    result = _run(project, tmp_path, "The app loads without console errors", "--yes")
    out = _plain(result.output)

    assert result.exit_code == 0, result.output
    assert "Not checked" not in out and "is not checked" not in out
    assert len(model.seen["intent"]) == 1  # an honest smoke check is not sent back
    [stored] = ContractStore(project).list()
    assert [c.id for c in stored.criteria] == ["loads-clean"] and stored.unobservable == []
    assert _latest(project)["terminal"] == "succeeded"


def test_a_correction_keeps_what_was_set_aside_on_the_checklist(tmp_path: Path, crew: Any) -> None:
    project = _todo(tmp_path)
    real = contract_checks()[:2]
    crew(
        AgentScript(
            intent=[
                submit(behaviours=["Tasks can be added"], checks=[*real, _draft("scanning-added", SCANNING, LOADS)]),
                submit(checks=[]),
                submit(behaviours=["The heading says Todo"], checks=[_draft("heading", "The heading says Todo", HEADING)]),
            ]
        )
    )
    result = _run(project, tmp_path, f"{GOAL}; tasks can be added", input="The heading must say Todo.\ny\n")
    out = _plain(result.output)

    assert result.exit_code == 0, result.output
    assert out.count("Not checked: nothing in the app shows this") == 2  # on the first checklist, and on the redrafted one
    [stored] = ContractStore(project).list()
    assert [u.description for u in stored.unobservable] == [SCANNING] and "heading" in [c.id for c in stored.criteria]


# -- a contract that was written or approved earlier ----------------------------------------------------


def test_a_contract_whose_checks_are_all_hollow_starts_no_run_even_when_it_is_approved(tmp_path: Path, crew: Any) -> None:
    project = _todo(tmp_path)
    store = ContractStore(project)
    store.save(_hollow_contract())
    store.approve("secrets", by="someone")

    result = _run(project, tmp_path, "--contract", "secrets", turn=BROKEN_JS)
    out = _plain(result.output)

    assert result.exit_code == 2, result.output
    assert "Not started" in out and "about something a browser check cannot observe" in out and HISTORY.rstrip(".") in out
    assert "do this work without Contexer" in out
    assert not (project / ".contexer" / "runs").exists() and (project / "app.js").read_text(encoding="utf-8") == GOOD_JS


@pytest.mark.anyio
async def test_the_run_loop_refuses_such_a_contract_whoever_hands_it_over(tmp_path: Path) -> None:
    # The command line refuses first. This is the same rule where every run passes: an issue's build, or a caller of the loop.
    project = _todo(tmp_path)
    contract = _hollow_contract().approved_by("someone")
    agent = RecordingAgent([{"app.js": BROKEN_JS}])
    outcome = await GraphController(project, agent, RunSettings(), runner=fast_runner()).run(contract)

    assert outcome.terminal == "needs_human" and agent.prompts == [] and outcome.attempts == []
    assert "about something a browser check cannot observe" in outcome.reason
    assert "Nothing was built and nothing was spent on the coding agent" in outcome.reason
    assert "No app could be started" not in outcome.reason  # none was tried: that is said only when one was


# -- no app that starts ------------------------------------------------------------------------------------


def _empty(tmp_path: Path) -> Path:
    project = tmp_path / "above-the-app"
    project.mkdir()
    (project / "notes.txt").write_text("the app is one folder down\n", encoding="utf-8")
    return project


@pytest.mark.anyio
async def test_with_no_app_that_starts_the_goal_of_the_real_run_stops_and_says_how_to_start_one(tmp_path: Path) -> None:
    project = _empty(tmp_path)
    asked: list[dict[str, Any]] = []
    model = AgentScript(intent=[submit(behaviours=["Secrets are gone"], checks=_the_three()), submit(checks=_the_three())])
    agent = RecordingAgent([{"app.js": BROKEN_JS}])
    controller = GraphController(
        project, agent, RunSettings(), runner=fast_runner(), model=model, ask=lambda request: asked.append(request) or {"approve": True}
    )
    outcome = await controller.run_goal(GOAL)

    assert outcome.terminal == "needs_human" and outcome.exit_code == 2
    assert asked == [] and agent.prompts == [] and outcome.attempts == []
    reason = outcome.reason
    assert "about something a browser check cannot observe" in reason
    assert "Nothing was built and nothing was spent on the coding agent" in reason
    # Checks drafted from the goal alone could not have been replayed here, and the reason says what to do about that.
    assert "Don't know how to start 'above-the-app'" in reason and "could not have been replayed" in reason
    assert "[app] start" in reason and "contexer.toml" in reason and "in the app's folder" in reason
    assert "planner" not in model.seen


@pytest.mark.anyio
async def test_an_app_the_first_turn_will_create_is_still_drafted_for_and_the_approval_says_nothing_runs(tmp_path: Path) -> None:
    project = _empty(tmp_path)
    asked: list[dict[str, Any]] = []
    model = AgentScript(intent=[submit(behaviours=["Tasks can be added"], checks=contract_checks())])
    controller = GraphController(
        project, RecordingAgent([]), RunSettings(), runner=fast_runner(), model=model, ask=lambda request: asked.append(request) or {"approve": False}
    )
    outcome = await controller.run_goal("A todo list: add tasks and see how many are left")

    assert outcome.terminal == "needs_human" and "not approved" in outcome.reason
    [request] = asked  # real checks for an app that does not exist yet are offered, as before
    assert len(model.seen["intent"]) == 1
    assert "Don't know how to start 'above-the-app'" in request["no_app"]
    assert "[app] start" in request["no_app"] and "in the app's folder" in request["no_app"]


def test_the_checklist_of_a_run_with_no_app_says_so_before_the_question(tmp_path: Path, crew: Any) -> None:
    project = _empty(tmp_path)
    crew(AgentScript(intent=[submit(behaviours=["Tasks can be added"], checks=contract_checks())]))

    result = _run(project, tmp_path, "A todo list: add tasks and see how many are left", input="n\n")
    out = _plain(result.output)

    assert result.exit_code == 2, result.output
    assert "No app could be started here" in out and "[app] start" in out
    assert out.index("No app could be started here") < out.index("Approve these checks")
    assert _latest(project)["attempts"] == []


# -- the older drafting path: `contexer contract draft`, and a run with no model for its own agents -----


def _reply(*criteria: dict[str, Any]) -> str:
    return json.dumps({"summary": "secrets", "acceptance_criteria": list(criteria)})


def test_contract_draft_saves_nothing_for_a_goal_no_check_tests(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_llm: Any) -> None:
    project = _todo(tmp_path)
    monkeypatch.setattr(gate_cli, "compiler_llm", lambda *_a, **_k: fake_llm(_reply(*_the_three())))

    result = CliRunner().invoke(cli, ["contract", "draft", GOAL, "--dir", str(project), "--id", "secrets"])
    out = _plain(result.output)

    assert result.exit_code == 2, result.output
    assert "about something a browser check cannot observe" in out and "No contract was saved" in out
    for part in (HISTORY, ROTATED, SCANNING):
        assert part.rstrip(".") in out
    assert "do this work without Contexer" in out
    assert ContractStore(project).list() == []


def test_contract_draft_keeps_the_real_checks_and_lists_the_hollow_one_apart(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_llm: Any) -> None:
    project = _todo(tmp_path)
    reply = _reply(_draft("heading", "The heading says Todo", HEADING), _draft("scanning-added", SCANNING, LOADS))
    monkeypatch.setattr(gate_cli, "compiler_llm", lambda *_a, **_k: fake_llm(reply))

    result = CliRunner().invoke(cli, ["contract", "draft", GOAL, "--dir", str(project), "--id", "secrets"])
    out = _plain(result.output)

    assert result.exit_code == 0, result.output
    assert "Not checked: nothing in the app shows this" in out and SCANNING in out
    stored = ContractStore(project).load("secrets")
    assert "scanning-added" not in [c.id for c in stored.criteria] and "heading" in [c.id for c in stored.criteria]
    assert stored.unobservable_lines() == [SCANNING]


def test_verify_goal_is_not_a_pass_for_a_goal_no_check_tests_and_saves_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_llm: Any) -> None:
    """The same rule in `contexer verify GOAL` (REL-29): the one page load left would have read "PASS: 1 verified"."""
    project = _todo(tmp_path)
    monkeypatch.setattr(gate_cli, "compiler_llm", lambda *_a, **_k: fake_llm(_reply(*_the_three())))

    result = CliRunner().invoke(cli, ["verify", GOAL, "--dir", str(project)])
    out = _plain(result.output)

    assert result.exit_code == 2, result.output
    assert "NEEDS ACTION" in out and "PASS" not in out
    assert "about something a browser check cannot observe" in out and HISTORY.rstrip(".") in out
    assert "do this work without Contexer" in out and "contexer contract approve" not in out
    assert ContractStore(project).list() == []


def test_a_run_with_no_model_for_its_own_agents_refuses_the_same_goal_before_approval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, crew: Any, fake_llm: Any
) -> None:
    project = _todo(tmp_path)
    monkeypatch.setattr(run_cli, "compiler_llm", lambda *_a, **_k: fake_llm(_reply(*_the_three())))

    result = _run(project, tmp_path, GOAL, "--yes", turn=BROKEN_JS)
    out = _plain(result.output)

    assert result.exit_code == 2, result.output
    assert "Not started" in out and "about something a browser check cannot observe" in out
    assert "Approved" not in out and ContractStore(project).list() == []
    assert (project / "app.js").read_text(encoding="utf-8") == GOOD_JS


# -- `contexer test` ----------------------------------------------------------------------------------------


def test_contexer_test_does_not_start_the_tester_for_a_goal_no_check_tests(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    demo = create_demo_project(tmp_path / "demo")
    # No Tester reply is scripted: a Tester call would fail the test.
    model = AgentScript(tester=[], intent=[submit(behaviours=["Secrets are gone"], checks=_the_three()), submit(checks=[])])
    monkeypatch.setattr("contexer.cli.test_cli.build_model", lambda *_a, **_k: model)

    result = CliRunner().invoke(cli, ["test", GOAL, "--dir", str(demo), "--yes"])
    out = _plain(result.output)

    assert result.exit_code == 2, result.output
    assert "Could not test" in out and "about something a browser check cannot observe" in out
    assert "The tester was not started" in out and HISTORY.rstrip(".") in out
    assert "tester" not in model.seen
    [folder] = (demo / ".contexer" / "runs").iterdir()
    data = json.loads((folder / "result.json").read_text(encoding="utf-8"))
    assert data["outcome"] == "could_not_test" and data["unobservable"] == [HISTORY, ROTATED, SCANNING]
