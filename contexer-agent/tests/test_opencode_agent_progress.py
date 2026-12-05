"""OpenCodeAgent reports tool calls while a turn runs (the HTTP turn itself is silent until it ends)."""

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from contexer.agents.base import Progress, TurnWatcher
from contexer.agents.opencode_agent import OpenCodeAgent
from contexer.opencode.models import (
    ExecutionStatus,
    OpenCodeExecutionResult,
    OpenCodeMessage,
    OpenCodeMessageInfo,
    OpenCodePart,
)

pytestmark = pytest.mark.anyio


def _tool(part_id: str, tool: str, status: str, **params: str) -> OpenCodePart:
    return OpenCodePart(type="tool", id=part_id, tool=tool, state={"status": status, "input": params})


class _FakeAdapter:
    """A session that gains tool parts while the turn runs, like `opencode serve` (shapes from opencode 1.4.3)."""

    def __init__(self, workdir: Path) -> None:
        self.parts: list[OpenCodePart] = []
        self.workdir = workdir

    async def create_session(self, title: str, directory: str) -> SimpleNamespace:
        return SimpleNamespace(id="ses_1")

    async def get_messages(self, session_id: str) -> list[OpenCodeMessage]:
        info = OpenCodeMessageInfo(id="msg_1", role="assistant")
        return [OpenCodeMessage(info=info, parts=list(self.parts))]

    async def send_prompt(self, session_id: str, prompt: str, wait: bool, timeout: float) -> OpenCodeExecutionResult:
        self.parts.append(OpenCodePart(type="reasoning", text="Let me look"))
        self.parts.append(_tool("p1", "glob", "completed", pattern="**/*"))
        await asyncio.sleep(0.25)
        self.parts.append(_tool("p2", "read", "completed", filePath=str(self.workdir / "app.js")))
        self.parts.append(_tool("p3", "edit", "running", filePath=str(self.workdir / "app.js")))
        await asyncio.sleep(0.25)
        self.parts[-1] = _tool("p3", "edit", "completed", filePath=str(self.workdir / "app.js"))  # same call, finished
        self.parts.append(_tool("p4", "bash", "completed", command="npm test"))  # lands after the last poll
        return OpenCodeExecutionResult(session_id=session_id, status=ExecutionStatus.COMPLETED, response_text="Done")


async def test_tool_calls_are_reported_once_each_while_the_turn_runs(tmp_path: Path) -> None:
    agent = OpenCodeAgent(model="openrouter/some/model:free", start_server=False)
    fake = _FakeAdapter(tmp_path)
    agent._ensure_server = lambda workdir: fake  # type: ignore[method-assign]
    import contexer.agents.opencode_agent as module

    original = module._ToolWatch.__init__

    def fast(self, workdir: Path, interval: float = 0.1) -> None:
        original(self, workdir, interval)

    module._ToolWatch.__init__ = fast  # type: ignore[method-assign]
    try:
        progress: list[str] = []
        turn = await agent.run_turn(tmp_path, "Add delete buttons", on_progress=progress.append)
    finally:
        module._ToolWatch.__init__ = original  # type: ignore[method-assign]

    assert turn.status == "completed" and turn.summary == "Done"
    assert progress[0] == "OpenCode session ses_1 working"
    assert progress[1:] == ["glob **/*", "read app.js", "edit app.js", "bash npm test"]
    assert turn.tool_calls == 4


# -- what a watcher is told: the model at work, what it said, its calls and its tokens ------------------


def _part(part_id: str, kind: str, **fields: Any) -> OpenCodePart:
    return OpenCodePart.model_validate({"id": part_id, "type": kind, **fields})


def _step_finish(part_id: str, tokens_in: int, out: int, reasoning: int = 0, read: int = 0) -> OpenCodePart:
    tokens = {"input": tokens_in, "output": out, "reasoning": reasoning, "cache": {"read": read, "write": 0}}
    return _part(part_id, "step-finish", reason="tool-calls", tokens=tokens, cost=0)


class _Session:
    """A session as `opencode serve` 1.4.3 returns it (session/processor.ts): a part is stored when it begins, with
    no text and no end time, and again when it ends; a tool part goes pending, running, completed."""

    def __init__(self) -> None:
        self.user = OpenCodeMessage(info=OpenCodeMessageInfo(id="msg_0", role="user"), parts=[_part("u1", "text", text="Add delete buttons")])
        self.parts: list[OpenCodePart] = []

    async def get_messages(self, session_id: str) -> list[OpenCodeMessage]:
        return [self.user, OpenCodeMessage(info=OpenCodeMessageInfo(id="msg_1", role="assistant"), parts=list(self.parts))]


async def test_a_watcher_follows_the_model_from_its_first_thought_to_its_tokens(tmp_path: Path) -> None:
    import contexer.agents.opencode_agent as module

    session, seen = _Session(), []
    watch, watcher = module._ToolWatch(tmp_path), TurnWatcher(seen.append)
    app = str(tmp_path / "src" / "app.js")

    async def poll() -> list[Progress]:
        del seen[:]
        await watch.poll(session, "ses_1", watcher)  # type: ignore[arg-type]
        return list(seen)

    assert await poll() == []  # the prompt is not something the agent said
    session.parts = [_part("s1", "step-start"), _part("r1", "reasoning", text="", time={"start": 1})]
    assert await poll() == [Progress("busy", "Thinking")]
    assert await poll() == []  # the same thought: said once

    session.parts[1] = _part("r1", "reasoning", text="The list has no delete.", time={"start": 1, "end": 2})
    session.parts.append(_part("t1", "text", text="", time={"start": 2}))
    assert await poll() == [Progress("busy", "Writing a message")]
    session.parts[2] = _part("t1", "text", text="I'll add a delete button to every row.", time={"start": 2, "end": 3})
    session.parts.append(_part("c1", "tool", callID="call_1", tool="edit", state={"status": "pending", "input": {}, "raw": ""}))
    assert await poll() == [Progress("message", "I'll add a delete button to every row."), Progress("busy", "Writing a tool call")]

    session.parts[3] = _part("c1", "tool", callID="call_1", tool="edit", state={"status": "running", "input": {"filePath": app}, "time": {"start": 4}})
    assert await poll() == [Progress("tool", "edit src/app.js", tool="edit", target="src/app.js", running=True, files=1)]
    assert await poll() == []  # the edit is still running: nothing new, and nothing is over

    session.parts[3] = _part("c1", "tool", callID="call_1", tool="edit", state={"status": "completed", "input": {"filePath": app}})
    session.parts.append(_step_finish("f1", 900, 80, reasoning=20, read=400))
    assert await poll() == [Progress("idle"), Progress("usage", tokens=1400)]

    # A call that began and ended between two looks: it is a call, and nothing is left running.
    session.parts += [_part("s2", "step-start"), _part("c2", "tool", callID="call_2", tool="bash", state={"status": "completed", "input": {"command": "npm test"}})]
    session.parts.append(_step_finish("f2", 1500, 100))
    assert await poll() == [Progress("tool", "bash npm test", tool="bash", target="npm test", files=1), Progress("usage", tokens=3000)]
    assert watch.count == 2 and watch.tokens == 3000


async def test_a_patch_names_the_files_it_changes(tmp_path: Path) -> None:
    """Models of the gpt-5 family edit with `apply_patch`, whose input is one patch text and no path: seen live
    on 2026-12-05 as a bare "Edit" with no file and "0 files" until the turn ended."""
    import contexer.agents.opencode_agent as module

    session, seen = _Session(), []
    watch = module._ToolWatch(tmp_path)
    lines = ["*** Begin Patch", "*** Update File: src/app.js", "@@", "-old", "+new", "*** Add File: src/extra.js", "+x", "*** End Patch"]
    patch = "\n".join(lines)
    session.parts = [_part("c1", "tool", callID="call_1", tool="apply_patch", state={"status": "completed", "input": {"patchText": patch}})]
    await watch.poll(session, "ses_1", TurnWatcher(seen.append))  # type: ignore[arg-type]
    assert seen == [Progress("tool", "apply_patch src/app.js", tool="apply_patch", target="src/app.js", files=2)]
    assert watch.edited == {"src/app.js", "src/extra.js"}


async def test_a_turn_says_how_many_tokens_it_used_and_a_repair_turn_only_its_own(tmp_path: Path) -> None:
    agent = OpenCodeAgent(model="azure/gpt-5.4", start_server=False)
    fake = _FakeAdapter(tmp_path)
    fake.parts = [_part("old-text", "text", text="An earlier answer."), _step_finish("old-finish", 5000, 500)]

    async def send_prompt(session_id: str, prompt: str, wait: bool, timeout: float) -> OpenCodeExecutionResult:
        fake.parts.append(_part("new-text", "text", text="Fixed the count.", time={"start": 1, "end": 2}))
        fake.parts.append(_step_finish("new-finish", 1000, 200))
        return OpenCodeExecutionResult(session_id=session_id, status=ExecutionStatus.COMPLETED, response_text="Fixed the count.")

    fake.send_prompt = send_prompt  # type: ignore[method-assign]
    agent._ensure_server = lambda workdir: fake  # type: ignore[method-assign]
    seen: list[Progress] = []
    turn = await agent.run_turn(tmp_path, "Fix the failing checks", session_id="ses_1", on_progress=TurnWatcher(seen.append))
    assert turn.status == "completed" and turn.tokens == 1200
    assert seen == [Progress("note", "OpenCode session ses_1 working"), Progress("message", "Fixed the count."), Progress("usage", tokens=1200)]


def test_an_openrouter_key_picks_a_model_that_works_headless(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from contexer.config.settings import DEFAULT_OPENROUTER_CODING_MODEL
    from tests.opencode_models import AZURE_ROOT, nothing_chosen

    nothing_chosen(monkeypatch, tmp_path)
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
    # The key alone: OpenRouter is Contexer's own provider too, and both use the model measured on it.
    agent = OpenCodeAgent(start_server=False)
    assert (agent.provider, agent.model_id) == ("openrouter", DEFAULT_OPENROUTER_CODING_MODEL)
    assert agent.model_source == "contexer"
    # Contexer's own model is on a provider OpenCode does not know: the key still gives it a model that answers.
    monkeypatch.setenv("CONTEXER_LLM_PROVIDER", "ollama")
    monkeypatch.setenv("CONTEXER_LLM_MODEL", "qwen3")
    beside = OpenCodeAgent(start_server=False)
    assert (beside.provider, beside.model_id) == ("openrouter", DEFAULT_OPENROUTER_CODING_MODEL)
    assert beside.model_source == "openrouter-key"
    # A provider the person chose comes before a key that is merely there (issue 181: Azure was chosen).
    monkeypatch.setenv("CONTEXER_LLM_PROVIDER", "azure")
    monkeypatch.setenv("CONTEXER_LLM_MODEL", "gpt-5.4")
    monkeypatch.setenv("CONTEXER_LLM_BASE_URL", AZURE_ROOT)
    monkeypatch.setenv("AZURE_OPENAI_API_KEY", "az-secret-key")
    assert OpenCodeAgent(start_server=False).model == "azure/gpt-5.4"

    # An explicit choice always wins.
    assert OpenCodeAgent(model="openrouter/other/model:free", start_server=False).model_id == "other/model:free"
    monkeypatch.setenv("OPENCODE_MODEL_PROVIDER", "anthropic")
    monkeypatch.setenv("OPENCODE_MODEL_ID", "claude-sonnet-5-5")
    assert OpenCodeAgent(start_server=False).provider == "anthropic"


async def test_a_timed_out_turn_is_aborted_so_it_stops_editing(tmp_path: Path) -> None:
    class _Hangs(_FakeAdapter):
        aborted: list[str] = []

        async def send_prompt(self, session_id: str, prompt: str, wait: bool, timeout: float) -> OpenCodeExecutionResult:
            return OpenCodeExecutionResult(
                session_id=session_id, status=ExecutionStatus.FAILED,
                error=f"Execution timed out after {timeout:.1f} seconds.",
            )

        async def abort(self, session_id: str) -> bool:
            self.aborted.append(session_id)
            return True

    agent = OpenCodeAgent(model="openrouter/some/model:free", start_server=False)
    fake = _Hangs(tmp_path)
    agent._ensure_server = lambda workdir: fake  # type: ignore[method-assign]
    turn = await agent.run_turn(tmp_path, "Add delete buttons", timeout=1)
    assert turn.status == "timeout"
    assert fake.aborted == ["ses_1"]


async def test_a_repair_turn_reports_only_its_own_tool_calls(tmp_path: Path) -> None:
    # A resumed session still holds the previous turn's messages (seen live: attempt 2 re-listed attempt 1).
    agent = OpenCodeAgent(model="openrouter/some/model:free", start_server=False)
    fake = _FakeAdapter(tmp_path)
    fake.parts = [_tool("old1", "read", "completed", filePath=str(tmp_path / "app.js")),
                  _tool("old2", "edit", "completed", filePath=str(tmp_path / "app.js"))]
    agent._ensure_server = lambda workdir: fake  # type: ignore[method-assign]
    progress: list[str] = []
    turn = await agent.run_turn(tmp_path, "Fix the failing checks", session_id="ses_1", on_progress=progress.append)
    assert "read app.js" in progress[1:]  # the new turn's own read (p2) is still reported
    assert progress.count("edit app.js") == 1  # p3 only, not the earlier turn's old2
    assert turn.tool_calls == 4  # glob, read, edit, bash from this turn
