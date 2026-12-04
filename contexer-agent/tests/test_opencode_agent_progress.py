"""OpenCodeAgent reports tool calls while a turn runs (the HTTP turn itself is silent until it ends)."""

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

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
