"""End to end: `contexer verify` / `replay` against a real static app, exit codes and evidence."""

import json
import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner

from contexer.cli import app
from contexer.contract import ContractStore
from contexer.evidence.report import render_report
from contexer.gate.models import RunResult

FIXTURE = Path(__file__).resolve().parents[1] / "bench" / "fixtures" / "todo"


@pytest.fixture
def todo_app(tmp_path: Path) -> Path:
    target = tmp_path / "todo"
    shutil.copytree(FIXTURE / "app", target, ignore=shutil.ignore_patterns("runs"))
    return target


def _invoke(*args: str):
    return CliRunner().invoke(app, list(args))


def _latest_run(project: Path) -> Path:
    runs = sorted((project / ".contexer" / "runs").iterdir())
    return runs[-1]


def test_replay_passes_on_the_good_app_and_writes_evidence(todo_app: Path) -> None:
    result = _invoke("replay", "--dir", str(todo_app), "--trace", "off")
    assert result.exit_code == 0, result.output

    run = _latest_run(todo_app)
    data = json.loads((run / "result.json").read_text(encoding="utf-8"))
    assert data["decision"]["outcome"] == "pass"
    assert data["decision"]["verified"] == 7
    assert "html" not in (data.get("load") or {})  # bulky page capture stays out of result.json

    report = (run / "report.html").read_text(encoding="utf-8")
    assert "Pass" in report and "data:image/jpeg;base64," in report


def test_verify_exits_1_and_reports_expected_vs_actual_on_a_real_bug(todo_app: Path) -> None:
    shutil.copyfile(FIXTURE / "bugs" / "count-ignores-done" / "app.js", todo_app / "app.js")
    result = _invoke("verify", "--contract", "todo-basics", "--dir", str(todo_app), "--json")
    assert result.exit_code == 1, result.output

    run = _latest_run(todo_app)
    loaded = RunResult.model_validate_json((run / "result.json").read_text(encoding="utf-8"))
    refuted = [
        r.criterion_id
        for o in loaded.contracts
        for r in (o.verification.criteria_results if o.verification else [])
        if r.verdict == "refuted"
    ]
    assert refuted == ["complete-decrements"]
    report = render_report(loaded)
    assert "Expected" in report and "2 left" in report


def test_modified_contract_needs_action(todo_app: Path) -> None:
    store = ContractStore(todo_app)
    contract = store.load("todo-basics")
    contract.goal = contract.goal + " (edited)"
    store.save(contract)
    result = _invoke("replay", "--dir", str(todo_app), "--trace", "off")
    assert result.exit_code == 2, result.output


def test_verify_needs_a_goal_or_contract(todo_app: Path) -> None:
    result = _invoke("verify", "--dir", str(todo_app))
    assert result.exit_code != 0


def test_weak_rule_based_draft_is_flagged_before_approval() -> None:
    import io

    from rich.console import Console

    from contexer.cli.gate_cli import warn_if_weak_draft
    from contexer.contract import Contract

    out = io.StringIO()
    console = Console(file=out, width=120)
    warn_if_weak_draft(console, Contract(id="x", goal="g", source="rules"))
    assert "Weak draft" in out.getvalue()

    out.truncate(0)
    warn_if_weak_draft(console, Contract(id="y", goal="g", source="llm"))
    assert out.getvalue() == ""


def test_draft_shows_how_its_checks_fare_on_the_app_before_approval(
    todo_app: Path, monkeypatch: pytest.MonkeyPatch, fake_llm
) -> None:
    from contexer.cli import gate_cli

    add_a = [
        {"action": "fill", "target": {"placeholder": "What needs doing?"}, "value": "A"},
        {"action": "click", "target": {"role": "button", "name": "Add"}},
    ]
    reply = json.dumps(
        {
            "summary": "todo",
            "acceptance_criteria": [
                {"id": "shows-task", "description": "Adding shows the task",
                 "check": {"steps": add_a, "expect": [{"kind": "visible", "target": {"text": "A"}}]}},
                {"id": "wrong-count", "description": "A made-up count",
                 "check": {"steps": add_a,
                           "expect": [{"kind": "text", "target": {"test_id": "remaining-count"}, "equals": "5 left"}]}},
                {"id": "archive-all", "description": "Archive all tasks (not built yet)",
                 "check": {"steps": [{"action": "click", "target": {"role": "button", "name": "Archive all"}}],
                           "expect": [{"kind": "count", "target": {"role": "listitem"}, "max": 0}]}},
            ],
        }
    )
    monkeypatch.setattr(gate_cli, "compiler_llm", lambda *_: fake_llm(reply))
    result = _invoke("contract", "draft", "Users can archive all tasks", "--dir", str(todo_app), "--id", "archive")

    assert result.exit_code == 0, result.output
    out = " ".join(result.output.split())
    assert "Tried on the app as it is now" in out
    assert "already pass" in out and "shows-task" in out
    assert "1 fail" in out and "wrong-count" in out and "5 left" in out
    assert "1 could not run" in out and "archive-all" in out
    # The preview informs the reviewer; it never approves anything.
    assert ContractStore(todo_app).load("archive").status == "draft"


FREE_TIER_429 = "OpenRouter rate limit or credits exceeded: Rate limit exceeded: free-models-per-day. Add 10 credits"


def test_a_rate_limited_draft_says_why_and_is_never_auto_approved(
    todo_app: Path, monkeypatch: pytest.MonkeyPatch, fake_llm
) -> None:
    from contexer.cli import run_cli
    from contexer.llm.base import LLMRateLimitError

    monkeypatch.setattr(run_cli, "compiler_llm", lambda *_: fake_llm(LLMRateLimitError(FREE_TIER_429)))
    # The agent is named: a CONTEXER_AGENT left by an earlier test on the worker would otherwise choose one.
    result = _invoke("run", "Users can archive all tasks", "--dir", str(todo_app), "--yes", "--agent", "claude-code")

    assert result.exit_code == 2, result.output
    out = " ".join(result.output.split())
    assert "Weak draft" in out and "free-models-per-day" in out
    assert "daily free-model limit is used up" in out
    assert "--yes never approves a weak draft" in out
    drafts = [c for c in ContractStore(todo_app).list() if c.id != "todo-basics"]
    assert [c.status for c in drafts] == ["draft"]  # kept for review, not approved


# -- `contexer verify "<goal>"` when no model drafted the checks (REL-29) ----------------------------------

CART = "there is a shopping cart with a checkout button and three products"
NOT_DRAFTED = "no model drafted checks for this goal"


def _decision(project: Path) -> dict:
    return json.loads((_latest_run(project) / "result.json").read_text(encoding="utf-8"))["decision"]


def test_verify_goal_with_no_model_is_not_a_pass_and_names_setup(todo_app: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from contexer.cli import gate_cli

    monkeypatch.setattr(gate_cli, "compiler_llm", lambda *_a, **_k: None)

    result = _invoke("verify", CART, "--dir", str(todo_app))
    out = " ".join(result.output.split())

    assert result.exit_code == 2, result.output
    assert "NEEDS ACTION" in out and "PASS" not in out
    assert NOT_DRAFTED in out and "no drafting model is configured" in out and "contexer setup" in out
    assert "The model did not return usable checks" not in out  # there was no model to return anything
    assert "contexer contract approve" not in out  # approving checks from fixed rules is not the next step
    decision = _decision(todo_app)
    assert decision["outcome"] == "needs_action" and decision["verified"] == 1  # the page did load clean
    assert NOT_DRAFTED in decision["reasons"][0] and "contexer setup" in decision["reasons"][0]


def test_verify_goal_json_says_needs_action_when_the_model_cannot_be_reached(
    todo_app: Path, monkeypatch: pytest.MonkeyPatch, fake_llm
) -> None:
    from contexer.cli import gate_cli
    from contexer.llm.base import LLMNetworkError

    down = "Network error communicating with Ollama (local): Connection error."
    monkeypatch.setattr(gate_cli, "compiler_llm", lambda *_a, **_k: fake_llm(LLMNetworkError(down), LLMNetworkError(down)))

    result = _invoke("verify", CART, "--dir", str(todo_app), "--json")

    assert result.exit_code == 2, result.output
    decision = json.loads(result.stdout)["decision"]
    assert decision["outcome"] == "needs_action"
    assert NOT_DRAFTED in decision["reasons"][0] and down.rstrip(".") in decision["reasons"][0]
    assert "contexer doctor" in decision["reasons"][0]
    assert _decision(todo_app) == decision  # the evidence on disk says the same


def test_verify_of_an_approved_contract_is_unchanged_even_when_rules_drafted_it(todo_app: Path) -> None:
    result = _invoke("verify", "--contract", "todo-basics", "--dir", str(todo_app))
    assert result.exit_code == 0, result.output
    assert _decision(todo_app)["outcome"] == "pass" and _decision(todo_app)["verified"] == 7

    # A person read and approved these checks: where they came from is no longer the question.
    store = ContractStore(todo_app)
    store.save(store.load("todo-basics").model_copy(update={"source": "rules", "approval": None}))
    store.approve("todo-basics", by="tester")
    result = _invoke("verify", "--contract", "todo-basics", "--dir", str(todo_app))
    assert result.exit_code == 0, result.output
    assert _decision(todo_app)["outcome"] == "pass" and _decision(todo_app)["reasons"] == []


def test_drafting_or_verifying_the_same_goal_again_leaves_one_draft(todo_app: Path, monkeypatch: pytest.MonkeyPatch, fake_llm) -> None:
    """DX-20: two runs, a `contract draft` and a `verify GOAL` of one goal left four contracts, numbered -2 to -4."""
    from contexer.cli import gate_cli

    heading = {"steps": [], "expect": [{"kind": "visible", "target": {"role": "heading", "name": "Todo"}}]}
    reply = json.dumps({"summary": "todo", "acceptance_criteria": [{"id": "heading", "description": "The heading says Todo", "check": heading}]})
    monkeypatch.setattr(gate_cli, "compiler_llm", lambda *_a, **_k: fake_llm(reply))
    goal = "The page has a heading that says Todo"

    for command in (("contract", "draft", goal), ("contract", "draft", goal), ("verify", goal)):
        result = _invoke(*command, "--dir", str(todo_app))
        assert result.exit_code == 0, result.output
        drafts = [c for c in ContractStore(todo_app).list() if c.id != "todo-basics"]
        assert [(c.id, c.status) for c in drafts] == [("page-has-heading-says-todo", "draft")]

    # Once a person approved it, the next draft of that goal is a new contract: an approval is never overwritten.
    ContractStore(todo_app).approve("page-has-heading-says-todo", by="tester")
    assert _invoke("contract", "draft", goal, "--dir", str(todo_app)).exit_code == 0
    ids = {c.id for c in ContractStore(todo_app).list()} - {"todo-basics"}
    assert ids == {"page-has-heading-says-todo", "page-has-heading-says-todo-2"}


def test_an_agent_without_credit_gets_a_way_forward(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import shutil as _shutil

    from contexer.cli.run_cli import agent_hint
    from contexer.controller import RunOutcome

    no_credit = RunOutcome(
        run_id="r", contract_id="c", agent="claude-code", terminal="agent_error",
        reason="The coding agent did not complete: api_error: Credit balance is too low",
    )
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
    monkeypatch.setattr(_shutil, "which", lambda name: "opencode" if name == "opencode" else None)
    assert "--agent opencode" in (agent_hint(no_credit) or "")
    monkeypatch.setattr(_shutil, "which", lambda name: None)
    assert "npm i -g opencode-ai" in (agent_hint(no_credit) or "")
    monkeypatch.delenv("OPENROUTER_API_KEY")
    assert "--agent" in (agent_hint(no_credit) or "")
    # Other failures (a real bug in the work) get no account hint.
    failed = no_credit.model_copy(update={"terminal": "failed_checks", "reason": "Not all checks passed"})
    assert agent_hint(failed) is None
