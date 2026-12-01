"""REL-14: the hand-over says what was proven, and checks its base first.

Seen on a real project (2026-12-02, `contexer run ... --yes --pr`):

* the commit said "proved all 6 checks" while 9 were replayed and 3 earlier ones were failing before the change;
* the base branch was only on the person's machine, and 19 minutes later GitHub refused the pull request;
* the warning named the earlier checks that were failing and kept why to the evidence file.

No browser and no model: outcomes are built by hand, git is real, the remote is a bare repository.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from contexer.cli import app as cli
from contexer.cli import run_cli
from contexer.cli.issue_cli import _result_headline
from contexer.contract.models import Contract
from contexer.controller import RunOutcome
from contexer.evidence.report import render_report
from contexer.gate.models import AgentRunSummary, ContractOutcome, GateDecision, RunResult
from contexer.github.handoff import HandoffError, _commit_message, hand_off, plan_handoff, pull_request_body
from contexer.github.status import status_description
from contexer.graph import facts
from contexer.verification.checks import CheckResult
from contexer.verification.models import CriterionResult, VerificationResult
from tests.loop_helpers import CONTRACT_ID, GOOD_JS, copy_todo
from tests.test_handoff import FakeGitHub

STALE = ["signin/form-shows", "signin/wrong-password", "signin/forgot-link"]
_ALL = re.compile(r"\ball\b", re.IGNORECASE)
_CLOSES = re.compile(r"\b(close[sd]?|fix(e[sd])?|resolve[sd]?)\b[\s:]*(\S+)?#\d", re.IGNORECASE)
SIGNED_IN = 'it started signed in with the [auth] account: if the check is about a signed-out visitor, give it "login": false and approve it again'


def git(cwd: Path, *args: str) -> str:
    out = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8", check=True)
    return out.stdout.strip()


def outcome_with(decision: GateDecision, terminal: str = "succeeded", **fields: Any) -> tuple[RunOutcome, Contract]:
    """A run that ended with ``decision``, and the contract it built."""
    contract = Contract(id="c1", goal="The dashboard shows the last sign-in")
    final = RunResult(run_id="r1", project_dir=".", started_at="", decision=decision, contracts=[ContractOutcome(contract=contract)])
    outcome = RunOutcome(run_id="r1", contract_id="c1", agent="scripted", terminal=terminal, reason="", final=final, **fields)  # type: ignore[arg-type]
    return outcome, contract


# -- 1. no false "all" ------------------------------------------------------------------------------


def test_a_commit_with_earlier_checks_that_were_failing_says_six_of_nine_and_never_all() -> None:
    outcome, contract = outcome_with(GateDecision(outcome="pass", verified=6, stale=STALE))
    message = _commit_message(outcome, contract)
    assert not _ALL.search(message), message
    assert "proved 6 of 9 checks in Chromium" in message
    assert "3 earlier checks were already failing before this change" in message and "not proven" in message
    for label in STALE:  # what was failing is named
        assert label in message
    written = [line for line in message.splitlines() if line.strip()]
    assert len(written) == 2  # a subject and one line of proof


def test_a_clean_run_keeps_the_simple_line() -> None:
    outcome, contract = outcome_with(GateDecision(outcome="pass", verified=6))
    message = _commit_message(outcome, contract)
    assert "Contexer proved all 6 checks in Chromium (contract c1, run r1)." in message
    assert "already failing" not in message and " of " not in message.splitlines()[-1]


def test_a_check_that_was_judged_and_not_proven_is_not_counted_as_all() -> None:
    outcome, contract = outcome_with(GateDecision(outcome="pass", verified=6, advisory=1))
    message = _commit_message(outcome, contract)
    assert not _ALL.search(message) and "proved 6 of 7 checks" in message and "judged" in message
    body = pull_request_body(outcome, contract)
    assert "**All " not in body and "6 of 7 checks proven in a real browser" in body
    clean = pull_request_body(*outcome_with(GateDecision(outcome="pass", verified=6)))
    assert "**All 6 checks proven in a real browser.**" in clean


def test_many_failing_checks_are_counted_and_only_the_first_are_named() -> None:
    many = [f"old/check-{n}" for n in range(12)]
    outcome, contract = outcome_with(GateDecision(outcome="pass", verified=2, stale=many))
    proof = _commit_message(outcome, contract).splitlines()[-1]
    assert "proved 2 of 14 checks" in proof and "12 earlier checks were already failing" in proof
    assert "old/check-0" in proof and "old/check-11" not in proof and "7 more" in proof


@pytest.fixture
def checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A committed project on main with a bare remote that has main, as a run finds it."""
    remote = tmp_path / "remote.git"
    git(tmp_path, "init", "--quiet", "--bare", str(remote))
    root = tmp_path / "work"
    root.mkdir()
    git(root, "init", "--quiet", "-b", "main")
    for key, value in (("user.name", "Dev"), ("user.email", "dev@example.com"), ("core.autocrlf", "false")):
        git(root, "config", key, value)
    (root / "app.js").write_text("let count = 0;\n", encoding="utf-8")
    git(root, "add", "-A")
    git(root, "commit", "--quiet", "-m", "app")
    git(root, "remote", "add", "origin", str(remote))
    git(root, "push", "--quiet", "-u", "origin", "main")
    monkeypatch.setenv("GITHUB_REPOSITORY", "acme/todo")
    monkeypatch.setenv("GITHUB_TOKEN", "test-token")
    for name in ("GITHUB_ACTIONS", "GITHUB_RUN_ID", "GITHUB_SERVER_URL"):
        monkeypatch.delenv(name, raising=False)
    return root


def test_the_ids_of_failing_checks_cannot_add_a_trailer_or_close_an_issue(checkout: Path) -> None:
    hostile = [
        "old/a\nSigned-off-by: Mallory <m@example.com>",
        "old/closes #12",
        "old/b\n\nCo-authored-by: Mallory <m@example.com>\nFixes: acme/other#14",
    ]
    plan = plan_handoff(checkout)
    (checkout / "app.js").write_text("let count = 1;\n", encoding="utf-8")
    outcome, contract = outcome_with(GateDecision(outcome="pass", verified=6, stale=hostile), changed_files=["app.js"])
    github = FakeGitHub()
    handoff = hand_off(plan, outcome, contract, issue=7, client_factory=github.factory)
    assert handoff is not None and handoff.is_pull_request, handoff
    message = git(checkout, "log", "-1", "--format=%B")
    written = [line for line in message.splitlines() if line.strip()]
    assert len(written) == 2 and "Signed-off-by" in written[1] and "6 of 9 checks" in written[1]  # shown, on the one line
    assert not _CLOSES.search(message) and not re.search(r"#\d", message), message
    parsed = subprocess.run(
        ["git", "interpret-trailers", "--parse"], cwd=checkout, input=message, capture_output=True, text=True, encoding="utf-8", check=True
    )
    assert parsed.stdout.strip() == ""  # git reads no trailer in it


def test_the_issue_comment_says_six_of_nine_and_a_clean_run_says_all() -> None:
    outcome, _ = outcome_with(GateDecision(outcome="pass", verified=6, stale=STALE))
    headline, _footer = _result_headline(outcome, None, None)
    assert not _ALL.search(headline), headline
    assert "6 of 9 checks proven in a real browser" in headline and "3 earlier checks were already failing" in headline
    clean, _ = _result_headline(outcome_with(GateDecision(outcome="pass", verified=6))[0], None, None)
    assert clean == "✅ Done: all 6 checks proven in a real browser"


def test_the_commit_status_says_all_only_when_every_check_was_proven() -> None:
    assert status_description(GateDecision(outcome="pass", verified=6)).startswith("All checks proven in a browser: 6 verified")
    for decision in (GateDecision(outcome="pass", verified=6, stale=STALE), GateDecision(outcome="pass", verified=6, advisory=2)):
        text = status_description(decision)
        assert not _ALL.search(text) and len(text) <= 140, text
        assert text.startswith(f"6 of {decision.total} checks proven in a browser")
    assert "3 already failing before" in status_description(GateDecision(outcome="pass", verified=6, stale=STALE))


def test_the_report_does_not_say_every_check_beside_checks_that_were_failing() -> None:
    def report(decision: GateDecision) -> str:
        run = AgentRunSummary(agent="scripted", terminal="succeeded", reason="")
        return render_report(RunResult(run_id="r1", project_dir="app", started_at="", decision=decision, agent_run=run))

    stale = report(GateDecision(outcome="pass", verified=6, stale=STALE))
    assert "Every check proven" not in stale and "6 of 9 checks proven" in stale
    assert "Every check proven" in report(GateDecision(outcome="pass", verified=6))


# -- 2. the base branch is looked for on the remote before anything is spent --------------------------


def test_a_base_that_is_only_on_this_machine_is_refused_with_the_command_that_pushes_it(checkout: Path) -> None:
    git(checkout, "switch", "--quiet", "-c", "feature/sign-in")
    with pytest.raises(HandoffError) as refused:
        plan_handoff(checkout)
    said = str(refused.value)
    assert "feature/sign-in" in said and "origin" in said
    assert "`git push -u origin feature/sign-in`" in said

    git(checkout, "push", "--quiet", "-u", "origin", "feature/sign-in")
    plan = plan_handoff(checkout)  # as before
    assert (plan.base, plan.remote, plan.repo) == ("feature/sign-in", "origin", "acme/todo")
    assert plan.warnings == []


def test_a_branch_whose_name_only_ends_like_the_base_is_not_taken_for_it(checkout: Path) -> None:
    git(checkout, "switch", "--quiet", "-c", "team/next")
    git(checkout, "push", "--quiet", "origin", "team/next")
    git(checkout, "switch", "--quiet", "-c", "next")
    with pytest.raises(HandoffError, match="git push -u origin next"):
        plan_handoff(checkout)


def test_commits_on_the_base_that_were_not_pushed_are_said_and_do_not_stop_the_run(checkout: Path) -> None:
    (checkout / "app.js").write_text("let count = 5;\n", encoding="utf-8")
    git(checkout, "commit", "--quiet", "-am", "local work")
    plan = plan_handoff(checkout)
    assert len(plan.warnings) == 1
    assert "1 commit" in plan.warnings[0] and "`git push origin main`" in plan.warnings[0]


def test_a_base_that_is_behind_the_remote_plans_without_a_word(checkout: Path, tmp_path: Path) -> None:
    other = tmp_path / "other"
    git(tmp_path, "clone", "--quiet", "--branch", "main", str(tmp_path / "remote.git"), str(other))
    for key, value in (("user.name", "Dev"), ("user.email", "dev@example.com")):
        git(other, "config", key, value)
    (other / "more.js").write_text("// a teammate's work\n", encoding="utf-8")
    git(other, "add", "-A")
    git(other, "commit", "--quiet", "-m", "more")
    git(other, "push", "--quiet", "origin", "main")
    plan = plan_handoff(checkout)  # this checkout has not fetched it
    assert plan.base == "main" and plan.warnings == []


def test_a_remote_that_cannot_be_reached_does_not_stop_the_run_and_is_said(checkout: Path, tmp_path: Path) -> None:
    git(checkout, "remote", "set-url", "origin", str(tmp_path / "gone.git"))
    plan = plan_handoff(checkout)  # as a run without a network: the push is where it would fail, as before
    assert plan.base == "main" and plan.remote == "origin"
    assert len(plan.warnings) == 1 and "origin" in plan.warnings[0] and "main" in plan.warnings[0]


def test_a_checkout_with_no_remote_plans_as_before(checkout: Path) -> None:
    git(checkout, "remote", "remove", "origin")
    plan = plan_handoff(checkout)
    assert plan.remote is None and plan.warnings == []


@pytest.fixture
def local_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The todo app committed on a branch its remote does not have."""
    monkeypatch.delenv("CONTEXER_ENGINE", raising=False)
    project = copy_todo(tmp_path)
    remote = tmp_path / "remote.git"
    git(tmp_path, "init", "--quiet", "--bare", str(remote))
    git(project, "init", "--quiet", "-b", "main")
    for key, value in (("user.name", "Dev"), ("user.email", "dev@example.com"), ("core.autocrlf", "false")):
        git(project, "config", key, value)
    git(project, "add", "-A", "--", ".", ":!.env")
    git(project, "commit", "--quiet", "-m", "todo app")
    git(project, "remote", "add", "origin", str(remote))
    git(project, "push", "--quiet", "-u", "origin", "main")
    git(project, "switch", "--quiet", "-c", "local-only")
    return project


@pytest.mark.parametrize("args", [["--contract", CONTRACT_ID, "--pr"], ["--issue", "7"]])
def test_the_run_command_refuses_before_any_model_or_agent_is_called(
    local_only: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, args: list[str]
) -> None:
    called: list[str] = []

    def never(name: str) -> Any:
        def record(*_a: Any, **_k: Any) -> None:
            called.append(name)

        return record

    for name in ("compiler_llm", "crew_model", "create_agent", "issue_goal"):
        monkeypatch.setattr(run_cli, name, never(name))
    turns = tmp_path / "turns.json"
    turns.write_text(json.dumps([{"app.js": GOOD_JS}]), encoding="utf-8")
    result = CliRunner().invoke(cli, ["run", "--dir", str(local_only), "--agent", "scripted", "--model", str(turns), *args])
    out = " ".join(re.sub(r"\x1b\[[0-9;]*m", "", result.output).split())
    assert result.exit_code == 3, result.output
    assert "Cannot open a pull request" in out and "git push -u origin local-only" in out
    assert called == []  # no model, no coding agent, no call to GitHub
    assert not (local_only / ".contexer" / "runs").exists()


def test_the_run_command_says_what_the_plan_warns_of_before_it_starts(local_only: Path) -> None:
    git(local_only, "push", "--quiet", "-u", "origin", "local-only")
    (local_only / "notes.md").write_text("not pushed\n", encoding="utf-8")
    git(local_only, "add", "notes.md")
    git(local_only, "commit", "--quiet", "-m", "local work")
    # A contract that does not exist ends the command right after the plan, with nothing run.
    result = CliRunner().invoke(cli, ["run", "--dir", str(local_only), "--agent", "scripted", "--contract", "no-such-contract", "--pr"])
    out = " ".join(re.sub(r"\x1b\[[0-9;]*m", "", result.output).split())
    assert result.exit_code == 2, result.output
    assert "local-only has 1 commit that origin does not have" in out and "git push origin local-only" in out


# -- 3. the warning about earlier failing checks says why ---------------------------------------------


def _failed(check_id: str, *, redirect: str = "", advice: str = "", got: str = "nothing") -> CriterionResult:
    result = CheckResult(criterion_id=check_id, passed=False, redirect=redirect, redirect_advice=advice)
    evidence = f'expected text "Sign in", got {got}'
    return CriterionResult(criterion_id=check_id, description=check_id, passed=False, evidence=evidence, method="assertion", check_result=result)


def _baseline(rows: dict[str, list[CriterionResult]]) -> RunResult:
    held = [
        ContractOutcome(contract=Contract(id=cid, goal="g"), verification=VerificationResult(passed=False, criteria_results=results))
        for cid, results in rows.items()
    ]
    return RunResult(run_id="r1/baseline", project_dir=".", started_at="", decision=GateDecision(outcome="fail"), contracts=held)


def test_three_checks_that_failed_for_one_reason_print_the_reason_once() -> None:
    moved = {"redirect": "from /login to /app", "advice": SIGNED_IN}
    result = _baseline({"signin": [_failed("form-shows", **moved), _failed("wrong-password", **moved), _failed("forgot-link", **moved)]})
    passed, failing = facts.baseline_checks(result)
    assert passed == [] and failing == STALE
    line = facts.already_failing_line(result)
    assert line.startswith("3 earlier checks were already failing before this change: " + ", ".join(STALE))
    assert "not counted against it, and not proven" in line
    assert line.count("the app sent the browser from /login to /app before the check did anything there") == 1
    assert line.count(SIGNED_IN) == 1
    assert len(line) < 520  # one line a person reads, not the evidence file


def test_two_reasons_are_each_said_once_with_the_checks_they_are_about() -> None:
    moved = {"redirect": "from /login to /app", "advice": SIGNED_IN}
    result = _baseline({
        "signin": [_failed("form-shows", **moved), _failed("wrong-password", **moved)],
        "cart": [_failed("total", got='"3 items"')],
    })  # fmt: skip
    line = facts.already_failing_line(result)
    assert line.count(SIGNED_IN) == 1 and line.count('got "3 items"') == 1
    why = line.split("Why: ", 1)[1]
    assert why.index("signin/form-shows, signin/wrong-password") < why.index("cart/total")  # the reason most checks share comes first
    assert why.index(SIGNED_IN) < why.index("signin/form-shows, signin/wrong-password") < why.index('got "3 items"')


def test_many_different_reasons_are_cut_short_and_the_evidence_file_is_named() -> None:
    result = _baseline({"old": [_failed(f"check-{n}", got=f'"{n} left"') for n in range(6)]})
    line = facts.already_failing_line(result)
    assert line.startswith("6 earlier checks were already failing before this change")
    assert line.count("expected text") == 3 and "3 more" in line and "baseline/run-result.json" in line


def test_a_check_that_passed_or_was_only_judged_is_not_among_them() -> None:
    judged = CriterionResult(criterion_id="looks-right", description="d", passed=False, method="judgment")
    held = CriterionResult(criterion_id="loads", description="d", passed=True, method="assertion")
    result = _baseline({"old": [judged, held, _failed("total")]})
    assert facts.baseline_checks(result) == (["old/loads"], ["old/total"])
    assert facts.already_failing_line(result).startswith("1 earlier check was already failing before this change: old/total. It is not counted")
    assert facts.already_failing_line(_baseline({"old": [held]})) == ""
