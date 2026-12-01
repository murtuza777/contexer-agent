"""REL-14: the hand-over says what was proven, and checks its base first.

Seen on a real project (2026-12-02, `contexer run ... --yes --pr`):

* the commit said "proved all 6 checks" while 9 were replayed and 3 earlier ones were failing before the change;
* the base branch was only on the person's machine, and 19 minutes later GitHub refused the pull request;
* the warning named the earlier checks that were failing and kept why to the evidence file.

No browser and no model: outcomes are built by hand, git is real, the remote is a bare repository.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Any

import pytest

from contexer.cli.issue_cli import _result_headline
from contexer.contract.models import Contract
from contexer.controller import RunOutcome
from contexer.evidence.report import render_report
from contexer.gate.models import AgentRunSummary, ContractOutcome, GateDecision, RunResult
from contexer.github.handoff import _commit_message, hand_off, plan_handoff, pull_request_body
from contexer.github.status import status_description
from tests.test_handoff import FakeGitHub

STALE = ["signin/form-shows", "signin/wrong-password", "signin/forgot-link"]
_ALL = re.compile(r"\ball\b", re.IGNORECASE)
_CLOSES = re.compile(r"\b(close[sd]?|fix(e[sd])?|resolve[sd]?)\b[\s:]*(\S+)?#\d", re.IGNORECASE)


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
