"""The hollow-check rule never stops or mislabels a check that really exercises the app.

A review of the first version of the rule (``tests/test_hollow_checks.py``) found four ways it stopped
legitimate runs. Each case here is the reviewer's:

1. a crash the Tester found and ``contexer test --save`` kept (steps, then ``no_errors``) was refused by
   ``contexer run --contract``, or listed as "not checked" while it was replayed;
2. a crash-fix check with real steps counted as nothing once one part of the goal was set aside;
3. a goal about the page loading clean was refused when it was drafted as two smoke checks of one load;
4. the word list called honest smoke checks hollow ("The dashboard works", "No TypeError on the home
   page") and kept the original bug reworded ("The API key is rotated and the app loads").
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from contexer.browser.freeze import Confirmed, ReplayReport, draft_contract, freeze
from contexer.cli import app as cli
from contexer.cli import gate_cli, run_cli
from contexer.contract import Contract, ContractStore
from contexer.contract.coverage import hollow_checks, observes_nothing, repeated_smoke_checks
from contexer.contract.models import Unobservable
from contexer.crew.intent import run_intent
from contexer.crew.tester import Finding
from contexer.verification.checks import Check
from tests.fakes import AgentScript, ScriptedChatModel, submit
from tests.loop_helpers import CONTRACT_ID, GOOD_JS, copy_todo

NO_ERRORS: dict[str, Any] = {"kind": "no_errors"}
LOADS: dict[str, Any] = {"steps": [{"action": "goto", "value": "/"}], "expect": [NO_ERRORS]}
# The reviewer's crash: open the settings, leave the name empty, save. It expects only that nothing was raised.
SAVE: dict[str, Any] = {
    "steps": [
        {"action": "goto", "value": "/settings"},
        {"action": "fill", "target": {"label": "Name"}, "value": ""},
        {"action": "click", "target": {"role": "button", "name": "Save"}},
    ],
    "expect": [NO_ERRORS],
}
# The same kind of check on the todo fixture, so that a run can replay it.
ADD: dict[str, Any] = {
    "steps": [
        {"action": "fill", "target": {"placeholder": "What needs doing?"}, "value": "Buy milk"},
        {"action": "click", "target": {"role": "button", "name": "Add"}},
    ],
    "expect": [NO_ERRORS],
}
CRASH_TITLES = [
    "Uncaught TypeError when saving settings with an empty name",
    "Saving settings with an empty name breaks the page",
    "Saving with an empty name fails: Cannot read properties of undefined",
    "Saving settings with an empty name throws",
    "Settings can be saved with an empty name",  # no word about an error at all: the steps are what it observes
]
LOADS_CLEAN = "The home page loads without uncaught exceptions"
NO_CONSOLE_ERRORS = "No console errors are logged on the home page"
UNIT_TEST = "A unit test covers the empty name"


def _check(raw: dict[str, Any]) -> Check:
    return Check.model_validate(raw)


def _hollow(*described: tuple[str, dict[str, Any]]) -> list[int]:
    return sorted(hollow_checks([(text, _check(raw)) for text, raw in described]))


def _draft(check_id: str, description: str, check: dict[str, Any]) -> dict[str, Any]:
    return {"id": check_id, "description": description, "check": check}


def _criterion(check_id: str, description: str, check: dict[str, Any]) -> dict[str, Any]:
    return {"id": check_id, "description": description, "verification_method": "interactive_test", "check": check}


def _plain(text: str) -> str:
    return " ".join(re.sub(r"\x1b\[[0-9;]*m", "", text).replace("│", " ").split())


def _found(title: str, check: dict[str, Any], kind: str = "bug") -> Confirmed:
    """A finding as the Tester records it and the replay confirms it (``browser/freeze.py``)."""
    parsed = _check(check)
    finding = Finding(kind=kind, title=title, steps=parsed.steps, expectation=parsed.expect[0])  # type: ignore[arg-type]
    return Confirmed(finding=finding, check=freeze(finding), criterion_id=f"{kind}-1")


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
    (project / ".contexer" / "contracts" / f"{CONTRACT_ID}.json").unlink()
    return project


def _run(project: Path, tmp_path: Path, *args: str) -> Any:
    turns = tmp_path / "turns.json"
    turns.write_text(json.dumps([{"app.js": GOOD_JS}]), encoding="utf-8")
    return CliRunner().invoke(cli, ["run", "--dir", str(project), "--agent", "scripted", "--model", str(turns), *args])


def _latest(project: Path) -> dict[str, Any]:
    runs = [p for p in (project / ".contexer" / "runs").iterdir() if (p / "run.json").is_file()]
    return json.loads((max(runs, key=lambda p: p.stat().st_mtime_ns) / "run.json").read_text(encoding="utf-8"))


# -- 1. a check whose steps act on the page is a real check, whatever it is called ----------------------


@pytest.mark.parametrize("title", CRASH_TITLES)
def test_steps_that_act_on_the_page_and_expect_no_errors_are_a_real_check(title: str) -> None:
    assert _hollow((title, SAVE)) == []
    assert observes_nothing([_check(SAVE)]) is False
    pressed = {"steps": [{"action": "goto", "value": "/"}, {"action": "press", "value": "Escape"}], "expect": [NO_ERRORS]}
    assert _hollow((title, pressed)) == []  # a key pressed on the page acts on it too


@pytest.mark.parametrize("title", CRASH_TITLES)
def test_a_crash_that_contexer_test_saved_is_a_contract_a_run_takes(title: str) -> None:
    contract = draft_contract("Settings can be saved", ReplayReport(bugs=[_found(title, SAVE)]))
    assert contract is not None
    assert contract.hollow_criteria() == [] and contract.unobservable_lines() == []
    assert contract.nothing_tests_the_goal() is False


def test_beside_a_working_behaviour_the_crash_check_is_not_listed_as_not_checked() -> None:
    works = {"steps": [{"action": "goto", "value": "/settings"}], "expect": [{"kind": "visible", "target": {"role": "button", "name": "Save"}}]}
    report = ReplayReport(bugs=[_found(CRASH_TITLES[0], SAVE)], works=[_found("The Save button is shown", works, "works")])
    contract = draft_contract("Settings can be saved", report)
    assert contract is not None and len(contract.criteria) == 2
    assert contract.unobservable_lines() == [] and contract.nothing_tests_the_goal() is False


def test_a_saved_crash_contract_goes_through_contexer_run(tmp_path: Path, crew: Any) -> None:
    project = _todo(tmp_path)
    contract = draft_contract("Tasks can be added", ReplayReport(bugs=[_found("Uncaught TypeError when adding a task", ADD)]), "tested-adds")
    assert contract is not None
    store = ContractStore(project)
    store.save(contract)
    store.approve("tested-adds", by="someone")

    result = _run(project, tmp_path, "--contract", "tested-adds")
    out = _plain(result.output)

    assert result.exit_code == 0, result.output
    assert "Not started" not in out and "Not checked" not in out and "is not checked" not in out
    run = _latest(project)
    assert run["terminal"] == "succeeded" and len(run["attempts"]) == 1 and run["unobservable"] == []


# -- 2. such a check still tests the goal when another part of it was set aside -------------------------


def test_a_crash_fix_check_counts_beside_a_part_that_was_set_aside() -> None:
    contract = Contract.model_validate(
        {
            "id": "c3",
            "goal": "Fix the TypeError when saving settings with an empty name, and add a unit test for it",
            "criteria": [_criterion("no-crash", "Saving settings with an empty name raises no error", SAVE)],
        }
    ).model_copy(update={"unobservable": [Unobservable(description=UNIT_TEST)]})
    assert contract.nothing_tests_the_goal() is False
    assert contract.unobservable_lines() == [UNIT_TEST]  # still named: no check shows it


@pytest.mark.anyio
async def test_the_intent_agents_crash_fix_check_is_kept_with_what_it_says_cannot_be_checked(tmp_path: Path) -> None:
    model = ScriptedChatModel(
        submit(
            behaviours=["Saving with an empty name raises no error"],
            checks=[_draft("save-empty", "Saving settings with an empty name raises no error", SAVE)],
            not_checkable=[UNIT_TEST],
        )
    )
    result = await run_intent("Fix the TypeError when saving settings with an empty name, and add a unit test for it", model, run_dir=tmp_path)

    assert [c.id for c in result.checks] == ["save-empty"] and len(model.seen) == 1
    assert [u.description for u in result.unobservable] == [UNIT_TEST]
    assert observes_nothing(c.check for c in result.checks) is False


def test_a_run_goes_on_with_a_crash_fix_check_and_names_the_part_no_check_shows(tmp_path: Path, crew: Any) -> None:
    project = _todo(tmp_path)
    crew(
        AgentScript(
            intent=[
                submit(
                    behaviours=["Adding a task raises no error"],
                    checks=[_draft("add-raises-nothing", "Adding a task raises no error", ADD)],
                    not_checkable=["A unit test covers adding a task"],
                )
            ]
        )
    )
    result = _run(project, tmp_path, "Fix the TypeError when adding a task, and add a unit test for it", "--yes")
    out = _plain(result.output)

    assert result.exit_code == 0, result.output
    assert "Not checked: nothing in the app shows this" in out and "A unit test covers adding a task" in out
    run = _latest(project)
    assert run["terminal"] == "succeeded" and run["unobservable"] == ["A unit test covers adding a task"]
    [stored] = ContractStore(project).list()
    assert [c.id for c in stored.criteria] == ["add-raises-nothing"]


# -- 3. a second smoke check of the same page load is dropped, and is not a part of the goal left out ---


def test_a_second_smoke_check_of_the_same_load_is_a_repeat_and_not_hollow() -> None:
    described = [(LOADS_CLEAN, _check(LOADS)), (NO_CONSOLE_ERRORS, _check(LOADS))]
    assert hollow_checks(described) == {}
    assert repeated_smoke_checks(described) == [1]
    # Not a repeat: another page, the same words again, a check with steps, and a description that is hollow.
    about = {"steps": [{"action": "goto", "value": "/about"}], "expect": [NO_ERRORS]}
    others = [(LOADS_CLEAN, _check(LOADS)), ("The about page loads", _check(about)), (LOADS_CLEAN.upper(), _check(LOADS))]
    assert repeated_smoke_checks([*others, ("Saving raises no error", _check(SAVE)), ("Credentials are rotated", _check(LOADS))]) == []


@pytest.mark.anyio
async def test_the_intent_agents_two_smoke_checks_become_one_and_nothing_is_set_aside(tmp_path: Path) -> None:
    two = [_draft("loads-clean", LOADS_CLEAN, LOADS), _draft("no-console-errors", NO_CONSOLE_ERRORS, LOADS)]
    model = ScriptedChatModel(submit(behaviours=["The home page loads clean"], checks=two))
    result = await run_intent("Fix the console error on the home page", model, run_dir=tmp_path)

    assert [c.id for c in result.checks] == ["loads-clean"]
    assert result.unobservable == [] and result.dropped == []
    assert len(model.seen) == 1  # nothing was sent back: the second check claimed what the first one proves


def test_a_goal_about_the_page_loading_clean_runs_when_it_is_drafted_as_two_smoke_checks(tmp_path: Path, crew: Any) -> None:
    project = _todo(tmp_path)
    two = [_draft("loads-clean", LOADS_CLEAN, LOADS), _draft("no-console-errors", NO_CONSOLE_ERRORS, LOADS)]
    model = crew(AgentScript(intent=[submit(behaviours=["The home page loads clean"], checks=two)]))

    result = _run(project, tmp_path, "Fix the console error on the home page", "--yes")
    out = _plain(result.output)

    assert result.exit_code == 0, result.output
    assert "Not checked" not in out and "is not checked" not in out and NO_CONSOLE_ERRORS not in out
    [stored] = ContractStore(project).list()
    assert [c.id for c in stored.criteria] == ["loads-clean"] and stored.unobservable == []
    assert _latest(project)["terminal"] == "succeeded" and len(model.seen["intent"]) == 1


def test_contract_draft_keeps_one_smoke_check_of_the_two_and_saves_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_llm: Any) -> None:
    project = _todo(tmp_path)
    reply = json.dumps({"summary": "clean", "acceptance_criteria": [_draft("crit-1", LOADS_CLEAN, LOADS), _draft("crit-2", NO_CONSOLE_ERRORS, LOADS)]})
    monkeypatch.setattr(gate_cli, "compiler_llm", lambda *_a, **_k: fake_llm(reply))

    result = CliRunner().invoke(cli, ["contract", "draft", "Fix the console error on the home page", "--dir", str(project), "--id", "clean"])
    out = _plain(result.output)

    assert result.exit_code == 0, result.output
    assert "Not checked" not in out and "No contract was saved" not in out
    stored = ContractStore(project).load("clean")
    assert [c.id for c in stored.criteria] == ["crit-1"] and stored.unobservable == []


# -- 4. over a bare page load, the description must be about loading or errors ---------------------------


@pytest.mark.parametrize(
    "description",
    [
        "The /about page opens",
        "The dashboard works",
        "The page shows no console warnings",
        "No TypeError on the home page",
        "Uncaught ReferenceError when the dashboard loads",
        "The home page breaks",
        "Loading the reports page fails: Cannot read properties of undefined",
        "The page is loaded without errors",
        "The home page loads, and no errors are logged",
        "Home, About and Contact pages load",
        LOADS_CLEAN,
        NO_CONSOLE_ERRORS,
    ],
)
def test_a_page_load_described_as_loading_or_as_free_of_errors_is_an_honest_smoke_check(description: str) -> None:
    assert _hollow((description, LOADS)) == []


@pytest.mark.parametrize(
    "description",
    [
        # The original bug, reworded with a word from the list.
        "Secrets are loaded from the environment, not from the source",
        "The API key is rotated and the app loads",
        "Git history no longer renders the leaked key",
        "Previously committed credentials are rotated so the old values are no longer usable, without errors.",
        "The repository includes automated secret scanning. The page shows no errors.",
        # No word about loading or errors at all.
        "Credentials are rotated",
        "Looks fine",
    ],
)
def test_a_page_load_described_as_something_else_is_hollow_even_with_a_word_from_the_list(description: str) -> None:
    assert _hollow((description, LOADS)) == [0]
