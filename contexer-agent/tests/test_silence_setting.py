"""``[agent] silence_timeout``: how long a coding turn may go with nothing from the agent before it is ended.

The setting stands beside ``turn_timeout``. A run hands it to the coding agent with every turn; an adapter that
can tell a silent model from a long command acts on it (OpenCode: ``tests/test_opencode_silence.py``). When a
turn is ended that way and changed nothing, the run ends with the turn's own words as its reason.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from contexer.agents import AgentTurn, ScriptedAgent
from contexer.cli import app as cli
from contexer.cli import run_cli
from contexer.config.project import ProjectConfigError, load_project_config
from contexer.controller import RunSettings
from contexer.graph import GraphController
from contexer.graph.context import RunEvent
from tests.loop_helpers import CONTRACT_ID, GOOD_JS, RecordingAgent, contract, copy_todo, fast_runner

SILENT = (
    "opencode/nemotron-3.5-lightning-free sent nothing for 4m 00s, so the turn was stopped. "
    "The model may be rate-limited or not available: try another with --model, or run `contexer setup`."
)


def test_the_limit_is_four_minutes_unless_the_project_says_otherwise(tmp_path: Path) -> None:
    assert load_project_config(tmp_path).agent.silence_timeout == 240 == RunSettings().silence_timeout
    (tmp_path / "contexer.toml").write_text("[agent]\nsilence_timeout = 600\n", encoding="utf-8")
    assert load_project_config(tmp_path).agent.silence_timeout == 600
    (tmp_path / "contexer.toml").write_text("[agent]\nsilence_timeout = 0\n", encoding="utf-8")
    assert load_project_config(tmp_path).agent.silence_timeout == 0  # off: only turn_timeout ends a turn
    (tmp_path / "contexer.toml").write_text("[agent]\nsilence_timeout = -5\n", encoding="utf-8")
    with pytest.raises(ProjectConfigError, match=r"\[agent\] silence_timeout"):
        load_project_config(tmp_path)


def test_a_run_hands_the_projects_limit_to_the_coding_agent_with_every_turn(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CONTEXER_ENGINE", raising=False)
    monkeypatch.setattr(run_cli, "compiler_llm", lambda *_a, **_k: None)
    monkeypatch.setattr(run_cli, "crew_model", lambda *_a, **_k: None)
    given: list[Any] = []
    original = ScriptedAgent.run_turn

    async def noting(self: ScriptedAgent, workdir: Path, prompt: str, **kwargs: Any) -> AgentTurn:
        given.append((kwargs.get("timeout"), kwargs.get("silence_timeout")))
        return await original(self, workdir, prompt, **kwargs)

    monkeypatch.setattr(ScriptedAgent, "run_turn", noting)
    project = copy_todo(tmp_path)
    (project / "contexer.toml").write_text("[agent]\nturn_timeout = 420\nsilence_timeout = 75\n", encoding="utf-8")
    turns = tmp_path / "turns.json"
    turns.write_text(json.dumps([{"app.js": GOOD_JS + "// tidied\n"}]), encoding="utf-8")
    result = CliRunner().invoke(
        cli, ["run", "--dir", str(project), "--agent", "scripted", "--model", str(turns), "--contract", CONTRACT_ID, "--plain", "--no-review"]
    )
    assert result.exit_code == 0, result.output
    assert given == [(420, 75)]


@pytest.mark.anyio
async def test_a_turn_that_was_stopped_for_silence_ends_the_run_with_the_turns_own_words(tmp_path: Path) -> None:
    class _Silent(RecordingAgent):
        async def run_turn(self, workdir: Path, prompt: str, **kwargs: Any) -> Any:
            return AgentTurn(status="failed", session_id="ses_1", error=SILENT, duration_seconds=241.0)

    project = copy_todo(tmp_path)
    seen: list[RunEvent] = []
    outcome = await GraphController(
        project, _Silent([]), RunSettings(max_repair_rounds=2, review=False, plan=False), runner=fast_runner(), on_detail=seen.append
    ).run(contract(project))
    assert outcome.terminal == "agent_error"
    assert outcome.reason == f"The coding agent did not complete: {SILENT}"
    done = next(e for e in seen if e.kind == "agent-done")
    assert done.data["status"] == "failed" and SILENT in done.message
    assert len(outcome.attempts) == 1  # no repair turn is spent on a model that does not answer
