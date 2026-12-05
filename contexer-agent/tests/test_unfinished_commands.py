"""What did not finish is said (REL-15).

A run on a real app ended "Succeeded, Every check proven in the browser." while the coding turn had been
stopped at its time limit and the project's own `npm run test` had timed out in the review. Afterwards the
project's tests failed. Every check was proven; nothing else was known, and nothing said so.

A project command that did not finish, or could not be run, is a note code wrote, is kept in ``run.json``,
and is in the last line of the run. So is a coding turn that was stopped at its time limit.
"""

from __future__ import annotations

import io
import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from contexer.agents import AgentTurn
from contexer.cli import app as cli
from contexer.cli import run_cli, term
from contexer.config.project import ProjectConfigError, load_project_config
from contexer.controller import RunSettings
from contexer.controller.models import RunOutcome
from contexer.crew import reviewer
from contexer.crew.reviewer import (
    DEFAULT_COMMAND_TIMEOUT,
    CommandRun,
    ProjectCommand,
    ReviewNote,
    blocking_notes,
    command_caveats,
    holds_pull_request,
    project_commands,
    review,
    review_section,
)
from contexer.github.handoff import pull_request_body
from contexer.graph import GraphController
from tests.loop_helpers import CONTRACT_ID, COUNT_BUG_JS, GOOD_JS, RecordingAgent, contract, copy_todo, fast_runner

pytestmark = pytest.mark.anyio

BARE = "Every check proven in the browser."
DIFF = "\n".join(["diff --git a/src/cart.js b/src/cart.js", "--- a/src/cart.js", "+++ b/src/cart.js", "@@ -1,0 +1,1 @@", "+const total = 1;", ""])
LEAK = 'const SERVICE_KEY = "' + "q7Rk2ZpX9vLm" + "4TnB8sWd3Yf6" + '";\n'


def _package(folder: Path, scripts: dict[str, str]) -> None:
    (folder / "package.json").write_text(json.dumps({"name": "shop", "scripts": scripts}), encoding="utf-8")


def _ran(status: str, name: str = "test", seconds: float = 2.0, limit: float | None = 180.0, tail: str = "") -> CommandRun:
    return CommandRun(name=name, command=f"npm run {name}", status=status, seconds=seconds, limit=limit, output_tail=tail)  # type: ignore[arg-type]


def _scripted_commands(monkeypatch: pytest.MonkeyPatch, runs: list[CommandRun]) -> list[float]:
    """The project has these commands and they ended like this. Returns the time limits the review gave them."""
    limits: list[float] = []

    def ran(_project: Path, _commands: Any, timeout: float = DEFAULT_COMMAND_TIMEOUT) -> list[CommandRun]:
        limits.append(timeout)
        return [run.model_copy(update={"limit": timeout if run.status != "not_run" else None}) for run in runs]

    monkeypatch.setattr(reviewer, "project_commands", lambda _project: [ProjectCommand(name=r.name, argv=["true"]) for r in runs])
    monkeypatch.setattr(reviewer, "run_commands", ran)
    return limits


# -- the review: a command that did not finish is a fact, and not a repair ---------------------------


@pytest.mark.skipif(shutil.which("npm") is None, reason="needs npm")
async def test_a_test_script_that_outlasts_its_limit_is_a_backed_note_that_holds_the_pull_request(tmp_path: Path) -> None:
    _package(tmp_path, {"test": 'node -e "setTimeout(() => {}, 60000)"'})
    result = await review(DIFF, tmp_path, None, command_timeout=1, lookup=None)

    [run] = result.commands
    assert (run.name, run.status, run.limit) == ("test", "timed_out", 1) and run.seconds >= 1
    [note] = result.notes
    assert note.backed and note.source == "command" and note.category == "tests" and note.unfinished
    assert "`npm run test`" in note.explanation and "1 s" in note.explanation  # the command and its limit
    assert "not known to pass" in note.explanation
    assert result.holds_pull_request  # a pull request stays a draft
    assert result.blocking == [] and review_section(result.notes) == ""  # a slow suite is not the coding agent's to fix
    kept = run.model_dump(mode="json")
    assert (kept["command"], kept["status"], kept["limit"]) == ("npm run test", "timed_out", 1.0) and kept["seconds"] >= 1


async def test_a_timed_out_command_holds_the_pull_request_and_starts_no_repair(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    limits = _scripted_commands(monkeypatch, [_ran("timed_out", tail="RUN v3.2.4\n 249 passed"), _ran("passed", "lint"), _ran("failed", "typecheck")])
    result = await review(DIFF, tmp_path, None, command_timeout=45, lookup=None)

    assert limits == [45]
    slow, failing = result.notes  # the higher severity first
    assert (slow.severity, slow.backed, slow.unfinished, slow.category) == ("high", True, True, "tests")
    assert "`npm run test` did not finish within 45 s" in slow.explanation and "[review] command_timeout" in slow.explanation
    assert "249 passed" in slow.evidence  # how far it got
    assert (failing.severity, failing.unfinished) == ("medium", False)
    assert holds_pull_request(result.notes)
    assert blocking_notes(result.notes) == [failing]  # a command that fails is still asked to be fixed; a slow one is not
    assert "did not finish" not in review_section(result.notes)


async def test_a_command_other_than_the_tests_that_does_not_finish_is_said_too(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _scripted_commands(monkeypatch, [_ran("passed"), _ran("timed_out", "lint")])
    result = await review(DIFF, tmp_path, None, command_timeout=30, lookup=None)
    [note] = result.notes
    assert note.category == "other" and "`npm run lint` did not finish within 30 s" in note.explanation
    assert command_caveats(result.commands) == ["`npm run lint` did not finish: it was stopped after 30 s, so it is not known to pass."]


async def test_commands_that_could_not_be_run_are_one_low_note_that_says_why(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _package(tmp_path, {"test": "vitest run", "lint": "eslint ."})
    monkeypatch.setattr(reviewer.shutil, "which", lambda _name: None)  # npm is not on this machine
    result = await review(DIFF, tmp_path, None, lookup=None)

    assert [(c.name, c.status, c.limit) for c in result.commands] == [("test", "not_run", None), ("lint", "not_run", None)]
    [note] = result.notes
    assert (note.severity, note.backed, note.source, note.unfinished) == ("low", True, "command", True)
    assert "`npm run test`, `npm run lint`" in note.explanation and "npm is not installed" in note.explanation
    assert not result.holds_pull_request and result.blocking == []  # nothing a person or an agent did wrong
    assert command_caveats(result.commands) == [
        "The project's own commands were not run (npm is not installed): `npm run test`, `npm run lint`. They are not known to pass."
    ]


def test_commands_that_passed_or_failed_leave_nothing_unsaid() -> None:
    assert command_caveats([_ran("passed"), _ran("failed", "lint")]) == []
    assert command_caveats([_ran("timed_out", limit=600)]) == [
        "The project's tests did not finish: `npm run test` was stopped after 600 s, so they are not known to pass."
    ]


def test_an_older_note_without_the_field_reads_as_before() -> None:
    note = ReviewNote.model_validate({"severity": "medium", "explanation": "x", "source": "command", "backed": True})
    assert not note.unfinished and blocking_notes([note]) == [note]


# -- the run: kept in run.json, and in the last line -----------------------------------------------


@pytest.fixture
def project(tmp_path: Path) -> Path:
    return copy_todo(tmp_path)


def _graph(project: Path, agent: Any, **kwargs: Any) -> GraphController:
    settings = RunSettings(max_repair_rounds=2, **kwargs.pop("settings", {}))
    return GraphController(project, agent, settings, runner=fast_runner(), **kwargs)


class StoppedAgent(RecordingAgent):
    """A scripted agent whose turns in ``stopped`` (1-based) write their files and are then cut off at the time limit."""

    def __init__(self, turns: list[dict[str, str | None]], stopped: set[int]) -> None:
        super().__init__(turns)
        self.stopped = stopped

    async def run_turn(self, workdir: Path, prompt: str, **kwargs: Any) -> AgentTurn:
        turn = await super().run_turn(workdir, prompt, **kwargs)
        if len(self.prompts) in self.stopped:
            return turn.model_copy(update={"status": "timeout", "error": "the agent turn timed out"})
        return turn


async def test_a_run_whose_test_command_timed_out_keeps_it_and_does_not_end_on_a_bare_success(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    limits = _scripted_commands(monkeypatch, [_ran("timed_out", seconds=30.2), _ran("passed", "lint", seconds=4.1)])
    events: list[tuple[str, str]] = []
    agent = RecordingAgent([{"app.js": GOOD_JS + "// tidied\n"}])
    graph = _graph(project, agent, settings={"command_timeout": 30}, on_event=lambda kind, message: events.append((kind, message)))
    outcome = await graph.run(contract(project))

    said = "The project's tests did not finish: `npm run test` was stopped after 30 s, so they are not known to pass."
    assert limits == [30]  # the run's own setting reaches the commands
    assert outcome.terminal == "succeeded" and outcome.exit_code == 0  # every check was proven: that did not change
    assert outcome.reason != BARE and outcome.reason == f"{BARE} {said}"
    assert outcome.caveats == [said]
    assert len(agent.prompts) == 1  # and no turn was spent on a slow suite
    assert [(n.severity, n.backed) for n in outcome.review] == [("high", True)] and holds_pull_request(outcome.review)
    assert ("strategy", said) in events  # said when it happened, not only at the end
    assert ("review", "Review: 1 note(s), 0 to fix") in events

    saved = json.loads((Path(outcome.run_dir) / "run.json").read_text(encoding="utf-8"))
    assert [(c["command"], c["status"], c["seconds"], c["limit"]) for c in saved["commands"]] == [
        ("npm run test", "timed_out", 30.2, 30.0),
        ("npm run lint", "passed", 4.1, 30.0),
    ]
    assert saved["caveats"] == [said] and saved["reason"].endswith(said)
    report = (Path(outcome.run_dir) / "report.html").read_text(encoding="utf-8")
    assert "npm run test" in report and "timed out after 30 s" in report and "not known to pass" in report
    body = pull_request_body(outcome, contract(project))
    assert "did not finish" in body and "not known to pass" in body


async def test_a_run_whose_coding_turn_was_stopped_at_its_time_limit_says_so(project: Path) -> None:
    events: list[tuple[str, str]] = []
    agent = StoppedAgent([{"app.js": GOOD_JS + "// tidied\n"}], stopped={1})
    graph = _graph(project, agent, settings={"turn_timeout": 420}, on_event=lambda kind, message: events.append((kind, message)))
    outcome = await graph.run(contract(project))

    said = "The coding agent was stopped at its time limit (420 s) in attempt 1, so its work may be unfinished."
    assert outcome.terminal == "succeeded" and outcome.attempts[0].agent.status == "timeout"
    assert outcome.reason == f"{BARE} {said}" and outcome.caveats == [said]
    assert any(kind == "strategy" and "stopped at its time limit (420 s)" in message for kind, message in events)
    saved = json.loads((Path(outcome.run_dir) / "run.json").read_text(encoding="utf-8"))
    assert saved["caveats"] == [said] and saved["attempts"][0]["agent"]["status"] == "timeout"
    assert said in pull_request_body(outcome, contract(project))


class SilentAgent(RecordingAgent):
    """Writes its files, and is then stopped by Contexer because its model sent nothing (OpenCode's silence limit)."""

    async def run_turn(self, workdir: Path, prompt: str, **kwargs: Any) -> AgentTurn:
        turn = await super().run_turn(workdir, prompt, **kwargs)
        error = "azure/gpt-5.4 sent nothing for 4m 00s, so the turn was stopped."
        return turn.model_copy(update={"status": "failed", "error": error, "stopped_early": "its model sent nothing for 4m 00s"})


async def test_a_run_whose_coding_turn_was_stopped_for_silence_says_so(project: Path) -> None:
    """Found in review before 0.9.1: such a turn ended as `failed`, so a pass on the files it had already
    changed carried no word that the agent never said it was done, where a time limit does."""
    events: list[tuple[str, str]] = []
    agent = SilentAgent([{"app.js": GOOD_JS + "// tidied\n"}])
    outcome = await _graph(project, agent, on_event=lambda kind, message: events.append((kind, message))).run(contract(project))

    said = "The coding agent was stopped in attempt 1 because its model sent nothing for 4m 00s, so its work may be unfinished."
    assert outcome.terminal == "succeeded" and outcome.caveats == [said]
    assert outcome.reason == f"{BARE} {said}"
    assert any(kind == "strategy" and "its model sent nothing for 4m 00s" in message for kind, message in events)


async def test_a_stopped_turn_is_still_said_when_a_repair_the_review_asked_for_follows_it(project: Path) -> None:
    # Attempt 1 is cut off and passes; the review asks for one repair of what code saw; attempt 2 completes.
    # Attempt 2 was asked to fix one line, not to finish what attempt 1 was doing.
    agent = StoppedAgent([{"app.js": LEAK + GOOD_JS}, {"app.js": GOOD_JS + "// tidied\n"}], stopped={1})
    outcome = await _graph(project, agent).run(contract(project))
    assert outcome.terminal == "succeeded" and outcome.best_attempt == 2
    assert outcome.caveats == ["The coding agent was stopped at its time limit (900 s) in attempt 1, so its work may be unfinished."]


async def test_a_stopped_turn_that_a_later_repair_finished_is_not_held_against_the_run(project: Path) -> None:
    # Attempt 1 is cut off and fails a check; attempt 2 is told what failed, completes and passes.
    agent = StoppedAgent([{"app.js": COUNT_BUG_JS}, {"app.js": GOOD_JS + "// tidied\n"}], stopped={1})
    outcome = await _graph(project, agent).run(contract(project))
    assert outcome.terminal == "succeeded" and outcome.best_attempt == 2
    assert outcome.reason == BARE and outcome.caveats == []


async def test_a_run_with_passing_commands_and_a_normal_turn_ends_as_it_always_did(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _scripted_commands(monkeypatch, [_ran("passed", seconds=12.5), _ran("passed", "lint", seconds=3.0)])
    events: list[tuple[str, str]] = []
    agent = RecordingAgent([{"app.js": GOOD_JS + "// tidied\n"}])
    outcome = await _graph(project, agent, on_event=lambda kind, message: events.append((kind, message))).run(contract(project))

    assert outcome.terminal == "succeeded" and outcome.reason == BARE
    assert outcome.caveats == [] and outcome.review == []
    assert not [message for kind, message in events if kind in ("strategy", "review")]
    saved = json.loads((Path(outcome.run_dir) / "run.json").read_text(encoding="utf-8"))
    assert [(c["command"], c["status"], c["seconds"]) for c in saved["commands"]] == [("npm run test", "passed", 12.5), ("npm run lint", "passed", 3.0)]
    assert "<h3>Review</h3>" not in (Path(outcome.run_dir) / "report.html").read_text(encoding="utf-8")


async def test_a_project_without_commands_ends_as_it_always_did(project: Path) -> None:
    outcome = await _graph(project, RecordingAgent([{"app.js": GOOD_JS + "// tidied\n"}])).run(contract(project))
    assert outcome.reason == BARE and outcome.caveats == [] and outcome.commands == []
    assert project_commands(project) == []


# -- the terminal ----------------------------------------------------------------------------------


def _last_line(outcome: RunOutcome, monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setattr(term, "_encodable", lambda char: True)
    out = io.StringIO()
    run_cli._render(term.plain_console(out), outcome)
    return next(line for line in out.getvalue().splitlines() if "Succeeded" in line)


def test_the_last_line_of_a_run_with_something_unfinished_is_a_warning_that_says_what(monkeypatch: pytest.MonkeyPatch) -> None:
    said = "The project's tests did not finish: `npm run test` was stopped after 600 s, so they are not known to pass."
    outcome = RunOutcome(
        run_id="r", contract_id="c", agent="opencode", terminal="succeeded", engine="graph", run_dir=".",
        reason=f"{BARE} {said}", caveats=[said],
    )  # fmt: skip
    assert _last_line(outcome, monkeypatch) == f"warning: Succeeded, {BARE} {said}"
    plain = outcome.model_copy(update={"reason": BARE, "caveats": []})
    assert _last_line(plain, monkeypatch) == f"ok: Succeeded, {BARE}"  # exactly what it prints today


def test_the_command_line_run_ends_on_what_did_not_finish_and_reads_its_limit_from_the_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("CONTEXER_ENGINE", raising=False)
    monkeypatch.setattr(run_cli, "compiler_llm", lambda *_a, **_k: None)
    monkeypatch.setattr(run_cli, "crew_model", lambda *_a, **_k: None)
    project = copy_todo(tmp_path)
    (project / "contexer.toml").write_text("[review]\ncommand_timeout = 7\n", encoding="utf-8")
    limits = _scripted_commands(monkeypatch, [_ran("timed_out", seconds=7.0)])
    turns = tmp_path / "turns.json"
    turns.write_text(json.dumps([{"app.js": GOOD_JS + "// tidied\n"}]), encoding="utf-8")

    result = CliRunner().invoke(
        cli, ["run", "--dir", str(project), "--agent", "scripted", "--model", str(turns), "--contract", CONTRACT_ID, "--plain"]
    )
    assert result.exit_code == 0, result.output
    assert limits == [7]
    lines = result.output.splitlines()
    said = "The project's tests did not finish: `npm run test` was stopped after 7 s, so they are not known to pass."
    assert f"  warning: {said}" in lines
    assert f"warning: Succeeded, {BARE} {said}" in lines
    assert not any(line.startswith("ok: Succeeded") for line in lines)


# -- the setting ---------------------------------------------------------------------------------------


def test_the_time_limit_is_ten_minutes_unless_the_project_says_otherwise(tmp_path: Path) -> None:
    assert DEFAULT_COMMAND_TIMEOUT == 600
    assert load_project_config(tmp_path).review.command_timeout == DEFAULT_COMMAND_TIMEOUT == RunSettings().command_timeout
    (tmp_path / "contexer.toml").write_text("[review]\ncommand_timeout = 1200\n", encoding="utf-8")
    assert load_project_config(tmp_path).review.command_timeout == 1200


@pytest.mark.parametrize("wrong", ["0", "-30", '"ten minutes"', "true"])
def test_a_time_limit_that_is_not_a_number_of_seconds_above_zero_is_refused(tmp_path: Path, wrong: str) -> None:
    (tmp_path / "contexer.toml").write_text(f"[review]\ncommand_timeout = {wrong}\n", encoding="utf-8")
    with pytest.raises(ProjectConfigError, match=r"\[review\] command_timeout"):
        load_project_config(tmp_path)


def test_a_misspelt_name_for_the_time_limit_is_refused(tmp_path: Path) -> None:
    (tmp_path / "contexer.toml").write_text("[review]\ncommand_timeouts = 300\n", encoding="utf-8")
    with pytest.raises(ProjectConfigError, match="command_timeouts"):
        load_project_config(tmp_path)
