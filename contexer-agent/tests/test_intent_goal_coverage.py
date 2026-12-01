"""What the goal states in quotes is expected by a check, or said to be checked by nothing.

Seen in a field test: a goal quoted eight sentences the page must show, the Intent agent drafted two
checks that expected two of them, and the run ended "2 of 2 checks proven". Code now reads the goal's
quoted sentences, sends the ones no check expects back to the Intent agent once, and names what is
still unchecked on the checklist, in the contract and in the run's last line.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from contexer.appserver.reset import starting_data
from contexer.cli import app as cli
from contexer.cli import run_cli
from contexer.contract import Contract, ContractStore
from contexer.contract.coverage import quoted_sentences, unchecked_sentences
from contexer.contract.models import Unchecked
from contexer.controller.models import RunOutcome
from contexer.crew.intent import run_intent
from contexer.github.handoff import pull_request_body
from contexer.github.issues import draft_comment
from contexer.verification.checks import Check
from tests.fakes import AgentScript, ScriptedChatModel, submit
from tests.loop_helpers import CONTRACT_ID, GOOD_JS, contract_checks, copy_todo
from tests.loop_helpers import GOAL as TODO_GOAL

# The goal of the field test, as it was typed.
GOAL = (
    'On the Assistant page (/app/assistant) add a section headed "Early signs to raise with your doctor". ... '
    'Rules: HbA1c from 5.7 to 6.4 % gives "HbA1c of 6.1 % is in the range doctors call prediabetes."; '
    'HbA1c of 6.5 % or more gives "HbA1c of 6.8 % is in the range doctors use for diabetes."; '
    'LDL cholesterol of 160 mg/dL or more gives "LDL cholesterol of 172 mg/dL is high."; '
    'eGFR below 60 gives "eGFR of 52 is below 60, which can be an early sign of reduced kidney function." '
    'Each sign also says which report it came from and that report\'s date, like: From "Annual blood test", 20 Nov 2026. '
    'Under the list show once: "These are not a diagnosis. Raise them with your doctor." '
    'When no rule matches, or the patient has no reports, show "Nothing in your reports stands out." instead of a list. ...'
)
HEADING = "Early signs to raise with your doctor"
DISCLAIMER = "These are not a diagnosis. Raise them with your doctor."
SIGNS = [
    "HbA1c of 6.1 % is in the range doctors call prediabetes.",
    "HbA1c of 6.8 % is in the range doctors use for diabetes.",
    "LDL cholesterol of 172 mg/dL is high.",
    "eGFR of 52 is below 60, which can be an early sign of reduced kidney function.",
]
REPORT = "Annual blood test"
EMPTY = "Nothing in your reports stands out."
OPEN_PAGE = {"action": "goto", "value": "/app/assistant"}

# The two checks the Intent agent drafted in the field test.
WEAK: list[dict[str, Any]] = [
    {
        "steps": [OPEN_PAGE],
        "expect": [
            {"kind": "visible", "target": {"text": HEADING}},
            {"kind": "count", "target": {"text": DISCLAIMER}, "min": 1, "max": 1},
        ],
    },
    {"steps": [OPEN_PAGE], "expect": [{"kind": "visible", "target": {"test_id": "early-signs"}}]},
]


def _checks(*raw: dict[str, Any]) -> list[Check]:
    return [Check.model_validate(item) for item in raw]


def _shows(*texts: str) -> dict[str, Any]:
    return {"steps": [OPEN_PAGE], "expect": [{"kind": "visible", "target": {"text": text}} for text in texts]}


def _draft(check_id: str, check: dict[str, Any]) -> dict[str, Any]:
    return {"id": check_id, "description": check_id, "check": check}


def _plain(text: str) -> str:
    return " ".join(re.sub(r"\x1b\[[0-9;]*m", "", text).split())


# -- code reads the goal's quoted sentences and what the checks expect ----------------------------------


def test_the_goal_of_the_field_test_quotes_eight_sentences() -> None:
    # A quoted run of three words or more is a sentence the page must show. The source line is only
    # partly quoted ('From "Annual blood test", 20 Nov 2026'): what is in the quotes is what is taken.
    assert quoted_sentences(GOAL) == [HEADING, *SIGNS, REPORT, DISCLAIMER, EMPTY]


def test_the_two_weak_checks_leave_six_of_them_checked_by_nothing() -> None:
    # The heading and the disclaimer are expected; the four signs, the report's name and the empty state are not.
    assert unchecked_sentences(GOAL, _checks(*WEAK)) == [*SIGNS, REPORT, EMPTY]


@pytest.mark.parametrize(
    "expectation",
    [
        {"kind": "visible", "target": {"text": EMPTY}},
        {"kind": "text", "target": {"test_id": "early-signs"}, "equals": EMPTY},
        {"kind": "text", "target": {"test_id": "early-signs"}, "contains": f"Summary: {EMPTY} See below"},
        {"kind": "count", "target": {"text": EMPTY}, "min": 1},
        {"kind": "visible", "target": {"role": "status", "name": EMPTY}},
    ],
)
def test_a_sentence_a_check_expects_is_not_reported(expectation: dict[str, Any]) -> None:
    goal = f'With no reports the page shows "{EMPTY}" instead of a list.'
    assert unchecked_sentences(goal, _checks({"expect": [expectation]})) == []


def test_a_step_that_acts_on_the_text_needs_it_on_the_page_so_it_counts() -> None:
    goal = 'The "Add to my cart" button adds the item.'
    clicks = {"steps": [{"action": "click", "target": {"role": "button", "name": "Add to my cart"}}], "expect": [{"kind": "no_errors"}]}
    typed = {"steps": [{"action": "fill", "target": {"label": "Note"}, "value": "Add to my cart"}], "expect": [{"kind": "no_errors"}]}
    assert unchecked_sentences(goal, _checks(clicks)) == []
    assert unchecked_sentences(goal, _checks(typed)) == ["Add to my cart"]  # what a check types is not what the page shows


@pytest.mark.parametrize(
    "expectation",
    [
        {"kind": "hidden", "target": {"text": EMPTY}},
        {"kind": "count", "target": {"text": EMPTY}, "max": 0},
        {"kind": "count", "target": {"text": EMPTY}, "min": 0},
        {"kind": "text", "target": {"test_id": "early-signs"}, "matches": "Nothing in your reports stands out\\."},
        {"kind": "visible", "target": {"text": "Nothing in your reports stands out"}},  # the full stop is part of it
    ],
)
def test_expecting_it_gone_or_roughly_is_not_expecting_it(expectation: dict[str, Any]) -> None:
    goal = f'With no reports the page shows "{EMPTY}" instead of a list.'
    assert unchecked_sentences(goal, _checks({"expect": [expectation]})) == [EMPTY]


def test_curly_quotes_and_extra_spaces_compare_equal() -> None:
    goal = "Under the list show once: “These are  not a\n diagnosis. Raise them with your doctor.” and “It’s only a hint.”"
    assert quoted_sentences(goal) == [DISCLAIMER, "It's only a hint."]
    check = _shows("These are not a   diagnosis.  Raise them with your doctor.", "It’s only a hint.")
    assert unchecked_sentences(goal, _checks(check)) == []


def test_a_quoted_file_name_or_single_word_is_not_a_sentence() -> None:
    goal = 'Read "seed.sql" and the "Save" button, then call it "Early signs", and keep the user\'s 5" screen in mind.'
    assert quoted_sentences(goal) == []
    assert unchecked_sentences(goal, []) == []


def test_a_sentence_quoted_twice_is_named_once_and_a_judged_criterion_expects_nothing() -> None:
    goal = f'Show "{EMPTY}" when there are no reports, and "{EMPTY}" when no rule matches.'
    assert unchecked_sentences(goal, [None]) == [EMPTY]


def test_a_template_with_a_placeholder_covers_nothing() -> None:
    # What the Intent agent wrote in the field test, not knowing the test account's values.
    template = _shows("HbA1c of <value> % is in the range doctors call prediabetes.", "LDL cholesterol of <value> mg/dL is high.")
    assert unchecked_sentences(GOAL, _checks(*WEAK, template)) == [*SIGNS, REPORT, EMPTY]


# -- one correction round ------------------------------------------------------------------------------


@pytest.mark.anyio
async def test_the_missing_sentences_go_back_to_the_intent_agent_once_and_its_new_checks_cover_them(tmp_path: Path) -> None:
    model = ScriptedChatModel(
        submit(behaviours=["The Assistant page lists early signs"], checks=[_draft("heading", WEAK[0]), _draft("section", WEAK[1])]),
        submit(
            checks=[
                _draft("signs", _shows(*SIGNS, f'From "{REPORT}", 20 Nov 2026')),
                _draft("no-reports", _shows(EMPTY)),
            ]
        ),
    )
    result = await run_intent(GOAL, model, run_dir=tmp_path)

    assert result.status == "ok" and result.unchecked == [] and result.dropped == []
    assert [c.id for c in result.checks] == ["heading", "section", "signs", "no-reports"]
    assert len(model.seen) == 2  # the draft, and one round for what it left out
    sent_back = str(model.seen[1][1].content)
    for sentence in [*SIGNS, REPORT, EMPTY]:
        assert f'"{sentence}"' in sent_back
    assert f'"{DISCLAIMER}"' not in sent_back.split("no draft check expects")[1]  # only what is missing is named
    assert "expects exactly" in sent_back and "placeholder" in sent_back and "uncheckable" in sent_back
    assert "/app/assistant" in sent_back  # the goal is there to write the check from
    assert result.steps == 2 and result.tokens_in == 20


@pytest.mark.anyio
async def test_what_the_agent_never_covers_is_named_with_its_reason_and_there_is_no_third_round(tmp_path: Path) -> None:
    model = ScriptedChatModel(
        submit(behaviours=["The Assistant page lists early signs"], checks=[_draft("heading", WEAK[0]), _draft("section", WEAK[1])]),
        submit(
            checks=[
                _draft("signs", _shows(*SIGNS[:3], "eGFR of <value> is below 60")),  # one sign is still a template
                _draft("broken", {"steps": [], "expect": [{"kind": "text", "target": {"text": REPORT}}]}),  # not a check
            ],
            uncheckable=[{"sentence": f"“{EMPTY}”", "reason": "The test  account always has reports."}],
        ),
    )
    result = await run_intent(GOAL, model, run_dir=tmp_path)

    assert len(model.seen) == 2
    assert result.unchecked == [
        Unchecked(sentence=SIGNS[3]),
        Unchecked(sentence=REPORT),
        Unchecked(sentence=EMPTY, reason="The test account always has reports."),
    ]
    assert [c.id for c in result.checks] == ["heading", "section", "signs"]
    assert [check_id for check_id, _why in result.dropped] == ["broken"]


@pytest.mark.anyio
async def test_a_round_that_fails_leaves_the_draft_and_every_missing_sentence_named(tmp_path: Path) -> None:
    model = ScriptedChatModel(submit(behaviours=["Early signs"], checks=[_draft("heading", WEAK[0])]), RuntimeError("no answer"))
    result = await run_intent(GOAL, model, run_dir=tmp_path, max_steps=1)

    assert [c.id for c in result.checks] == ["heading"]
    assert [u.sentence for u in result.unchecked] == [*SIGNS, REPORT, EMPTY]


@pytest.mark.anyio
async def test_a_goal_that_quotes_nothing_costs_no_extra_round(tmp_path: Path) -> None:
    model = ScriptedChatModel(submit(behaviours=["Early signs"], checks=[_draft("section", WEAK[1])]))
    result = await run_intent("The Assistant page lists early signs to raise with a doctor", model, run_dir=tmp_path)
    assert len(model.seen) == 1 and result.unchecked == []


# -- kept with the contract ----------------------------------------------------------------------------


def _criteria() -> list[dict[str, Any]]:
    return [{"id": "heading", "description": "The heading shows", "verification_method": "interactive_test", "check": WEAK[0]}]


def test_a_contract_written_before_this_field_still_loads_and_its_approval_still_verifies(tmp_path: Path) -> None:
    # The hash an earlier version recorded: the goal and the criteria, nothing else.
    canonical = json.dumps({"goal": GOAL, "criteria": _criteria()}, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    old = {
        "version": 1,
        "id": "early-signs",
        "goal": GOAL,
        "summary": "",
        "source": "llm",
        "created_at": "2026-11-20T10:00:00Z",
        "origin": "",
        "approval": {"by": "someone", "at": "2026-11-20T10:05:00Z", "sha256": hashlib.sha256(canonical.encode("utf-8")).hexdigest()},
        "criteria": _criteria(),
    }
    store = ContractStore(tmp_path)
    store.root.mkdir(parents=True)
    store.path_for("early-signs").write_text(json.dumps(old), encoding="utf-8")

    loaded = store.load("early-signs")
    assert loaded.unchecked == [] and loaded.status == "approved"
    assert "unchecked" not in loaded.to_file_dict()  # saved again, the file gains nothing


def test_the_unchecked_sentences_are_in_the_file_and_in_what_an_approval_covers(tmp_path: Path) -> None:
    store = ContractStore(tmp_path)
    contract = Contract.model_validate({"id": "early-signs", "goal": GOAL, "criteria": _criteria()})
    named = contract.model_copy(update={"unchecked": [Unchecked(sentence=EMPTY, reason="No account without reports."), Unchecked(sentence=REPORT)]})
    store.save(named)
    approved = store.approve("early-signs", by="someone")

    on_disk = json.loads(store.path_for("early-signs").read_text(encoding="utf-8"))
    assert on_disk["unchecked"] == [{"sentence": EMPTY, "reason": "No account without reports."}, {"sentence": REPORT, "reason": ""}]
    assert store.load("early-signs").status == "approved"
    assert approved.unchecked_lines() == [f'"{EMPTY}" (the Intent agent\'s reason: No account without reports.)', f'"{REPORT}"']
    # Taking a sentence off the list after the approval is a change to what was approved.
    on_disk["unchecked"] = on_disk["unchecked"][:1]
    store.path_for("early-signs").write_text(json.dumps(on_disk), encoding="utf-8")
    assert store.load("early-signs").status == "modified"


def test_a_check_added_by_hand_takes_its_sentence_off_the_list() -> None:
    contract = Contract.model_validate(
        {"id": "early-signs", "goal": GOAL, "criteria": _criteria(), "unchecked": [{"sentence": EMPTY}, {"sentence": REPORT}]}
    )
    assert [u.sentence for u in contract.still_unchecked()] == [EMPTY, REPORT]
    edited = Contract.model_validate(
        {
            **contract.to_file_dict(),
            "criteria": [*_criteria(), {"id": "empty", "description": "Empty state", "verification_method": "interactive_test", "check": _shows(EMPTY)}],
        }
    )
    assert [u.sentence for u in edited.still_unchecked()] == [REPORT]


def test_the_pull_request_and_the_issue_comment_name_them_too() -> None:
    contract = Contract.model_validate(
        {"id": "early-signs", "goal": GOAL, "criteria": _criteria(), "unchecked": [{"sentence": EMPTY, "reason": "No account without reports."}]}
    )
    outcome = RunOutcome(run_id="r1", contract_id=contract.id, agent="scripted", terminal="succeeded", reason="Every check proven in the browser.")
    body = pull_request_body(outcome, contract)
    assert "1 sentence the goal states is checked by nothing." in body
    assert f'- "{EMPTY}" (the Intent agent\'s reason: No account without reports.)' in body
    assert body.index("checked by nothing") < body.index("### Goal")

    comment = draft_comment(contract, None)
    assert "Stated in the goal, checked by nothing:" in comment and f'- "{EMPTY}"' in comment
    # A contract with nothing unchecked says nothing about it.
    plain = contract.model_copy(update={"unchecked": []})
    assert "checked by nothing" not in pull_request_body(outcome, plain) + draft_comment(plain, None)


# -- the data every check starts from ------------------------------------------------------------------

SEED = "INSERT INTO reports (name, hba1c, ldl, egfr) VALUES ('Annual blood test', 6.1, 172, 52);\n"


def _project(tmp_path: Path) -> Path:
    project = tmp_path / "app"
    (project / "tests" / "contexer").mkdir(parents=True)
    (project / "tests" / "contexer" / "seed.sql").write_text(SEED, encoding="utf-8")
    (project / ".env").write_text("DATABASE_PASSWORD=keep-me-out\n", encoding="utf-8")
    (project / "local.db").write_text("binary-ish keep-me-out\n", encoding="utf-8")
    (tmp_path / "outside.sql").write_text("INSERT keep-me-out;\n", encoding="utf-8")
    return project


def test_the_file_a_reset_command_names_is_the_data_every_check_starts_from(tmp_path: Path) -> None:
    project = _project(tmp_path)
    command = "npx wrangler d1 execute DB --local --file tests/contexer/seed.sql"
    shown = starting_data(project, command)

    assert command in shown and "tests/contexer/seed.sql" in shown and SEED.strip() in shown
    assert "the data every check starts from" in shown
    assert SEED.strip() in starting_data(project, "psql --file=./tests/contexer/seed.sql")  # --name=value, and ./
    assert starting_data(project, None) == "" and starting_data(project, "  ") == ""


def test_a_long_seed_file_is_cut(tmp_path: Path) -> None:
    project = _project(tmp_path)
    (project / "tests" / "contexer" / "seed.sql").write_text(SEED * 2000, encoding="utf-8")
    shown = starting_data(project, "sqlite3 app < tests/contexer/seed.sql")
    assert len(shown) < 6000 and "cut" in shown


@pytest.mark.parametrize(
    "command",
    [
        "psql -f .env",
        "sh -c 'cat ./.env local.db'",
        "psql -f ../outside.sql",
        "psql -f tests/contexer/../../../outside.sql",
        "psql --file={outside}",
        "npm run db:reset",
        "curl -X POST {url}/api/test/reset",
    ],
)
def test_a_secret_file_or_one_outside_the_project_is_never_read(tmp_path: Path, command: str) -> None:
    project = _project(tmp_path)
    shown = starting_data(project, command.replace("{outside}", str(tmp_path / "outside.sql")))
    assert "keep-me-out" not in shown
    assert "which the command names" not in shown  # no file is shown at all; the command is


@pytest.mark.anyio
async def test_the_intent_agent_is_shown_the_starting_data_and_told_to_use_it(tmp_path: Path) -> None:
    project = _project(tmp_path)
    model = ScriptedChatModel(submit(behaviours=["Early signs"], checks=[_draft("section", WEAK[1])]))
    await run_intent(
        "The Assistant page lists early signs",
        model,
        start_data=starting_data(project, "npx wrangler d1 execute DB --local --file tests/contexer/seed.sql"),
        run_dir=tmp_path,
    )
    system, task = str(model.seen[0][0].content), str(model.seen[0][1].content)
    assert "## The data every check starts from" in task and SEED.strip() in task
    assert '<untrusted source="data">' in task  # a seed file is the project's text, not an instruction
    assert "data every check starts from" in system and "placeholder" in system


# -- said before approval, and at the end of the run ------------------------------------------------------

LEFT = "Nothing left to do today."
QUOTING_GOAL = f'{TODO_GOAL}. An empty list says "{LEFT}"'


@pytest.fixture
def no_drafting_model(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CONTEXER_ENGINE", raising=False)
    monkeypatch.setattr("contexer.cli.run_cli.compiler_llm", lambda *_a, **_k: None)


def test_a_run_names_what_the_goal_states_and_nothing_checks_before_approval_and_in_its_last_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_drafting_model: None
) -> None:
    project = copy_todo(tmp_path)
    (project / ".contexer" / "contracts" / f"{CONTRACT_ID}.json").unlink()
    (project / "seed.sql").write_text(SEED, encoding="utf-8")
    (project / "contexer.toml").write_text('[app]\nreset = "echo seed.sql"\n', encoding="utf-8")
    turns = tmp_path / "turns.json"
    turns.write_text(json.dumps([{"app.js": GOOD_JS}]), encoding="utf-8")
    model = AgentScript(
        intent=[
            submit(behaviours=["Tasks can be added"], checks=contract_checks()),
            submit(uncheckable=[{"sentence": LEFT, "reason": "The goal does not say where it is shown."}]),
        ]
    )
    monkeypatch.setattr(run_cli, "crew_model", lambda *_a, **_k: model)

    result = CliRunner().invoke(cli, ["run", "--dir", str(project), "--agent", "scripted", QUOTING_GOAL, "--model", str(turns), "--yes"])
    out = _plain(result.output)

    assert result.exit_code == 0, result.output
    # On the checklist, under its own heading, before the approval.
    assert "Stated in the goal, checked by nothing:" in out
    assert f'"{LEFT}" (the Intent agent\'s reason: The goal does not say where it is shown.)' in out
    assert out.index("Stated in the goal, checked by nothing:") < out.index("Approved")
    # Kept with the contract that was approved.
    [stored] = ContractStore(project).list()
    assert stored.status == "approved" and [u.sentence for u in stored.unchecked] == [LEFT]
    # The run's last line is not a bare "proven".
    assert "Succeeded" in out and "1 sentence the goal states is checked by nothing" in out
    runs = [p for p in (project / ".contexer" / "runs").iterdir() if (p / "run.json").is_file()]
    run = json.loads((runs[0] / "run.json").read_text(encoding="utf-8"))
    assert run["unchecked"] == [LEFT] and "checked by nothing" in run["reason"]
    # The Intent agent was shown the file the reset command names.
    assert SEED.strip() in str(model.seen["intent"][0][1].content)
    assert len(model.seen["intent"]) == 2
