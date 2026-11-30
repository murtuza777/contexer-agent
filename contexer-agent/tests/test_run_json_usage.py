"""COST-5: ``run.json`` says how much input each agent read from a cache and which model it used.

The models and the coding agent are scripted; the run, its ``run.json`` and its trace are real.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel
from typer.testing import CliRunner

from contexer.cli import app
from contexer.cli.runs_cli import run_stats
from contexer.controller import RunSettings
from contexer.controller.models import RunOutcome
from contexer.crew import AgentSpec, run_agent
from contexer.evidence.test_report import AgentUsage
from contexer.graph import GraphController
from tests.fakes import AgentScript, ScriptedChatModel, cached, calls, submit
from tests.loop_helpers import GOOD_JS, RecordingAgent, contract, copy_todo, fast_runner

pytestmark = pytest.mark.anyio


class _Answer(BaseModel):
    summary: str


def _plain(text: str) -> str:
    return " ".join(re.sub(r"\x1b\[[0-9;]*m", "", text).split())


async def test_an_agents_result_adds_up_its_cached_input_and_names_the_model_it_called(tmp_path: Path) -> None:
    spec = AgentSpec(name="tester", system_prompt="You test web apps.", output_schema=_Answer)
    model = ScriptedChatModel(cached(calls(("nothing", {})), 4), submit(summary="ok"), cached(submit(summary="ok"), 3))

    result = await run_agent(spec, model, [], "Go.", run_dir=tmp_path)

    assert result.status == "ok" and result.steps == 2
    # The second reply did not say: that adds nothing, and the sum stays within tokens_in.
    assert (result.tokens_in, result.tokens_cached) == (20, 4)
    assert result.model == "scripted-model"


async def test_an_agent_that_made_no_call_names_no_model(tmp_path: Path) -> None:
    spec = AgentSpec(name="tester", system_prompt="You test web apps.", output_schema=_Answer, max_steps=0)
    result = await run_agent(spec, ScriptedChatModel(), [], "Go.", run_dir=tmp_path)
    assert (result.steps, result.tokens_cached, result.model) == (0, 0, None)


async def _run(project: Path, agent: Any) -> RunOutcome:
    model = AgentScript(planner=[cached(submit(order=["Render the list, then the count."]), 6)])
    controller = GraphController(project, agent, RunSettings(max_repair_rounds=2), runner=fast_runner(), model=model)
    return await controller.run(contract(project))


async def test_run_json_carries_cached_tokens_and_the_model_per_agent_and_the_stats_agree(tmp_path: Path) -> None:
    project = copy_todo(tmp_path)
    outcome = await _run(project, RecordingAgent([{"app.js": GOOD_JS}]))

    assert outcome.terminal == "succeeded", outcome.reason
    saved = json.loads((Path(outcome.run_dir) / "run.json").read_text(encoding="utf-8"))
    planner = next(row for row in saved["agents"] if row["agent"] == "planner")
    assert (planner["tokens_in"], planner["tokens_cached"], planner["model"]) == (10, 6, "scripted-model")
    assert all(row["model"] == "scripted-model" for row in saved["agents"])
    assert saved["agent_model"] is None  # the scripted coding agent was given no model

    # `runs --stats` adds the same numbers up twice: from run.json, and per model from the trace.
    in_run_json = (sum(row["tokens_in"] for row in saved["agents"]), sum(row["tokens_cached"] for row in saved["agents"]))
    stats = run_stats(project)
    assert (stats.tokens_in, stats.tokens_cached) == in_run_json and stats.tokens_cached == 6
    [by_model] = stats.by_model
    assert (by_model.model, by_model.tokens_in, by_model.tokens_cached) == ("scripted-model", *in_run_json)

    shown = _plain(CliRunner().invoke(app, ["runs", "--stats", "--by", "model", "--dir", str(project)], env={"COLUMNS": "220"}).output)
    share = f"{6 / in_run_json[0]:.0%}"
    assert f"{in_run_json[0]:,} in ({share} read from cache)" in shown
    assert f"({share} cached)" in shown  # the model's row
    data = json.loads(CliRunner().invoke(app, ["runs", "--stats", "--json", "--dir", str(project)]).output)
    assert data["tokens_cached"] == 6 and data["by_model"][0]["tokens_cached"] == 6


async def test_run_json_names_the_model_the_coding_agent_was_given(tmp_path: Path) -> None:
    project = copy_todo(tmp_path)
    agent = RecordingAgent([{"app.js": GOOD_JS}])
    agent.model = "sonnet-x"

    outcome = await _run(project, agent)

    assert outcome.agent_model == "sonnet-x"
    assert json.loads((Path(outcome.run_dir) / "run.json").read_text(encoding="utf-8"))["agent_model"] == "sonnet-x"


def test_each_adapter_says_which_model_it_was_given(monkeypatch: pytest.MonkeyPatch) -> None:
    from contexer.agents import create_agent
    from contexer.agents.opencode_agent import OpenCodeAgent

    assert create_agent("claude-code", "opus").model == "opus"
    assert create_agent("claude-code").model is None  # Claude Code's own default
    assert create_agent("codex", "gpt-x").model == "gpt-x" and create_agent("codex").model is None
    # OpenCode has no default of its own that Contexer could leave to it: the adapter always names one.
    opencode = OpenCodeAgent(model="azure/gpt-x", start_server=False)
    assert opencode.model == "azure/gpt-x" and opencode.describe() == "opencode (azure/gpt-x)"


def test_a_run_json_from_before_the_cached_tokens_and_the_model_still_loads() -> None:
    old = {
        "run_id": "20261126-100000-aaaa",
        "contract_id": "todo-basics",
        "agent": "claude-code",
        "terminal": "succeeded",
        "engine": "graph",
        "cost_usd": 1.0,
        "agents": [{"agent": "planner", "steps": 1, "tokens_in": 10, "tokens_out": 5, "cost_usd": None, "repaired_calls": 0}],
        "triage": [{"move": "stop", "reason": "A check fails.", "steps": 1, "tokens_in": 10, "tokens_out": 5, "cost_usd": None}],
    }
    outcome = RunOutcome.model_validate(old)
    [planner] = outcome.agents
    assert (planner.tokens_in, planner.tokens_cached, planner.model) == (10, 0, None)
    assert outcome.agent_model is None
    assert AgentUsage.model_validate({"agent": "tester"}).tokens_cached == 0


def test_stats_read_an_old_run_json_and_a_trace_that_does_not_say_what_was_cached(tmp_path: Path) -> None:
    folder = tmp_path / ".contexer" / "runs" / "20261126-100000-aaaa"
    folder.mkdir(parents=True)
    agents = [{"agent": "planner", "tokens_in": 1000, "tokens_out": 100, "cost_usd": 0.1}]
    run = {"terminal": "succeeded", "attempts": [{}], "cost_usd": 1.0, "crew_cost_usd": 0.1, "agents": agents}
    (folder / "run.json").write_text(json.dumps(run), encoding="utf-8")
    call = {
        "event": "model", "gen_ai.agent.name": "planner", "gen_ai.provider.name": "azure", "gen_ai.request.model": "gpt-a",
        "gen_ai.usage.input_tokens": 1000, "gen_ai.usage.output_tokens": 100, "gen_ai.usage.cache_read.input_tokens": None,
        "contexer.cost_usd": 0.1,
    }  # fmt: skip
    (folder / "trace.jsonl").write_text(json.dumps(call) + "\n", encoding="utf-8")

    stats = run_stats(tmp_path)
    assert (stats.tokens_in, stats.tokens_out, stats.tokens_cached) == (1000, 100, 0)
    assert stats.by_model[0].tokens_cached == 0
    shown = _plain(CliRunner().invoke(app, ["runs", "--stats", "--by", "model", "--dir", str(tmp_path)], env={"COLUMNS": "220"}).output)
    assert "1,000 in · 100 out" in shown and "cache" not in shown  # nothing said is not shown as 0%
