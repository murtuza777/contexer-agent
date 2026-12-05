"""The errors of `contexer run` have one form: what happened and why, what to do next, and the exit code.

    x Cannot resume: no run '20260101-000000-abcd' ...
      Next: `contexer runs` lists the runs of this project and how each ended.
      Exit code 2.

No box around it, the same in a terminal and in a log, and with `--json` on stderr so stdout stays JSON.
"""

from __future__ import annotations

import io
import json
import os
import re
from pathlib import Path
from typing import Any

import pytest
from rich.console import Console
from typer.testing import CliRunner

from contexer.cli import app as cli
from contexer.cli import run_cli, term
from tests.loop_helpers import CONTRACT_ID, GOOD_JS, copy_todo

BOX = set("│╭╮╰╯─┌┐└┘")


def _plain(text: str) -> str:
    return " ".join(re.sub(r"\x1b\[[0-9;]*m", "", text).split())


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.delenv("CONTEXER_ENGINE", raising=False)
    monkeypatch.setattr(run_cli, "compiler_llm", lambda *_a, **_k: None)
    monkeypatch.setattr(run_cli, "crew_model", lambda *_a, **_k: None)
    return copy_todo(tmp_path)


def _run(project: Path, tmp_path: Path, *args: str) -> Any:
    turns = tmp_path / "turns.json"
    turns.write_text(json.dumps([{"app.js": GOOD_JS}]), encoding="utf-8")
    return CliRunner().invoke(cli, ["run", "--dir", str(project), "--agent", "scripted", "--model", str(turns), *args])


def _assert_form(output: str, what: str, code: int) -> str:
    """The error is three parts in order, and nothing is drawn around it. Returns the output on one line."""
    assert not BOX & set(output), output
    out = _plain(output)
    assert re.search(rf"{re.escape(what)}: .+ Next: .+ Exit code {code}\.$", out), out
    return out


def test_the_form_is_what_and_why_then_the_next_step_then_the_exit_code() -> None:
    console = Console(file=io.StringIO(), width=200, force_terminal=False, color_system=None)
    term.error(console, "Cannot resume", "no run 'x' in this project.", "`contexer runs` lists the runs.", 2)
    lines = console.file.getvalue().splitlines()  # type: ignore[attr-defined]
    assert [line[2:] if index == 0 else line for index, line in enumerate(lines)] == [
        "Cannot resume: no run 'x' in this project.",
        "  Next: `contexer runs` lists the runs.",
        "  Exit code 2.",
    ]


@pytest.mark.parametrize(
    ("args", "what", "said"),
    [
        ([], "Not started", "give a GOAL, --contract ID, --issue N or --resume RUN"),
        (["--contract", CONTRACT_ID, "--correct", "Make it blue"], "Not started", "--correct goes with --resume RUN"),
        (["--contract", CONTRACT_ID, "--screenshots"], "Not started", "--screenshots goes with --pr or --issue N"),
        (["--contract", CONTRACT_ID, "--json"], "Not started", "--json cannot stop to ask for an approval"),
        (["--contract", CONTRACT_ID, "--engine", "classic"], "Not started", "was removed in 0.5.0"),
        (["--contract", "no-such-contract"], "Not started", "No contract 'no-such-contract'"),
        (["--resume", "20260101-000000-abcd"], "Cannot resume", "20260101-000000-abcd"),
    ],
)
def test_an_error_before_or_at_the_start_of_a_run_has_the_form_and_exits_2(
    project: Path, tmp_path: Path, args: list[str], what: str, said: str
) -> None:
    result = _run(project, tmp_path, *args)
    assert result.exit_code == 2, result.output
    assert said in _assert_form(result.output, what, 2)


def test_an_agent_that_does_not_exist_is_said_in_the_form(project: Path) -> None:
    result = CliRunner().invoke(cli, ["run", "--dir", str(project), "--agent", "no-such-agent", "--contract", CONTRACT_ID])
    assert result.exit_code == 2, result.output
    assert "no-such-agent" in _assert_form(result.output, "Not started", 2)


def test_a_goal_with_no_model_to_draft_its_checks_stops_before_the_app_starts_and_names_setup(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """DX-20: before `contexer setup`, such a run started the app and a browser, saved checks from fixed rules
    under "The model did not return usable checks", and asked for them to be approved. `contexer test` said it."""
    from contexer.contract import ContractStore

    def never(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("the app was started for a run that cannot draft a check")

    before = [c.id for c in ContractStore(project).list()]
    with monkeypatch.context() as patched:
        patched.setattr(run_cli, "open_app", never)
        result = _run(project, tmp_path, "The page says hello")

    assert result.exit_code == 2, result.output
    out = _assert_form(result.output, "Not started", 2)
    assert "no model is configured" in out and "contexer setup" in out
    assert "ANTHROPIC_API_KEY, OPENAI_API_KEY or OPENROUTER_API_KEY" in out  # the sentence `contexer test` uses
    assert "Weak draft" not in out and "contract approve" not in out
    assert [c.id for c in ContractStore(project).list()] == before and not (project / ".contexer" / "runs").exists()

    # Checks that are already written need no model: the same project runs them.
    again = _run(project, tmp_path, "--contract", CONTRACT_ID, "--yes")
    assert "Not started" not in _plain(again.output)


def test_a_turns_file_that_cannot_be_used_gets_a_next_step_about_the_file(project: Path, tmp_path: Path) -> None:
    """DX-13: the next step named `--agent`, which was right, and pointed away from the file that was wrong."""
    turns = tmp_path / "turns.json"
    turns.write_text("not json", encoding="utf-8")
    result = CliRunner().invoke(
        cli, ["run", "--dir", str(project), "--agent", "scripted", "--model", str(turns), "--contract", CONTRACT_ID]
    )
    assert result.exit_code == 2, result.output
    out = _assert_form(result.output, "Not started", 2)
    # A long temp path is folded by the terminal, so the file's name is looked for with the folds taken out.
    assert "turns.json" in out.replace(" ", "") and "JSON list" in out.split("Next:")[1]
    assert "--agent takes" not in out


def test_opencode_with_no_model_to_build_with_is_refused_before_anything_is_drafted_or_spent(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Issue 181: such a run was sent OpenCode's free model and waited 15 minutes for nothing."""
    from contexer.contract import ContractStore
    from tests.opencode_models import nothing_chosen

    nothing_chosen(monkeypatch, tmp_path)
    monkeypatch.setenv("CONTEXER_LLM_PROVIDER", "ollama")  # Contexer's own model is on a provider OpenCode does not know
    monkeypatch.setenv("CONTEXER_LLM_MODEL", "qwen3")
    asked: list[str] = []
    monkeypatch.setattr(run_cli, "compiler_llm", lambda *_a, **_k: asked.append("the drafting model"))
    monkeypatch.setattr(run_cli, "crew_model", lambda *_a, **_k: asked.append("the model of Contexer's agents"))
    before = [c.id for c in ContractStore(project).list()]

    result = CliRunner().invoke(cli, ["run", "--dir", str(project), "--agent", "opencode", "Tasks can be added"])
    assert result.exit_code == 2, result.output
    out = _assert_form(result.output, "Not started", 2)
    assert (
        "Not started: OpenCode has no model to build with: none is named, and it has no provider for Contexer's own "
        "(Ollama (local) · qwen3) Next: name one with --model provider/model or [agent] model in contexer.toml, or save "
        "one with `contexer setup --agent opencode --agent-model provider/model`. Exit code 2."
    ) in out
    assert "nemotron" not in out  # the free model is not what happens instead
    assert asked == []  # no model was built, so none was called
    assert [c.id for c in ContractStore(project).list()] == before and not (project / ".contexer" / "runs").exists()

    # A model that is named starts the run's own refusals again: this one is past the coding agent.
    named = CliRunner().invoke(
        cli, ["run", "--dir", str(project), "--agent", "opencode", "--model", "groq/llama-x", "--contract", "no-such-contract"]
    )
    assert "No contract 'no-such-contract'" in _assert_form(named.output, "Not started", 2)


def test_a_project_another_run_is_working_in_is_said_in_the_form(project: Path, tmp_path: Path) -> None:
    from contexer.checkpoint import lock

    held = project / lock.LOCK_FILE
    held.parent.mkdir(parents=True, exist_ok=True)
    held.write_text(json.dumps({"pid": os.getpid(), "run": "20260101-000000-abcd"}), encoding="utf-8")
    result = _run(project, tmp_path, "--contract", CONTRACT_ID)
    assert result.exit_code == 2, result.output
    assert "20260101-000000-abcd is already working" in _assert_form(result.output, "Not started", 2)
    assert held.exists()  # the other run's lock is not taken away


def test_a_pull_request_that_cannot_be_opened_is_said_before_anything_runs_and_exits_3(project: Path, tmp_path: Path) -> None:
    result = _run(project, tmp_path, "--contract", CONTRACT_ID, "--pr")  # the fixture is not a git repository
    assert result.exit_code == 3, result.output
    _assert_form(result.output, "Cannot open a pull request", 3)
    assert not (project / ".contexer" / "runs").exists()


def test_with_json_an_error_goes_to_stderr_and_stdout_stays_json(project: Path, tmp_path: Path) -> None:
    result = _run(project, tmp_path, "--resume", "20260101-000000-abcd", "--json")
    assert result.exit_code == 2
    for line in result.stdout.splitlines():
        json.loads(line)
    assert "20260101-000000-abcd" in _assert_form(result.stderr, "Cannot resume", 2)
