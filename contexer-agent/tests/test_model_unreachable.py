"""A model that cannot be reached is reported as that (DX-17).

Seen on 0.9.0 with a saved Ollama model and no Ollama running: `contexer run` ended "The Intent agent
drafted no check that can be executed ... Write the goal more concretely", and `contexer test` ended
"Could not test: Connection error." Neither said what could not be reached, and the first blamed the goal.

The scripted model fails the way a provider that is not there fails; no network is used.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from contexer.cli import app as cli
from contexer.cli import run_cli
from contexer.contract import ContractStore
from contexer.demo import create_demo_project
from contexer.llm.capabilities import ModelCapabilities, remember
from contexer.llm.chat import model_failed
from tests.fakes import AgentScript
from tests.loop_helpers import CONTRACT_ID, GOOD_JS, copy_todo

OLLAMA = "http://localhost:11434/v1"
GOAL = "Users can archive all tasks"
REFUSED = "Connection error."


class DownModel(AgentScript):
    """A chat model as `build_model` leaves one for a local Ollama: its name, and the address it calls."""

    model_name: str = "llama3"
    openai_api_base: str = OLLAMA


def _down(**queues: Any) -> DownModel:
    remember(ModelCapabilities(provider="ollama", model="llama3"), OLLAMA)  # what `build_model` records
    return DownModel(**queues)


def _plain(text: str) -> str:
    return " ".join(re.sub(r"\x1b\[[0-9;]*m", "", text).split())


def _names_the_model(text: str) -> None:
    assert "ollama model 'llama3'" in text and OLLAMA in text, text
    assert "Connection error" in text and "contexer doctor" in text and "contexer setup" in text, text


def test_the_sentence_names_the_provider_the_address_what_came_back_and_the_next_commands() -> None:
    said = model_failed(_down(), REFUSED)
    _names_the_model(said)
    assert ".." not in said  # the provider's own full stop is not doubled

    # A model nothing is known about (a test's own, a wrapper) is still named by what it is.
    assert "model 'scripted-model'" in model_failed(AgentScript(), "boom") and " at " not in model_failed(AgentScript(), "boom")


def test_run_says_the_model_did_not_answer_and_does_not_blame_the_goal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    project = copy_todo(tmp_path)
    (project / ".contexer" / "contracts" / f"{CONTRACT_ID}.json").unlink()
    monkeypatch.delenv("CONTEXER_ENGINE", raising=False)
    monkeypatch.setattr(run_cli, "compiler_llm", lambda *_a, **_k: None)
    monkeypatch.setattr(run_cli, "crew_model", lambda *_a, **_k: _down(intent=[ConnectionError(REFUSED)]))
    turns = tmp_path / "turns.json"
    turns.write_text(json.dumps([{"app.js": GOOD_JS}]), encoding="utf-8")

    result = CliRunner().invoke(cli, ["run", "--dir", str(project), "--agent", "scripted", "--model", str(turns), GOAL, "--yes"])
    out = _plain(result.output)

    assert result.exit_code == 2, result.output
    _names_the_model(out)
    assert "more concretely" not in out and "drafted no check" not in out
    assert ContractStore(project).list() == []  # nothing was drafted, so nothing is left to approve
    [folder] = [p for p in (project / ".contexer" / "runs").iterdir() if (p / "run.json").is_file()]
    recorded = json.loads((folder / "run.json").read_text(encoding="utf-8"))
    assert recorded["terminal"] == "needs_human"
    _names_the_model(recorded["reason"])
    assert (project / "app.js").read_text(encoding="utf-8") == GOOD_JS  # no coding turn was started


def test_contexer_test_says_which_model_could_not_be_reached(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    demo = create_demo_project(tmp_path / "demo")
    model = _down(intent=[ConnectionError(REFUSED)], tester=[ConnectionError(REFUSED)])
    monkeypatch.setattr("contexer.cli.test_cli.build_model", lambda *_a, **_k: model)

    result = CliRunner().invoke(cli, ["test", "Users can add and complete tasks", "--dir", str(demo), "--yes"])
    out = _plain(result.output)

    assert result.exit_code == 2, result.output
    assert "Could not test" in out
    _names_the_model(out)
    [folder] = (demo / ".contexer" / "runs").iterdir()
    data = json.loads((folder / "result.json").read_text(encoding="utf-8"))
    assert data["outcome"] == "could_not_test"
    _names_the_model(data["tester_error"])
