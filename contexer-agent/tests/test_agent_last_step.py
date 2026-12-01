"""An agent's last step is its answer (AGT-6).

Before the last model call an agent is allowed, the loop tells it so and offers it only ``submit``,
so what it read is handed in and not thrown away. No test here reaches a provider: the model is a
script, and what a real model class "would send" is read from the request it builds.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import httpx
import pytest
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import tool
from pydantic import BaseModel, Field

from contexer.config.settings import ContexerConfig
from contexer.contract import ContractStore
from contexer.crew import AgentSpec, run_agent
from contexer.crew.budget import Budget
from contexer.crew.planner import TaskBrief, plan_task
from contexer.crew.transcript import read_transcript
from contexer.llm.catalog import PROVIDERS
from contexer.llm.chat import chat_model
from tests.fakes import ScriptedChatModel, calls, says, submit

pytestmark = pytest.mark.anyio

FIXTURE = Path(__file__).resolve().parents[1] / "bench" / "fixtures" / "todo" / "app"


class Verdict(BaseModel):
    """What the test agent hands in."""

    summary: str
    bugs: int = Field(ge=0)


def _spec(**overrides: Any) -> AgentSpec:
    values: dict[str, Any] = {"name": "tester", "system_prompt": "You test web apps.", "output_schema": Verdict}
    return AgentSpec(**{**values, **overrides})


@tool
def look(page: str) -> str:
    """Describe a page of the app."""
    return f"{page}: a list with 2 tasks"


def _notices(messages: list[BaseMessage]) -> list[HumanMessage]:
    return [m for m in messages if isinstance(m, HumanMessage) and "last step" in str(m.content)]


def _events(run_dir: Path, agent: str = "tester") -> list[dict[str, Any]]:
    return read_transcript(run_dir / "agents" / f"{agent}.jsonl")


def _reads(count: int) -> list[AIMessage]:
    return [calls(("look", {"page": f"p{i}"})) for i in range(count)]


async def test_on_its_last_step_an_agent_is_told_so_and_offered_only_submit(tmp_path: Path) -> None:
    model = ScriptedChatModel(*_reads(2), submit(summary="two pages read", bugs=0))
    result = await run_agent(_spec(max_steps=3, max_output_tokens=1234), model, [look], "Go.", run_dir=tmp_path)

    assert result.status == "ok" and result.error == ""
    assert result.output == Verdict(summary="two pages read", bugs=0)
    assert (result.steps, result.tool_calls) == (3, 2)
    # Every tool on the steps before, and only `submit` on the last.
    assert model.offered == [["look", "submit"], ["look", "submit"], ["submit"]]
    # The steps before were sent no notice.
    assert not _notices(model.seen[0]) and not _notices(model.seen[1])
    # The last call ends with it, after the result of the read before: no message stands between a call and its result.
    *before, result_of_read, notice = model.seen[2]
    assert isinstance(result_of_read, ToolMessage) and result_of_read.content == "p1: a list with 2 tasks"
    assert isinstance(notice, HumanMessage)
    assert "last step" in notice.content and "`submit`" in notice.content
    assert _notices(model.seen[2]) == [notice]
    assert before[: len(model.seen[1])] == model.seen[1]  # nothing the provider had already read was changed
    assert isinstance(before[-1], AIMessage) and len(before) == len(model.seen[1]) + 1
    # The same options as every other call.
    assert model.options[2] == model.options[0] and model.options[2]["max_tokens"] == 1234
    assert notice in result.messages


async def test_the_transcript_says_the_notice_was_sent_and_which_tools_were_offered(tmp_path: Path) -> None:
    model = ScriptedChatModel(*_reads(2), submit(summary="two pages read", bugs=0))
    await run_agent(_spec(max_steps=3), model, [look], "Go.", run_dir=tmp_path)

    events = _events(tmp_path)
    [sent] = [line for line in events if line["event"] == "last_step"]
    assert sent["step"] == 3 and sent["tools"] == ["submit"]
    assert "last step" in sent["message"] and "`submit`" in sent["message"]
    # It is written before the model call it belongs to.
    models = [index for index, line in enumerate(events) if line["event"] == "model"]
    assert models[1] < events.index(sent) < models[2]
    assert events[-1]["event"] == "end" and events[-1]["status"] == "ok"


async def test_an_agent_that_submits_early_never_sees_the_notice(tmp_path: Path) -> None:
    model = ScriptedChatModel(calls(("look", {"page": "home"})), submit(summary="works", bugs=0))
    result = await run_agent(_spec(max_steps=12), model, [look], "Go.", run_dir=tmp_path)

    assert result.status == "ok" and result.steps == 2
    assert model.offered == [["look", "submit"], ["look", "submit"]]
    assert model.bound_tools == ["look", "submit"]  # bound once
    assert not any(_notices(sent) for sent in model.seen) and not _notices(result.messages)
    assert [type(m) for m in model.seen[1]] == [SystemMessage, HumanMessage, AIMessage, ToolMessage]
    assert not [line for line in _events(tmp_path) if line["event"] == "last_step"]


async def test_an_agent_that_still_does_not_submit_ends_with_the_error_it_always_had(tmp_path: Path) -> None:
    model = ScriptedChatModel(*_reads(10))
    result = await run_agent(_spec(max_steps=3), model, [look], "Go.", run_dir=tmp_path)

    assert result.status == "step_limit" and result.output is None
    assert result.error == "tester used all 3 steps without handing in an answer"
    assert len(model.seen) == 3  # not one model call more than allowed
    assert model.offered[-1] == ["submit"] and len(_notices(model.seen[2])) == 1
    assert _events(tmp_path)[-1]["status"] == "step_limit"


async def test_an_answer_written_as_text_on_the_last_step_is_still_taken(tmp_path: Path) -> None:
    model = ScriptedChatModel(*_reads(1), says('{"summary": "one page read", "bugs": 1}'))
    result = await run_agent(_spec(max_steps=2), model, [look], "Go.", run_dir=tmp_path)

    assert result.status == "ok" and result.output == Verdict(summary="one page read", bugs=1)


async def test_an_agent_with_no_tool_of_its_own_gets_no_notice_on_its_only_step_or_its_last(tmp_path: Path) -> None:
    # One step, nothing but `submit`: the call is the one it always was.
    only = ScriptedChatModel(submit(summary="fine", bugs=0))
    result = await run_agent(_spec(max_steps=1), only, [], "Go.", run_dir=tmp_path / "one")
    assert result.status == "ok"
    assert [type(m) for m in only.seen[0]] == [SystemMessage, HumanMessage] and only.seen[0][1].content == "Go."
    assert only.offered == [["submit"]] and only.bound_tools == ["submit"]
    assert not [line for line in _events(tmp_path / "one") if line["event"] == "last_step"]

    # Several steps and still no other tool: there is nothing to take away, and the correction already says what to do.
    talks = ScriptedChatModel(says("I think it is fine."), submit(summary="fine", bugs=0))
    result = await run_agent(_spec(max_steps=2), talks, [], "Go.", run_dir=tmp_path / "two")
    assert result.status == "ok"
    assert not _notices(talks.seen[1]) and talks.offered == [["submit"], ["submit"]]
    assert not [line for line in _events(tmp_path / "two") if line["event"] == "last_step"]


async def test_a_one_step_agent_with_tools_is_told_its_only_step_is_for_the_answer(tmp_path: Path) -> None:
    # A read on the only step would be thrown away, so the step is for the answer.
    model = ScriptedChatModel(submit(summary="from the task alone", bugs=0))
    result = await run_agent(_spec(max_steps=1), model, [look], "Go.", run_dir=tmp_path)

    assert result.status == "ok"
    assert model.offered == [["submit"]]
    system, task, notice = model.seen[0]
    assert isinstance(system, SystemMessage) and isinstance(task, HumanMessage) and task.content == "Go."
    assert _notices(model.seen[0]) == [notice]


async def test_a_spent_budget_still_ends_the_run_before_the_last_step_is_asked_for(tmp_path: Path) -> None:
    budget = Budget(max_cost_usd=0.000001, input_usd_per_mtok=2.0, output_usd_per_mtok=10.0)
    model = ScriptedChatModel(*_reads(5))
    result = await run_agent(_spec(max_steps=2), model, [look], "Go.", run_dir=tmp_path, budget=budget)

    assert result.status == "budget_exhausted" and len(model.seen) == 1
    assert not _notices(result.messages)
    assert not [line for line in _events(tmp_path) if line["event"] == "last_step"]


# -- a real model class: the request the last call builds ----------------------------------------------------

AZURE_ENDPOINT = "https://my-resource.services.ai.azure.com/openai/v1"
_USAGE = {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}


def _calling(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    call = {"id": f"call_{name}", "type": "function", "function": {"name": name, "arguments": json.dumps(arguments)}}
    message = {"role": "assistant", "content": None, "tool_calls": [call]}
    return {
        "id": "x",
        "object": "chat.completion",
        "model": "m",
        "choices": [{"index": 0, "finish_reason": "tool_calls", "message": message}],
        "usage": _USAGE,
    }


def _provider(*replies: dict[str, Any]) -> tuple[httpx.AsyncClient, list[dict[str, Any]]]:
    """A provider that answers ``replies`` in order and keeps the body of every request."""
    queue, bodies = list(replies), []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json=queue.pop(0))

    return httpx.AsyncClient(transport=httpx.MockTransport(handler)), bodies


async def test_the_last_request_keeps_the_cache_key_and_the_effort_and_forces_no_tool(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for spec in PROVIDERS:
        monkeypatch.setenv(spec.key_env, f"key-for-{spec.id}")
    monkeypatch.setenv("AZURE_OPENAI_ENDPOINT", AZURE_ENDPOINT)
    config = ContexerConfig(openrouter_api_key="k", anthropic_api_key="k", openai_api_key="k")
    client, bodies = _provider(_calling("look", {"page": "home"}), _calling("submit", {"summary": "fine", "bugs": 0}))
    model = chat_model("azure", "gpt-5.4", config=config, effort="low", cache_key="contexer-abc", http_async_client=client)

    result = await run_agent(_spec(max_steps=2), model, [look], "Go.", run_dir=tmp_path)

    assert result.status == "ok" and result.output == Verdict(summary="fine", bugs=0)
    first, last = bodies
    assert [sent["function"]["name"] for sent in first["tools"]] == ["look", "submit"]
    assert [sent["function"]["name"] for sent in last["tools"]] == ["submit"]
    assert "tool_choice" not in last  # no provider is asked for a parameter it may refuse
    # The same cache route, effort and output limit as the calls before.
    assert last["prompt_cache_key"] == first["prompt_cache_key"] and first["prompt_cache_key"].startswith("contexer-abc-tester-")
    assert last["reasoning_effort"] == first["reasoning_effort"] == "low"
    assert last["max_completion_tokens"] == first["max_completion_tokens"]
    # The notice comes after the tool result, and what was sent before is sent again unchanged.
    assert [m["role"] for m in last["messages"]] == ["system", "user", "assistant", "tool", "user"]
    assert last["messages"][:2] == first["messages"]
    assert "last step" in last["messages"][-1]["content"]


# -- the Planner: what it read is handed in --------------------------------------------------------------------

BRIEF = {
    "change": ["app.js"],
    "read_first": ["index.html"],
    "reuse": ["remaining() already computes the count; call it after every change to the list."],
    "order": ["Render the list from the tasks array."],
    "edge_cases": ["Completing the last open task shows 0 left."],
    "keep": ["The data-testid values in index.html."],
}


async def test_a_planner_that_reads_until_its_last_step_hands_in_a_brief(tmp_path: Path) -> None:
    project = tmp_path / "todo"
    shutil.copytree(FIXTURE, project, ignore=shutil.ignore_patterns("runs"))
    contract = ContractStore(project).load("todo-basics")

    def answers_when_told(messages: list[BaseMessage]) -> AIMessage:
        # A model that goes on reading until it is told the step is its last.
        return submit(**BRIEF) if _notices(messages) else calls(("read_file", {"path": "index.html"}))

    model = ScriptedChatModel(
        calls(("grep", {"pattern": "remaining-count"})),
        calls(("read_file", {"path": "app.js"})),
        answers_when_told,
        answers_when_told,
    )
    result = await plan_task(contract, model, project, run_dir=tmp_path / "run", max_steps=4)

    assert result.status == "ok" and result.error == "" and result.steps == 4
    assert result.brief == TaskBrief(**BRIEF)
    assert model.offered[:3] == [["read_file", "grep", "submit"]] * 3 and model.offered[3] == ["submit"]
    [sent] = [line for line in _events(tmp_path / "run", "planner") if line["event"] == "last_step"]
    assert sent["step"] == 4
