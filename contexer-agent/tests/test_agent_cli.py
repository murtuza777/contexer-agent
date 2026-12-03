"""Contexer's own model calls through the Claude Code CLI and its login, with no API key (MOD-9)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import tool
from pydantic import BaseModel
from typer.testing import CliRunner

from contexer.cli import app
from contexer.config.settings import load_config
from contexer.config.user import load_credentials, load_user_settings
from contexer.crew.base import AgentSpec, run_agent
from contexer.llm import agent_cli
from contexer.llm.agent_cli import ClaudeCodeChatModel, ClaudeCodeProvider, CLIReply, run_claude
from contexer.llm.base import LLMAuthenticationError, LLMError
from contexer.llm.catalog import provider_spec
from contexer.llm.chat import chat_model, check_tool_calling, resolve_model
from contexer.llm.discovery import DiscoveryError, check_key, list_models
from contexer.llm.factory import compiler_provider, create_llm_provider

pytestmark = pytest.mark.anyio


class Scripted:
    """Stands in for the `claude` process: returns queued replies and keeps what each call was sent."""

    def __init__(self, *replies: str | Exception) -> None:
        self.replies = list(replies)
        self.calls: list[tuple[str, str | None]] = []

    def __call__(self, prompt: str, model: str | None, timeout: float) -> CLIReply:
        self.calls.append((prompt, model))
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return CLIReply(text=reply, model="claude-sonnet-5-5", input_tokens=900, output_tokens=40, cached_tokens=700)


def _calls(*calls: tuple[str, dict[str, Any]]) -> str:
    return json.dumps({"calls": [{"tool": name, "arguments": arguments} for name, arguments in calls]})


@tool
def add_numbers(a: int, b: int) -> int:
    """Add two whole numbers and return the sum."""
    return a + b


# -- the text call that drafts checks -----------------------------------------------------------------


async def test_a_text_call_goes_to_the_cli_with_its_instructions_and_comes_back_with_the_model_and_tokens() -> None:
    claude = Scripted('{"acceptance_criteria": []}')
    provider = ClaudeCodeProvider(model="sonnet", runner=claude)
    assert provider.model == "sonnet"
    response = await provider.generate("Draft checks for: a task can be added", system_instruction="You write checks.", response_format={"type": "json_object"})
    prompt, model = claude.calls[0]
    assert "You write checks." in prompt and "Draft checks for: a task can be added" in prompt
    assert prompt.index("You write checks.") < prompt.index("Draft checks for")
    assert model == "sonnet"
    assert response.text == '{"acceptance_criteria": []}' and response.model == "claude-sonnet-5-5"
    assert response.usage["prompt_tokens"] == 900 and response.usage["completion_tokens"] == 40
    assert provider.name == "claude-code"
    # `sonnet` is a name for whichever model it stands for today: the one that answered is not a fallback.
    assert provider.model == "claude-sonnet-5-5"


async def test_the_default_model_is_the_one_claude_code_is_set_to() -> None:
    claude = Scripted("ok")
    await ClaudeCodeProvider(runner=claude).generate("Reply with the single word: ok")
    assert claude.calls[0][1] is None  # no --model: the user's own choice in Claude Code stands


# -- the tool-calling loop ----------------------------------------------------------------------------


async def test_tools_are_described_in_the_message_and_a_json_reply_becomes_tool_calls() -> None:
    claude = Scripted(_calls(("add_numbers", {"a": 19, "b": 23})), "The sum is 42.")
    model = ClaudeCodeChatModel(model_name="sonnet", runner=claude)
    bound = model.bind_tools([add_numbers])
    messages: list[Any] = [SystemMessage("You are careful."), HumanMessage("Add 19 and 23 with the tool.")]

    reply = await bound.ainvoke(messages)
    assert isinstance(reply, AIMessage)
    assert [(call["name"], call["args"]) for call in reply.tool_calls] == [("add_numbers", {"a": 19, "b": 23})]
    assert reply.tool_calls[0]["id"]
    assert reply.usage_metadata is not None
    assert (reply.usage_metadata["input_tokens"], reply.usage_metadata["output_tokens"]) == (900, 40)
    assert reply.usage_metadata["input_token_details"]["cache_read"] == 700  # type: ignore[typeddict-item]
    first = claude.calls[0][0]
    assert "You are careful." in first and "Add 19 and 23 with the tool." in first
    assert '"add_numbers"' in first and "Add two whole numbers" in first and '"calls"' in first

    # The next request carries the call and its result, so the model sees what its tool returned.
    messages += [reply, ToolMessage(content="42", tool_call_id=reply.tool_calls[0]["id"] or "")]
    final = await bound.ainvoke(messages)
    second = claude.calls[1][0]
    assert "Result of add_numbers" in second and "\n42" in second and '"a": 19' in second
    assert final.text == "The sum is 42." and not final.tool_calls  # type: ignore[union-attr]


async def test_without_tools_a_reply_is_text_and_a_reply_that_is_not_json_stays_text() -> None:
    claude = Scripted("Hello.", "I would rather explain than call a tool.", '```json\n{"calls": [{"tool": "add_numbers", "arguments": {"a": 1, "b": 2}}]}\n```')
    model = ClaudeCodeChatModel(runner=claude)
    plain = await model.ainvoke([HumanMessage("Say hello.")])
    assert plain.text == "Hello." and '"calls"' not in claude.calls[0][0]
    talk = await model.bind_tools([add_numbers]).ainvoke([HumanMessage("Add 1 and 2.")])
    assert isinstance(talk, AIMessage) and not talk.tool_calls and "rather explain" in talk.text
    fenced = await model.bind_tools([add_numbers]).ainvoke([HumanMessage("Add 1 and 2.")])
    assert isinstance(fenced, AIMessage) and fenced.tool_calls[0]["args"] == {"a": 1, "b": 2}


async def test_the_tool_calling_check_of_setup_passes_through_the_cli() -> None:
    claude = Scripted(_calls(("add_numbers", {"a": 19, "b": 23})), "The sum is 42.")
    assert "42" in await check_tool_calling(ClaudeCodeChatModel(runner=claude))


class Verdict(BaseModel):
    works: bool
    why: str


@tool
def look(page: str) -> str:
    """Describe a page of the app."""
    return f"{page}: a list with 2 tasks"


async def test_an_agent_runs_its_tools_and_hands_in_its_answer_on_the_cli(tmp_path: Path) -> None:
    claude = Scripted(_calls(("look", {"page": "/tasks"})), _calls(("submit", {"works": True, "why": "2 tasks listed"})))
    spec = AgentSpec(name="tester", system_prompt="You test web apps.", output_schema=Verdict)
    result = await run_agent(spec, ClaudeCodeChatModel(runner=claude), [look], "Does the list show tasks?", run_dir=tmp_path)
    assert result.status == "ok", result.error
    assert result.output == Verdict(works=True, why="2 tasks listed")
    assert "/tasks: a list with 2 tasks" in claude.calls[1][0]  # the tool's result reached the second call
    assert result.tokens_in == 1800 and result.tokens_out == 80 and result.tokens_cached == 1400


# -- the process ---------------------------------------------------------------------------------------


RESULT = {
    "type": "result", "subtype": "success", "is_error": False, "result": "ok", "stop_reason": "end_turn",
    "usage": {"input_tokens": 2, "output_tokens": 4, "cache_read_input_tokens": 600, "cache_creation_input_tokens": 40},
    "modelUsage": {"claude-sonnet-5-5": {}}, "total_cost_usd": 0.01,
}


def _fake_process(monkeypatch: pytest.MonkeyPatch, stdout: str, returncode: int = 0) -> dict[str, Any]:
    seen: dict[str, Any] = {}

    def communicate(argv: list[str], prompt: str, cwd: Path, timeout: float) -> tuple[int, str]:
        seen.update(argv=argv, prompt=prompt, cwd=cwd, timeout=timeout)
        return returncode, stdout

    monkeypatch.setattr(agent_cli.shutil, "which", lambda name: f"/bin/{name}")
    monkeypatch.setattr(agent_cli, "_communicate", communicate)
    return seen


def test_one_call_is_one_claude_process_with_its_tools_off_outside_the_project(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    seen = _fake_process(monkeypatch, "a warning on stderr\n" + json.dumps(RESULT) + "\n")
    reply = run_claude("Reply with the single word: ok", "sonnet", 60.0)
    argv = seen["argv"]
    assert argv[0] == "/bin/claude" and "-p" in argv
    assert argv[argv.index("--tools") + 1] == ""  # the model cannot read or change anything on this machine
    assert argv[argv.index("--model") + 1] == "sonnet"
    assert "--no-session-persistence" in argv and "--strict-mcp-config" in argv
    assert seen["prompt"] == "Reply with the single word: ok"  # on stdin, not on the command line
    assert "Reply with" not in " ".join(argv)
    assert Path(seen["cwd"]).resolve() != tmp_path.resolve()  # not in the project: no CLAUDE.md, no project settings
    assert reply == CLIReply(
        text="ok", model="claude-sonnet-5-5", input_tokens=642, output_tokens=4, cached_tokens=600, cache_write_tokens=40, stop_reason="end_turn"
    )
    _fake_process(monkeypatch, json.dumps(RESULT))
    run_claude("x", None, 60.0)


def test_a_failed_call_says_why_and_a_missing_cli_says_how_to_get_it(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_process(monkeypatch, json.dumps({**RESULT, "is_error": True, "subtype": "error_during_execution", "result": "Not logged in · Please run /login"}))
    with pytest.raises(LLMAuthenticationError, match="claude"):
        run_claude("x", None, 60.0)
    _fake_process(monkeypatch, "Error: something broke\n", returncode=1)
    with pytest.raises(LLMError, match="something broke"):
        run_claude("x", None, 60.0)
    monkeypatch.setattr(agent_cli.shutil, "which", lambda name: None)
    with pytest.raises(LLMError, match="not installed"):
        run_claude("x", None, 60.0)


# -- choosing it ---------------------------------------------------------------------------------------


def test_the_provider_needs_no_key_and_no_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "OPENROUTER_API_KEY", "CONTEXER_LLM_MODEL", "CONTEXER_LLM_BASE_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("CONTEXER_LLM_PROVIDER", "claude-code")
    monkeypatch.setattr(agent_cli.shutil, "which", lambda name: f"/bin/{name}")
    spec = provider_spec("claude-code")
    assert spec.cli == "claude" and spec.native_agent == "claude-code"
    choice = resolve_model("claude-code", config=load_config())
    assert (choice.model, choice.base_url) == ("default", "")
    assert isinstance(chat_model("claude-code", "opus", config=load_config()), ClaudeCodeChatModel)
    drafting = compiler_provider(load_config())
    assert isinstance(drafting, ClaudeCodeProvider) and drafting.model == "default"
    assert isinstance(create_llm_provider(load_config(), "claude-code", "haiku"), ClaudeCodeProvider)
    assert [m.id for m in list_models(spec)][0] == "default"
    check_key(spec, None)

    monkeypatch.setattr(agent_cli.shutil, "which", lambda name: None)
    assert compiler_provider(load_config()) is None  # chosen, and not installed: no drafting model
    with pytest.raises(DiscoveryError, match="not installed"):
        check_key(spec, None)


@pytest.fixture
def claude_installed(monkeypatch: pytest.MonkeyPatch) -> Scripted:
    """`contexer setup` on a machine with `claude` installed and signed in, and no API key anywhere."""
    from contexer.cli import setup_cli

    claude = Scripted("ok", _calls(("add_numbers", {"a": 19, "b": 23})), "The sum is 42.")
    monkeypatch.setattr(agent_cli, "run_claude", claude)
    monkeypatch.setattr(agent_cli.shutil, "which", lambda name: f"/bin/{name}" if name == "claude" else None)
    monkeypatch.setattr(setup_cli.shutil, "which", lambda name: f"/bin/{name}" if name == "claude" else None)
    monkeypatch.setattr(setup_cli, "ensure_browser", lambda *_a, **_k: True)
    for name in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "OPENROUTER_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    return claude


def test_setup_with_claude_code_asks_for_no_key_and_proves_an_answer_and_a_tool_call(claude_installed: Scripted) -> None:
    # provider, model (suggested), agent (suggested): no key is asked for
    result = CliRunner().invoke(app, ["setup"], input="claude-code\n\n\n")
    shown = " ".join(result.output.split())
    assert result.exit_code == 0, result.output
    assert "API key" not in shown.split("Provider (number or id)")[1]
    assert "answered" in shown and "called a tool" in shown
    assert len(claude_installed.calls) == 3  # one answer, then a tool call and its result
    settings = load_user_settings()
    assert (settings.provider, settings.model, settings.agent, settings.base_url) == ("claude-code", "default", "claude-code", None)
    assert settings.agent_model is None  # the default model: Claude Code codes on its own choice too
    assert load_credentials() == {}
    # The list of providers says it is there for someone with no key.
    assert "no API key" in shown and "Claude Code" in shown


def test_setup_gives_the_coding_agent_the_model_chosen_for_contexer(claude_installed: Scripted) -> None:
    result = CliRunner().invoke(app, ["setup", "--provider", "claude-code", "--model", "sonnet", "--yes"])
    assert result.exit_code == 0, result.output
    settings = load_user_settings()
    assert (settings.model, settings.agent, settings.agent_model) == ("sonnet", "claude-code", "sonnet")  # one model for both
    assert claude_installed.calls[0][1] == "sonnet"


def test_setup_with_claude_code_stops_when_the_cli_is_not_installed(claude_installed: Scripted, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(agent_cli.shutil, "which", lambda name: None)
    result = CliRunner().invoke(app, ["setup", "--provider", "claude-code", "--yes"])
    assert result.exit_code == 1 and "not installed" in result.output
    assert load_user_settings().provider is None and not claude_installed.calls
